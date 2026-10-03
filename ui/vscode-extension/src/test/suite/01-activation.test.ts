/**
 * The extension starts against the real server: it activates, every command
 * it declares exists, and it signs in (REST, WebSocket and the Web UI's
 * one-time login code) with the token the server keeps in ~/.cactus.
 */

import * as assert from 'assert';
import * as vscode from 'vscode';
import type { SessionSummary } from '../../types';
import { apiUrl, callApi, readApiToken } from '../host';
import { activated, EXTENSION_ID, labelOf, ui, waitFor } from './helpers';

describe('Activation and sign-in', function () {
  it('activates and hands the tests its views', async function () {
    const api = await activated();
    assert.ok(vscode.extensions.getExtension(EXTENSION_ID)?.isActive);
    assert.ok(api.sessionProvider && api.permissionProvider && api.reportProvider && api.ws);
  });

  it('registers every command package.json declares, and no undeclared one', async function () {
    await activated();
    const declared: string[] = (vscode.extensions.getExtension(EXTENSION_ID)?.packageJSON.contributes.commands ?? [])
      .map((c: { command: string }) => c.command);
    assert.ok(declared.length > 0, 'package.json declares no command');
    // The editor's own commands for each view the extension contributes (focus, open, move, hide...).
    const views: string[] = Object.values(
      (vscode.extensions.getExtension(EXTENSION_ID)?.packageJSON.contributes.views ?? {}) as Record<string, { id: string }[]>,
    ).flat().map((v) => v.id);
    const generated = (c: string) => views.some((view) => c.startsWith(`${view}.`) && !declared.includes(c));
    const registered = (await vscode.commands.getCommands(true))
      .filter((c) => c.startsWith('cactus.') && !generated(c));
    assert.deepStrictEqual(declared.filter((c) => !registered.includes(c)), [], 'declared but not registered');
    assert.deepStrictEqual(registered.filter((c) => !declared.includes(c)), [], 'registered but not declared');
  });

  it('signs in: the Sessions view lists what the server lists', async function () {
    const api = await activated();
    const server = await callApi<SessionSummary[]>('GET', '/sessions');
    const items = await api.sessionProvider.getChildren();
    assert.notStrictEqual(labelOf(items[0]), 'Error loading sessions', String(items[0]?.description));
    if (server.length === 0) {
      assert.deepStrictEqual(items.map(labelOf), ['No sessions']);
    } else {
      assert.deepStrictEqual(items.map((i) => i.session?.session_id), server.map((s) => s.session_id));
    }
  });

  it('opens the WebSocket with the token', async function () {
    const api = await activated();
    await waitFor('the WebSocket to connect', () => api.ws.isConnected, 60_000);
  });

  it('opens the Web UI signed in, with a login code the server accepts once', async function () {
    await activated();
    const before = ui.opened.length;
    await vscode.commands.executeCommand('cactus.openWebUI');
    const uri = await waitFor('the Web UI to be opened', () => ui.opened[before]);
    assert.match(uri.toString(true), /^http:\/\/127\.0\.0\.1:\d+\/\?theme=(light|dark)#\/\?login=/);
    const code = new URLSearchParams(uri.fragment.split('?')[1]).get('login');
    assert.ok(code, `no login code in ${uri.toString(true)}`);
    const exchange = (c: string) => fetch(`${apiUrl}/api/auth/exchange`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code: c }),
    });
    const first = await exchange(code);
    assert.strictEqual(first.status, 200, await first.clone().text());
    assert.strictEqual(((await first.json()) as { token: string }).token, await readApiToken());
    assert.strictEqual((await exchange(code)).status, 401, 'a login code works once');
  });
});
