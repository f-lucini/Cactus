/**
 * `npm test`: the extension's integration tests, in a real VS Code against
 * the real Cactus API server. They download VS Code, launch it and start
 * sessions, so they run only on a test machine that asks for them:
 *
 *     CACTUS_EXT_TESTS=1 CACTUS_PYTHON=$PWD/../../venv/bin/python xvfb-run -a npm test   # Linux (macOS: no xvfb-run)
 *     $env:CACTUS_EXT_TESTS='1'; $env:CACTUS_WSL_DISTRO='Ubuntu'; $env:CACTUS_PYTHON='/home/me/cactus/venv/bin/python'; npm test   # Windows
 *
 * Without CACTUS_EXT_TESTS=1 nothing is launched and the run passes.
 *
 * - CACTUS_PYTHON: the Python where `pip install -e '.[ui]'` was run in the
 *   checkout (default python3). This runner starts the
 *   server with it (`cactus-ui --no-browser`, through `-m api.launcher`) and
 *   stops it at the end; a server already running on the port is used and
 *   left running.
 * - CACTUS_EXT_PORT: the API port (default 8420); the extension is pointed at
 *   it with the cactus.apiUrl user setting of a fresh profile.
 * - CACTUS_WSL_DISTRO (Windows, required): the server, Docker and the files
 *   are in that WSL distro, where Cactus is installed (CACTUS_PYTHON is then
 *   a path in it): the extension reads the token through \\wsl.localhost.
 * - CACTUS_EXT_ARTIFACTS: a directory for the JUnit XML report and the
 *   server's log.
 * - CACTUS_EXT_VSCODE: the VS Code version to download (default stable),
 *   cached in .vscode-test/; 1.101 at least (mocha 12, see suite/index.ts).
 * - CACTUS_EXT_EDITOR: instead, the executable of an installed editor built on
 *   VS Code (Cursor, Kiro): the extension installs in them as it is, and this
 *   runs the same tests there, with a profile of their own.
 * - CACTUS_E2E_PROFILE (and CACTUS_E2E_ROLE): an AWS profile with the cactus
 *   role, for the permission-request tests; skipped without it. Its
 *   credentials may come from anywhere (SSO, keys, the instance role).
 * - CACTUS_E2E_AWS_WRITE=1: also the test that changes IAM (taking a grant
 *   back puts an inline policy on the cactus role).
 *
 * The sessions use the real ~/.cactus, as tests/e2e do: nothing but HOME
 * moves it, and that would move ~/.aws, ~/.docker and the agents' logins too.
 * The tests remove the sessions and records they create; a server start
 * rotates the API token, as every start does.
 */

import * as fs from 'fs';
import * as path from 'path';
import { downloadAndUnzipVSCode, runTests } from '@vscode/test-electron';
import { apiUrl, cactusBase, host, hostJoin, readHostFile, serverRunning, startServer, stopServer } from './host';

/**
 * The VS Code to test in, downloaded into .vscode-test/. On macOS, VS Code 1.141 renamed the app's
 * executable from Electron to Code, a name @vscode/test-electron 2.5 does not know yet.
 */
async function downloadedVSCode(): Promise<string> {
  const executable = await downloadAndUnzipVSCode(process.env.CACTUS_EXT_VSCODE || 'stable');
  const renamed = path.join(path.dirname(executable), 'Code');
  return !fs.existsSync(executable) && fs.existsSync(renamed) ? renamed : executable;
}

async function main(): Promise<number> {
  if (process.env.CACTUS_EXT_TESTS !== '1') {
    console.log('Skipping the VS Code extension integration tests: they download and launch VS Code and start '
      + 'the Cactus server. Set CACTUS_EXT_TESTS=1 to run them, on a test machine (see src/test/runTest.ts).');
    return 0;
  }
  if (process.platform === 'win32' && !host.distro) {
    console.error('On Windows Cactus runs in WSL: set CACTUS_WSL_DISTRO to the distro it is installed in.');
    return 1;
  }
  const extensionRoot = path.resolve(__dirname, '..', '..');
  const cache = path.join(extensionRoot, '.vscode-test');
  const editor = process.env.CACTUS_EXT_EDITOR || '';
  const profile = editor ? `-${path.parse(editor).name.toLowerCase()}` : '';
  // A fresh profile every run: only this extension, and its settings only.
  const userData = path.join(cache, `cactus-user-data${profile}`);
  fs.rmSync(userData, { recursive: true, force: true });
  fs.mkdirSync(path.join(userData, 'User'), { recursive: true });
  fs.writeFileSync(path.join(userData, 'User', 'settings.json'), JSON.stringify({
    'cactus.apiUrl': apiUrl,
    'workbench.startupEditor': 'none',
    'telemetry.telemetryLevel': 'off',
    'update.mode': 'none',
    'extensions.autoUpdate': false,
  }, null, 2));

  const reused = await serverRunning();
  if (reused) {
    console.log(`Using the Cactus server already running on ${apiUrl}; it is left running.`);
  } else {
    console.log(`Starting the Cactus server on ${apiUrl} with ${host.python}${host.distro ? ` in ${host.distro}` : ''}`);
    await startServer();
  }
  // The suite's own count of failures (suite/index.ts), not the editor's exit code alone.
  const result = path.join(cache, `cactus-result${profile}.json`);
  fs.rmSync(result, { force: true });
  try {
    await runTests({
      vscodeExecutablePath: editor || await downloadedVSCode(),
      extensionDevelopmentPath: extensionRoot,
      extensionTestsPath: path.join(__dirname, 'suite', 'index'),
      launchArgs: [
        `--user-data-dir=${userData}`, `--extensions-dir=${path.join(cache, `cactus-extensions${profile}`)}`,
        // Cursor opens its agents' window (Glass) by default, which loads no extension's contributions.
        ...(profile === '-cursor' ? ['--no-glass'] : []),
      ],
      extensionTestsEnv: { CACTUS_EXT_RESULT: result },
    });
    if (!fs.existsSync(result)) {
      console.error('The integration tests did not finish: the suite wrote no result.');
      return 1;
    }
    const { failures } = JSON.parse(fs.readFileSync(result, 'utf8')) as { failures: number };
    if (failures > 0) {
      console.error(`The integration tests failed: ${failures} test(s) failed (the editor exited 0)`);
      return 1;
    }
    return 0;
  } catch (error) {
    console.error(`The integration tests failed: ${error}`);
    return 1;
  } finally {
    await saveServerLog().catch((error) => console.error(`Could not save the server's log: ${error}`));
    if (!reused) {
      await stopServer();
    }
  }
}

async function saveServerLog(): Promise<void> {
  if (!host.artifacts) {
    return;
  }
  fs.mkdirSync(host.artifacts, { recursive: true });
  // The last server's: each start rewrites it (the restart test's, after a full run).
  const log = await readHostFile(hostJoin(await cactusBase(), 'api.log'));
  if (log !== undefined) {
    fs.writeFileSync(path.join(host.artifacts, 'cactus-api.log'), log);
  }
}

main().then((code) => process.exit(code), (error) => {
  console.error(error);
  process.exit(1);
});
