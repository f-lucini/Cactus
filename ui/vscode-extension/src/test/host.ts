/**
 * The machine the Cactus server runs on, as the integration tests drive it:
 * its Python (CACTUS_PYTHON, with cactus installed), the server started and
 * stopped as `cactus-ui` does it, the API called with the token, Docker and
 * the Dev Containers CLI, and the ~/.cactus the server keeps.
 *
 * Usually that is this machine. With CACTUS_WSL_DISTRO (VS Code on Windows,
 * Cactus in WSL: the setup auth.ts reads the token through \\wsl.localhost
 * for) every command and file goes through that distro instead, so the tests
 * read the same base directory the server writes.
 *
 * No `vscode` import: the runner (runTest.ts) uses this outside VS Code.
 */

import { spawn, type ChildProcess } from 'child_process';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';

export const host = {
  python: process.env.CACTUS_PYTHON || (process.platform === 'win32' ? 'python' : 'python3'),
  distro: process.platform === 'win32' ? process.env.CACTUS_WSL_DISTRO || '' : '',
  port: Number(process.env.CACTUS_EXT_PORT || '8420'),
  artifacts: process.env.CACTUS_EXT_ARTIFACTS || '',
  awsProfile: process.env.CACTUS_E2E_PROFILE || '',
  awsRole: process.env.CACTUS_E2E_ROLE || '',
  // Tests that change IAM in the account (taking a grant back puts an inline Deny on the role): opt-in, as in tests/e2e.
  awsWrite: process.env.CACTUS_E2E_AWS_WRITE === '1',
};

export const apiUrl = `http://127.0.0.1:${host.port}`;

export interface RunResult {
  code: number | null;
  stdout: string;
  stderr: string;
}

export interface RunOptions {
  input?: string;
  timeoutMs?: number;
  /** A .cmd shim (npx, devcontainer): on Windows those run only through a shell. */
  shell?: boolean;
}

/** Single quotes for sh. */
function shQuote(arg: string): string {
  return `'${arg.replace(/'/g, `'\\''`)}'`;
}

/** Double quotes for cmd.exe, where needed. */
function cmdQuote(arg: string): string {
  return /[\s"&|<>^()]/.test(arg) ? `"${arg.replace(/"/g, '""')}"` : arg;
}

/**
 * Run a command where the server runs. Asynchronous on purpose: inside the
 * extension host a blocking call would also stop the extension under test
 * (its WebSocket, its timers) for as long as an image build takes.
 */
export function run(command: string, args: string[], options: RunOptions = {}): Promise<RunResult> {
  const timeoutMs = options.timeoutMs ?? 120_000;
  let child: ChildProcess;
  if (host.distro) {
    // `--` hands the rest of the line to the distro's shell as it is; a login
    // shell, so the user's PATH (npx, a venv) is there as in a terminal.
    const line = [command, ...args].map(shQuote).join(' ');
    child = spawn('wsl.exe', ['-d', host.distro, '--', 'bash', '-lc', shQuote(line)],
      { windowsVerbatimArguments: true, windowsHide: true });
  } else if (options.shell && process.platform === 'win32') {
    child = spawn([command, ...args].map(cmdQuote).join(' '), { shell: true, windowsHide: true });
  } else {
    child = spawn(command, args, { windowsHide: true });
  }
  return new Promise((resolve) => {
    let stdout = '';
    let stderr = '';
    child.stdout?.setEncoding('utf8').on('data', (d: string) => { stdout += d; });
    child.stderr?.setEncoding('utf8').on('data', (d: string) => { stderr += d; });
    const timer = setTimeout(() => {
      stderr += `\n(timed out after ${timeoutMs / 1000} s)`;
      child.kill();
    }, timeoutMs);
    child.on('error', (e) => { stderr += String(e); });
    child.on('close', (code) => {
      clearTimeout(timer);
      resolve({ code, stdout, stderr });
    });
    child.stdin?.on('error', () => undefined);  // a command that does not read its input
    child.stdin?.end(options.input ?? '');
  });
}

export async function runOk(command: string, args: string[], options: RunOptions = {}): Promise<string> {
  const result = await run(command, args, options);
  if (result.code !== 0) {
    throw new Error(`${command} ${args.join(' ')} failed (${result.code}):\n${result.stdout}\n${result.stderr}`);
  }
  return result.stdout;
}

// --- files where the server runs -------------------------------------------

export function hostJoin(...parts: string[]): string {
  return host.distro ? path.posix.join(...parts) : path.join(...parts);
}

export async function writeHostFile(file: string, content: string): Promise<void> {
  if (host.distro) {
    await runOk('sh', ['-c', 'mkdir -p "$(dirname "$1")" && cat > "$1"', 'sh', file], { input: content });
    return;
  }
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, content, 'utf8');
}

export async function readHostFile(file: string): Promise<string | undefined> {
  if (host.distro) {
    const result = await run('cat', [file]);
    return result.code === 0 ? result.stdout : undefined;
  }
  try {
    return fs.readFileSync(file, 'utf8');
  } catch {
    return undefined;
  }
}

export async function removeHostPath(target: string): Promise<void> {
  if (host.distro) {
    await run('rm', ['-rf', target]);
  } else {
    // Retried: on Windows a file the stopping session or the server still holds open refuses (EBUSY, EPERM).
    fs.rmSync(target, { recursive: true, force: true, maxRetries: 10, retryDelay: 500 });
  }
}

/**
 * A new directory under the home directory: colima (macOS) shares only that
 * with its VM, so a workspace in /var/folders could not be mounted.
 */
export async function makeHostDir(prefix: string): Promise<string> {
  if (host.distro) {
    return (await runOk('sh', ['-c', 'mkdir -p "$HOME/cactus-ext-tests" && mktemp -d "$HOME/cactus-ext-tests/$1XXXXXX"',
      'sh', prefix])).trim();
  }
  const parent = path.join(os.homedir(), 'cactus-ext-tests');
  fs.mkdirSync(parent, { recursive: true });
  return fs.mkdtempSync(path.join(parent, prefix));
}

let base: string | undefined;

/** ~/.cactus as the server sees it (cactus.config.Layout): there is no variable that moves it. */
export async function cactusBase(): Promise<string> {
  if (!base) {
    const result = await run(host.python, ['-c', 'from cactus.config import Layout; print(Layout().base)']);
    if (result.code !== 0) {
      throw new Error(`${host.python} cannot import cactus: set CACTUS_PYTHON to the Python where `
        + `\`pip install -e '.[ui]'\` was run.\n${result.stderr}`);
    }
    base = result.stdout.trim().split(/\r?\n/).pop() as string;
  }
  return base;
}

// --- the server ------------------------------------------------------------

function launcher(...args: string[]): Promise<RunResult> {
  // `cactus-ui`, through the Python it is installed in.
  return run(host.python, ['-m', 'api.launcher', ...args, '--port', String(host.port)], { timeoutMs: 180_000 });
}

export async function serverRunning(): Promise<boolean> {
  return (await launcher('--status')).code === 0;
}

/** `cactus-ui --no-browser`, and wait until it answers (it rotates the token first). */
export async function startServer(): Promise<void> {
  const result = await launcher('--no-browser', '--no-auto-shortcut');
  if (result.code !== 0) {
    throw new Error(`cactus-ui did not start the server:\n${result.stdout}\n${result.stderr}`);
  }
  token = undefined;
  await waitForHealth();
}

/** `cactus-ui --stop`: the server stops the sessions it runs on its way out. */
export async function stopServer(): Promise<void> {
  await launcher('--stop');
  token = undefined;
}

export async function health(query = ''): Promise<Record<string, unknown> | undefined> {
  try {
    const response = await fetch(`${apiUrl}/api/health${query}`);
    return response.ok ? (await response.json()) as Record<string, unknown> : undefined;
  } catch {
    return undefined;
  }
}

export async function waitForHealth(timeoutMs = 60_000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await health()) {
      return;
    }
    await sleep(500);
  }
  throw new Error(`no Cactus server answered on ${apiUrl} within ${timeoutMs / 1000} s`);
}

let token: string | undefined;

/** The token as the server holds it now (it reads the file at every request). */
export async function readApiToken(): Promise<string> {
  const value = (await readHostFile(hostJoin(await cactusBase(), 'api-token')))?.trim();
  if (!value) {
    throw new Error('the server has written no API token');
  }
  return value;
}

/**
 * The API as the tests drive it: the session starts and stops the user would
 * make from the Web UI, independently of the extension under test.
 */
export async function callApi<T = unknown>(method: string, apiPath: string, body?: unknown): Promise<T> {
  for (const retry of [false, true]) {
    if (!token || retry) {
      token = await readApiToken();  // a restarted server has a new one
    }
    const response = await fetch(`${apiUrl}/api${apiPath}`, {
      method,
      headers: { Authorization: `Bearer ${token}`, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (response.status === 401 && !retry) {
      continue;
    }
    const text = await response.text();
    if (!response.ok) {
      throw new ApiError(response.status, `${method} ${apiPath}: ${response.status} ${text}`);
    }
    return (text ? JSON.parse(text) : undefined) as T;
  }
  throw new Error('unreachable');
}

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

// --- Docker and sessions ---------------------------------------------------

/** Why a real session cannot run here, or undefined when it can (tests/e2e's docker_env). */
export async function dockerUnavailable(): Promise<string | undefined> {
  const docker = await run('docker', ['info'], { timeoutMs: 60_000 });
  if (docker.code !== 0) {
    return `Docker is not reachable (${docker.stderr.trim().split(/\r?\n/)[0] || `exit ${docker.code}`})`;
  }
  return (await devcontainerCli()) ? undefined : 'neither `devcontainer` nor `npx` is available';
}

let cli: string[] | undefined;

async function devcontainerCli(): Promise<string[] | undefined> {
  if (!cli) {
    if ((await run('devcontainer', ['--version'], { shell: true })).code === 0) {
      cli = ['devcontainer'];
    } else if ((await run('npx', ['--version'], { shell: true })).code === 0) {
      cli = ['npx', '-y', '@devcontainers/cli'];
    }
  }
  return cli;
}

export interface TestSession {
  sessionId: string;
  workspace: string;
  containerId?: string;
}

/** A workspace as tests/e2e make one: a git repository (the .git read-only mounts) with a file. */
export async function newWorkspace(name: string): Promise<string> {
  const workspace = await makeHostDir(`${name}-`);
  await run('git', ['init', '-q', workspace]);
  await writeHostFile(hostJoin(workspace, 'README.md'), 'cactus VS Code extension test\n');
  return workspace;
}

/**
 * Start a session through the API as the Web UI does, without an editor
 * (--no-ide): the tests run `devcontainer up` themselves, as tests/e2e do.
 * The scans are off: they would call the model and CloudTrail.
 */
export async function startSession(workspace: string, options: Record<string, unknown>): Promise<TestSession> {
  const started = await callApi<{ session_id: string }>('POST', '/sessions', {
    workspace, launch_ide: false, report_after: 0, monitor_every: 0, ...options,
  });
  return { sessionId: started.session_id, workspace };
}

export interface SessionState {
  session_id: string;
  status: string;
  error?: string | null;
}

/** Wait until the server reports the session in one of `statuses`; a session in error fails at once. */
export async function waitForStatus(sessionId: string, statuses: string[], timeoutMs: number): Promise<SessionState> {
  const deadline = Date.now() + timeoutMs;
  let last: SessionState | undefined;
  while (Date.now() < deadline) {
    last = await callApi<SessionState>('GET', `/sessions/${sessionId}`);
    if (statuses.includes(last.status)) {
      return last;
    }
    if (last.status === 'error') {
      throw new Error(`session ${sessionId} failed: ${last.error}\n(the server's log: ~/.cactus/api.log)`);
    }
    await sleep(2000);
  }
  throw new Error(`session ${sessionId} is still ${last?.status} after ${timeoutMs / 1000} s, not ${statuses.join(' or ')}`);
}

/** `devcontainer up` exactly as VS Code would (tests/e2e running_session); returns the container id. */
export async function devcontainerUp(session: TestSession): Promise<string> {
  const [command, ...args] = (await devcontainerCli()) as string[];
  const output = await runOk(command, [...args, 'up', '--workspace-folder', session.workspace],
    { shell: true, timeoutMs: 30 * 60_000 });
  const result = JSON.parse(output.trim().split(/\r?\n/).pop() as string) as { outcome: string; containerId: string };
  if (result.outcome !== 'success') {
    throw new Error(`devcontainer up: ${JSON.stringify(result)}`);
  }
  session.containerId = result.containerId;
  return result.containerId;
}

export async function containerExists(containerId: string): Promise<boolean> {
  return (await run('docker', ['inspect', containerId])).code === 0;
}

const DOCKER_NAMES = 'import sys; from cactus.devcontainer import network_name, workspace_hash; '
  + 'from cactus.egress import outbound_network, proxy_name; h = workspace_hash(sys.argv[1]); '
  + 'print(h, proxy_name(h), outbound_network(h), network_name(h))';

/**
 * Stop what is still running and remove what the sessions left, as tests/e2e
 * running_session does: the container, the egress proxy and the networks,
 * the workspace record and the session records, so the real ~/.cactus keeps
 * no test sessions.
 */
export async function cleanUp(workspace: string, sessions: TestSession[]): Promise<void> {
  for (const session of sessions) {
    await callApi('DELETE', `/sessions/${session.sessionId}`).catch(() => undefined);  // already stopped: 404
    if (session.containerId) {
      await run('docker', ['rm', '-f', session.containerId]);
    }
  }
  const cactus = await cactusBase();
  const [hash, proxy, outbound, network] = (await run(host.python, ['-c', DOCKER_NAMES, workspace])).stdout.trim().split(/\s+/);
  if (hash && network) {
    await run('docker', ['rm', '-f', proxy]);
    await run('docker', ['network', 'rm', outbound]);
    await run('docker', ['network', 'rm', network]);
    await removeHostPath(hostJoin(cactus, 'workspaces', hash));
  }
  for (const session of sessions) {
    await removeHostPath(hostJoin(cactus, 'sessions', session.sessionId));
  }
  await removeHostPath(workspace);
}

export function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}
