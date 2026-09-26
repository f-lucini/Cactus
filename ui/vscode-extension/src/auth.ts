/**
 * The API token (api/auth.py): read from the file the server keeps in
 * ~/.cactus on the machine it runs on. The extension runs as the same user on
 * the same machine, so nothing is typed or stored in settings.
 *
 * With VS Code on Windows and the server in WSL the file is in the distro:
 * the health check names it, and it is read through \\wsl.localhost. That
 * answer is not trusted as it comes (anything may hold the port): only a
 * distro name and a ~/.cactus/api-token path are accepted, and the token is
 * used only once the server has proved it holds it (serverProofHolds).
 */

import { createHmac, randomBytes, timingSafeEqual } from 'crypto';
import { promises as fs } from 'fs';
import * as os from 'os';
import * as path from 'path';

export interface ServerInfo {
  platform?: string;
  token_file?: string;
  wsl_distro?: string | null;
  proof?: string | null;
  time?: number | null;
}

const DISTRO_RE = /^[A-Za-z0-9._-]{1,64}$/;
// A home directory's: a deeper .cactus could be one a container wrote through its workspace.
const WSL_TOKEN_FILE_RE = /^\/(?:home\/[A-Za-z0-9._-]+|root)\/\.cactus\/api-token$/;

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
