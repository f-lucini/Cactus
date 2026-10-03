/**
 * What the suites share inside VS Code: the activated extension's views, a
 * stand-in for the person at the keyboard (Ui), waiting, and a proxy that
 * plays a server the extension must not trust.
 */

import * as assert from 'assert';
import * as http from 'http';
import type { AddressInfo } from 'net';
import * as vscode from 'vscode';
import type { PermissionTreeProvider } from '../../permissionTreeProvider';
import type { ReportTreeProvider } from '../../reportTreeProvider';
import type { SessionTreeProvider } from '../../sessionTreeProvider';
import type { WebSocketClient } from '../../websocket';
import { apiUrl, sleep } from '../host';

export const EXTENSION_ID = 'cactus.cactus';

/** What activate() returns under an extension test run (extension.ts). */
export interface CactusTestApi {
  sessionProvider: SessionTreeProvider;
  permissionProvider: PermissionTreeProvider;
  reportProvider: ReportTreeProvider;
  ws: WebSocketClient;
}

export async function activated(): Promise<CactusTestApi> {
  const extension = vscode.extensions.getExtension<CactusTestApi | undefined>(EXTENSION_ID);
  assert.ok(extension, `${EXTENSION_ID} is not loaded`);
  // Not `exports`: compiled to CommonJS, that name would shadow the module's own (EXTENSION_ID).
  const api = await extension.activate();
  assert.ok(api, 'the extension exported no views: it is not running as an extension test');
  return api;
}

export function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export function labelOf(item: vscode.TreeItem): string {
  return typeof item.label === 'string' ? item.label : item.label?.label ?? '';
}

export async function waitFor<T>(what: string, check: () => T | undefined | null | false | Promise<T | undefined | null | false>,
  timeoutMs = 30_000, intervalMs = 500): Promise<T> {
  const deadline = Date.now() + timeoutMs;
  let lastError: unknown;
  while (Date.now() < deadline) {
    try {
      const value = await check();
      if (value) {
        return value;
      }
    } catch (error) {
      lastError = error;
    }
    await sleep(intervalMs);
  }
  throw new Error(`timed out after ${timeoutMs / 1000} s waiting for ${what}${lastError ? ` (last error: ${lastError})` : ''}`);
}

export interface Shown {
  level: 'info' | 'warning' | 'error';
  text: string;
  modal: boolean;
  items: string[];
}

export interface PickShown {
  title?: string;
  items: vscode.QuickPickItem[];
}

type Picker = (items: vscode.QuickPickItem[], options?: vscode.QuickPickOptions) => vscode.QuickPickItem | undefined;

/**
 * The person at the keyboard: records every message, quick pick and external
 * link the extension shows, and answers with what a test queued (nothing,
 * like a dismissed notification, otherwise). Replacing the functions on the
 * `vscode` namespace works because the extension and its tests, loaded from
 * the same folder, share one API object.
 */
export class Ui {
  readonly shown: Shown[] = [];
  readonly picks: PickShown[] = [];
  readonly opened: vscode.Uri[] = [];
  private replies: Array<{ match: RegExp; reply: string }> = [];
  private pickers: Picker[] = [];

  install(): void {
    const window = vscode.window as unknown as Record<string, unknown>;
    const levels = { showInformationMessage: 'info', showWarningMessage: 'warning', showErrorMessage: 'error' } as const;
    const showQuickPick = async (items: readonly vscode.QuickPickItem[] | Thenable<readonly vscode.QuickPickItem[]>,
      options?: vscode.QuickPickOptions) => this.pick([...await items], options);
    try {
      for (const [name, level] of Object.entries(levels)) {
        window[name] = (text: string, ...rest: unknown[]) => this.message(level, text, rest);
      }
      window.showQuickPick = showQuickPick;
      (vscode.env as unknown as Record<string, unknown>).openExternal = async (uri: vscode.Uri) => {
        this.opened.push(uri);  // never a real browser on the test machine
        return true;
      };
    } catch (error) {
      throw new Error(`cannot stand in for the user: this VS Code does not let the tests replace its window functions (${error})`);
    }
    assert.strictEqual(vscode.window.showQuickPick, showQuickPick, 'cannot stand in for the user: vscode.window ignored the replacement');
  }

  /** Answer the next message matching `match` with the button `reply`. */
  reply(match: RegExp, reply: string): void {
    this.replies.push({ match, reply });
  }

  /** Answer the next quick pick with what `picker` picks (undefined: dismissed). */
  pickWith(picker: Picker): void {
    this.pickers.push(picker);
  }

  async waitForMessage(match: RegExp, level?: Shown['level'], timeoutMs = 30_000): Promise<Shown> {
    return waitFor(`a message matching ${match}`, () => this.shown.find((m) => match.test(m.text) && (!level || m.level === level)),
      timeoutMs, 200);
  }

  private async message(level: Shown['level'], text: string, rest: unknown[]): Promise<unknown> {
    const options = typeof rest[0] === 'object' && rest[0] !== null && !('title' in rest[0])
      ? rest[0] as vscode.MessageOptions : undefined;
    const items = options ? rest.slice(1) : rest;
    const title = (item: unknown) => typeof item === 'string' ? item : (item as vscode.MessageItem).title;
    this.shown.push({ level, text, modal: !!options?.modal, items: items.map(title) });
    const index = this.replies.findIndex((r) => r.match.test(text));
    if (index < 0) {
      return undefined;
    }
    const [{ reply }] = this.replies.splice(index, 1);
    return items.find((item) => title(item) === reply);
  }

  private pick(items: vscode.QuickPickItem[], options?: vscode.QuickPickOptions): vscode.QuickPickItem | undefined {
    this.picks.push({ title: options?.title, items });
    const picker = this.pickers.shift();
    return picker ? picker(items, options) : undefined;
  }
}

export const ui = new Ui();

/** Point the extension at another server (a user setting: cactus.apiUrl is application-scoped). */
export async function useApiUrl(url: string): Promise<void> {
  await vscode.workspace.getConfiguration('cactus').update('apiUrl', url, vscode.ConfigurationTarget.Global);
}

/**
 * A server in front of the real one that the extension must handle with
 * care: it answers the health check from the real server but drops the proof
 * (it does not hold the token) or claims another API revision, and forwards
 * everything else. It records whether each request carried a token.
 */
export class HealthProxy {
  mode: { proof: boolean; revision?: number } = { proof: true };
  readonly seen: Array<{ path: string; authorized: boolean }> = [];
  private server = http.createServer((request, response) => this.forward(request, response));

  async start(): Promise<string> {
    // A WebSocket handshake gets nowhere: the client keeps retrying, as against any stranger.
    this.server.on('upgrade', (request, socket) => {
      this.seen.push({ path: request.url ?? '', authorized: !!request.headers.authorization });
      socket.destroy();
    });
    await new Promise<void>((resolve) => this.server.listen(0, '127.0.0.1', resolve));
    return `http://127.0.0.1:${(this.server.address() as AddressInfo).port}`;
  }

  async stop(): Promise<void> {
    this.server.closeAllConnections?.();
    await new Promise<void>((resolve) => this.server.close(() => resolve()));
  }

  healthChecks(): number {
    return this.seen.filter((s) => s.path.startsWith('/api/health')).length;
  }

  private forward(request: http.IncomingMessage, response: http.ServerResponse): void {
    const url = request.url ?? '/';
    this.seen.push({ path: url, authorized: !!request.headers.authorization });
    const target = new URL(apiUrl);
    const upstream = http.request({
      host: target.hostname, port: target.port, path: url, method: request.method,
      headers: { ...request.headers, host: target.host },
    }, (answer) => {
      if (!url.startsWith('/api/health')) {
        response.writeHead(answer.statusCode ?? 502, answer.headers);
        answer.pipe(response);
        return;
      }
      let body = '';
      answer.setEncoding('utf8').on('data', (d: string) => { body += d; }).on('end', () => {
        const health = JSON.parse(body) as Record<string, unknown>;
        if (!this.mode.proof) {
          health.proof = null;
        }
        if (this.mode.revision !== undefined) {
          health.api_revision = this.mode.revision;
        }
        response.writeHead(answer.statusCode ?? 200, { 'Content-Type': 'application/json' });
        response.end(JSON.stringify(health));
      });
    });
    upstream.on('error', () => {
      response.writeHead(502);
      response.end();
    });
    request.pipe(upstream);
  }
}
