/**
 * Paths the extension sends to the API must be paths of the machine the
 * server runs on. With VS Code on Windows and the server in WSL (a folder
 * opened as \\wsl.localhost\<distro>\... without the Remote-WSL extension)
 * `uri.fsPath` is a Windows path the Linux server rejects as not absolute.
 */

const WSL_UNC_RE = /^[\\/]{2}wsl(?:\.localhost|\$)[\\/][^\\/]+(?:[\\/](.*))?$/i;
const DRIVE_RE = /^([a-zA-Z]):[\\/](.*)$/;

/**
 * `fsPath` (from this VS Code) as the server on `serverPlatform`
 * (`sys.platform`) sees it. Only Windows -> Linux needs a translation:
 * `\\wsl.localhost\<distro>\a\b` -> `/a/b`, `C:\a\b` -> `/mnt/c/a/b`.
 */
export function toServerPath(fsPath: string, serverPlatform: string | undefined, clientPlatform: string = process.platform): string {
  if (clientPlatform !== 'win32' || serverPlatform === 'win32' || serverPlatform === undefined) {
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
 * The folder name a view shows for a workspace path, '' when there is none.
 * Both separators: the server's paths are Windows ones (`C:\a\b`) when it
 * runs on native Windows, POSIX ones otherwise, whatever this VS Code runs on.
 */
export function workspaceName(workspace: string | null | undefined): string {
  return workspace?.replace(/[\\/]+$/, '').split(/[\\/]/).pop() ?? '';
}
