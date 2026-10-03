/**
 * The API token (api/auth.py): read from the file the server keeps in
 * ~/.cactus on the machine it runs on. The extension runs as the same user on
 * the same machine, so nothing is typed or stored in settings.
 *
 * With VS Code on Windows and the server in WSL the file is in the distro:
 * the health check names it, and it is read through \\wsl.localhost. That
 * answer is not trusted as it comes (anything may hold the port): only a
 * distro name and a ~/.cactus/api-token path of a login user's home in that
 * distro are accepted (a deeper .cactus could be one a container wrote
 * through its workspace), and the token is used only once the server has
 * proved it holds it (serverProofHolds). Where VS Code refuses the UNC path
 * (its restrictions on UNC hosts), the same file is read with
 * `wsl.exe --exec cat`, no shell involved.
 */

import { execFile } from 'child_process';
import { createHmac, randomBytes, timingSafeEqual } from 'crypto';
import { promises as fs } from 'fs';
import * as os from 'os';
import * as path from 'path';

export interface ServerInfo {
  platform?: string;
  api_revision?: number;
  token_file?: string;
  wsl_distro?: string | null;
  proof?: string | null;
  time?: number | null;
}

const DISTRO_RE = /^[A-Za-z0-9._-]{1,64}$/;
const WSL_TOKEN_FILE_RE = /^\/(?:[A-Za-z0-9._-]+\/)*\.cactus\/api-token$/;
const TOKEN_FILE_SUFFIX = '/.cactus/api-token';

/** Where the token file is, seen from this machine. */
export function tokenFilePath(server: ServerInfo | undefined, clientPlatform: string = process.platform): string {
  const distro = server?.wsl_distro ?? '';
  const file = server?.token_file ?? '';
  if (clientPlatform === 'win32' && server?.platform && server.platform !== 'win32'
      && DISTRO_RE.test(distro) && WSL_TOKEN_FILE_RE.test(file) && !file.split('/').includes('..')) {
    return `\\\\wsl.localhost\\${distro}${file.replace(/\//g, '\\')}`;
  }
  return path.join(os.homedir(), '.cactus', 'api-token');
}

/** A random challenge for the health check (api/auth.py server_proof). */
export function newChallenge(): string {
  return randomBytes(16).toString('hex');
}

/** Whether the server answered the challenge with the HMAC only the token's holder can compute. */
export function serverProofHolds(token: string, challenge: string, proof: unknown): boolean {
  if (typeof proof !== 'string' || !/^[0-9a-f]{64}$/.test(proof)) {
    return false;
  }
  const expected = createHmac('sha256', token).update(`server:${challenge}`).digest();
  return timingSafeEqual(expected, Buffer.from(proof, 'hex'));
}

/** Whether `home` is the home of root or of a login user (uid 1000 and up) in /etc/passwd. */
export function isLoginHome(passwd: string, home: string): boolean {
  return passwd.split('\n').some((line) => {
    const fields = line.split(':');
    const uid = /^[0-9]+$/.test(fields[2] ?? '') ? Number(fields[2]) : -1;
    return fields.length >= 7 && fields[5].replace(/\/+$/, '') === home
      && (uid === 0 || (uid >= 1000 && uid < 60000));
  });
}

/** A file of the WSL distro: through \\wsl.localhost, else through wsl.exe (VS Code may refuse the UNC host). */
async function readWslFile(distro: string, file: string): Promise<string> {
  try {
    return await fs.readFile(`\\\\wsl.localhost\\${distro}${file.replace(/\//g, '\\')}`, 'utf8');
  } catch {
    return await new Promise((resolve, reject) => {
      execFile('wsl.exe', ['-d', distro, '--exec', 'cat', file], { timeout: 15_000, windowsHide: true },
        (error, stdout) => (error ? reject(error) : resolve(stdout)));
    });
  }
}

export async function readToken(server: ServerInfo | undefined): Promise<string | undefined> {
  try {
    const file = tokenFilePath(server);
    let content: string;
    if (file.startsWith('\\\\wsl.localhost\\')) {
      // tokenFilePath checked both: a distro name and a ~/.cactus/api-token path.
      const distro = server?.wsl_distro ?? '';
      const passwd = await readWslFile(distro, '/etc/passwd');
      if (!isLoginHome(passwd, (server?.token_file ?? '').slice(0, -TOKEN_FILE_SUFFIX.length))) {
        return undefined;
      }
      content = await readWslFile(distro, server?.token_file ?? '');
    } else {
      content = await fs.readFile(file, 'ascii');
    }
    const value = content.trim();
    return /^[0-9a-f]{64}$/.test(value) ? value : undefined;
  } catch {
    return undefined;
  }
}

/** A one-time login code for the Web UI, as api/auth.py mint_login_code makes it. */
export function mintLoginCode(token: string, now: number = Date.now()): string {
  const stamp = String(Math.floor(now / 1000));
  const nonce = randomBytes(16).toString('hex');
  const mac = createHmac('sha256', token).update(`login:${stamp}.${nonce}`).digest('hex');
  return `${stamp}.${nonce}.${mac}`;
}

/** `#/page` plus the login code, in the fragment the page reads (auth.ts of the Web UI). */
export function withLoginCode(hash: string, code: string): string {
  const route = hash.startsWith('#/') ? hash : '#/';
  return `${route}${route.includes('?') ? '&' : '?'}login=${code}`;
}
