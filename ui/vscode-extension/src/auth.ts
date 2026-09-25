/**
 * The API token (api/auth.py): read from the file the server keeps in
 * ~/.cactus on the machine it runs on. The extension runs as the same user on
 * the same machine, so nothing is typed or stored in settings.
 *
 * With VS Code on Windows and the server in WSL the file is in the distro:
 * the health check names it, and it is read through \\wsl.localhost.
 */

import { createHmac, randomBytes } from 'crypto';
import { promises as fs } from 'fs';
import * as os from 'os';
import * as path from 'path';

export interface ServerInfo {
  platform?: string;
  token_file?: string;
  wsl_distro?: string | null;
}

/** Where the token file is, seen from this machine. */
export function tokenFilePath(server: ServerInfo | undefined, clientPlatform: string = process.platform): string {
  if (clientPlatform === 'win32' && server?.platform && server.platform !== 'win32'
      && server.wsl_distro && server.token_file?.startsWith('/')) {
    return `\\\\wsl.localhost\\${server.wsl_distro}${server.token_file.replace(/\//g, '\\')}`;
  }
  return path.join(os.homedir(), '.cactus', 'api-token');
}

export async function readToken(server: ServerInfo | undefined): Promise<string | undefined> {
  try {
    const value = (await fs.readFile(tokenFilePath(server), 'ascii')).trim();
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
