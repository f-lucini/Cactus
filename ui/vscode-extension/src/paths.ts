/**
 * Paths the extension sends to the API must be paths of the machine the
 * server runs on. With VS Code on Windows and the server in WSL (a folder
 * opened as \\wsl.localhost\<distro>\... without the Remote-WSL extension)
 * `uri.fsPath` is a Windows path the Linux server rejects as not absolute,
 * and a path the server names must be translated back before this VS Code
 * opens it. The server never runs on Windows itself: there Cactus is
 * installed in WSL.
 */

const WSL_UNC_RE = /^[\\/]{2}wsl(?:\.localhost|\$)[\\/][^\\/]+(?:[\\/](.*))?$/i;
const DRIVE_RE = /^([a-zA-Z]):[\\/](.*)$/;
const MNT_RE = /^\/mnt\/([a-z])(?:\/(.*))?$/;
// A WSL distro name, as auth.ts accepts it from the health check.
const DISTRO_RE = /^[A-Za-z0-9._-]{1,64}$/;

/**
 * `fsPath` (from this VS Code) as the server on `serverPlatform`
 * (`sys.platform`) sees it. Only Windows -> Linux needs a translation:
 * `\\wsl.localhost\<distro>\a\b` -> `/a/b`, `C:\a\b` -> `/mnt/c/a/b`.
 */
export function toServerPath(fsPath: string, serverPlatform: string | undefined, clientPlatform: string = process.platform): string {
  if (clientPlatform !== 'win32' || serverPlatform === undefined) {
    return fsPath;
  }
  const wsl = WSL_UNC_RE.exec(fsPath);
  if (wsl) {
    return '/' + (wsl[1] ?? '').replace(/\\/g, '/');
  }
  const drive = DRIVE_RE.exec(fsPath);
  if (drive) {
    return `/mnt/${drive[1].toLowerCase()}/${drive[2].replace(/\\/g, '/')}`;
  }
  return fsPath;
}

/**
 * A path the server names (a WSL one) as this VS Code opens it. On Windows
 * `/mnt/c/a/b` -> `C:\a\b` and `/a/b` -> `\\wsl.localhost\<distro>\a\b`;
 * unchanged elsewhere, or when the distro is not known.
 */
export function toClientPath(serverPath: string, wslDistro: string | null | undefined,
  clientPlatform: string = process.platform): string {
  if (clientPlatform !== 'win32' || !serverPath.startsWith('/')) {
    return serverPath;
  }
  const drive = MNT_RE.exec(serverPath);
  if (drive) {
    return `${drive[1].toUpperCase()}:\\${(drive[2] ?? '').replace(/\//g, '\\')}`;
  }
  if (!wslDistro || !DISTRO_RE.test(wslDistro)) {
    return serverPath;
  }
  return `\\\\wsl.localhost\\${wslDistro}${serverPath.replace(/\//g, '\\')}`;
}

/** `-d <distro>` for wsl.exe, or nothing (the default distro) when it is not known. */
function distroArgs(wslDistro: string | null | undefined): string[] {
  return wslDistro && DISTRO_RE.test(wslDistro) ? ['-d', wslDistro] : [];
}

/**
 * The terminal `cactus-ui` is typed into: where the server runs. On Windows
 * that is a shell of the WSL distro (the one the server reported, else the
 * default one), started as WSL starts every terminal, a login shell, so the
 * PATH (~/.local/bin, where the install links cactus-ui) is the one of the
 * user's own WSL terminal. Elsewhere the default terminal.
 */
export function serverTerminalOptions(name: string, wslDistro: string | null | undefined,
  clientPlatform: string = process.platform): { name: string; shellPath?: string; shellArgs?: string[] } {
  if (clientPlatform !== 'win32') {
    return { name };
  }
  return { name, shellPath: 'wsl.exe', shellArgs: [...distroArgs(wslDistro), '--cd', '~'] };
}

/**
 * A `cactus-ui` command line to paste into this machine's terminal: on
 * Windows (PowerShell or cmd) through wsl.exe, in a login shell for the same
 * PATH. A command with a character PowerShell or cmd would read inside the
 * double quotes (a profile name may hold one) is left as it is, for a WSL
 * terminal.
 */
export function serverCommandLine(command: string, wslDistro: string | null | undefined,
  clientPlatform: string = process.platform): string {
  if (clientPlatform !== 'win32' || /["$`%^\\]/.test(command)) {
    return command;
  }
  return ['wsl.exe', ...distroArgs(wslDistro), '--', 'bash', '-lc', `"${command}"`].join(' ');
}

/**
 * The folder name a view shows for a workspace path, '' when there is none.
 * Both separators, so it is right on any path it is given, a Windows one
 * from this VS Code included.
 */
export function workspaceName(workspace: string | null | undefined): string {
  return workspace?.replace(/[\\/]+$/, '').split(/[\\/]/).pop() ?? '';
}
