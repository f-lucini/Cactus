/**
 * What the extension does with a server it cannot simply trust, played by a
 * proxy in front of the real one: one that cannot prove it holds the token
 * gets none and the user is told, and one on another API revision brings up
 * the update notice (extension and server come from one checkout).
 */

import * as assert from 'assert';
import * as vscode from 'vscode';
import { API_REVISION } from '../../api';
import { apiUrl, health, sleep } from '../host';
import { activated, HealthProxy, labelOf, ui, useApiUrl, waitFor } from './helpers';

describe('Servers the extension must not simply trust', function () {
  const proxy = new HealthProxy();
  let proxyUrl = '';

  before(async function () {
    proxyUrl = await proxy.start();
  });

  afterEach(async function () {
    // Back to the real server, signed in again, before the next test.
    await useApiUrl(apiUrl);
    const api = await activated();
    await vscode.commands.executeCommand('cactus.reconnectWebSocket');
    await waitFor('the WebSocket to reconnect to the real server', () => api.ws.isConnected, 60_000);
  });

  after(async function () {
    await proxy.stop();
  });

  it('is built for the API revision of the server from the same checkout', async function () {
    const info = await health();
    assert.strictEqual(info?.api_revision, API_REVISION,
      'api/main.py API_REVISION and ui/vscode-extension/src/api.ts API_REVISION differ: raise them together');
  });

  it('sends no token to a server that cannot prove it holds it, and shows why nothing loads', async function () {
    const api = await activated();
    proxy.mode = { proof: false };
    await useApiUrl(proxyUrl);
    // A reconnect checks the server again; until then the client may still use
    // the token the real server proved it held (see the report on cactus.apiUrl).
    const checks = proxy.healthChecks();
    await vscode.commands.executeCommand('cactus.reconnectWebSocket');
    await waitFor('the extension to check the proxy', () => proxy.healthChecks() > checks);
    await sleep(1000);  // a refresh that took the old token before the check lands first
    const from = proxy.seen.length;

    const items = await api.sessionProvider.getChildren();
    assert.strictEqual(labelOf(items[0]), 'Error loading sessions');
    assert.match(String(items[0].description), /Not signed in/);
    const reports = await api.reportProvider.getChildren();
    assert.strictEqual(labelOf(reports[0]), 'Error loading reports');

    const opened = ui.opened.length;
    await vscode.commands.executeCommand('cactus.openWebUI');
    await ui.waitForMessage(/No Cactus server proved itself at/, 'error');
    assert.strictEqual(ui.opened.length, opened, 'the Web UI was opened without a proven server');

    const sent = proxy.seen.slice(from).filter((s) => s.authorized).map((s) => s.path);
    assert.deepStrictEqual(sent, [], 'requests that carried the token to a server without proof');
  });

  it('asks to update the extension when the server is newer', async function () {
    await activated();
    proxy.mode = { proof: true, revision: API_REVISION + 1 };
    await useApiUrl(proxyUrl);
    await vscode.commands.executeCommand('cactus.reconnectWebSocket');
    const notice = await ui.waitForMessage(/This Cactus extension is older than the Cactus server/, 'warning');
    assert.deepStrictEqual(notice.items, ['Copy command']);
  });

  it('asks to restart the server when it is older, and says nothing once they agree again', async function () {
    await activated();
    proxy.mode = { proof: true, revision: API_REVISION - 1 };
    await useApiUrl(proxyUrl);
    await vscode.commands.executeCommand('cactus.reconnectWebSocket');
    const notice = await ui.waitForMessage(/The Cactus API server is older than this extension/, 'warning');
    assert.deepStrictEqual(notice.items, ['Copy command']);

    const notices = () => ui.shown.filter((m) => /older than (the Cactus server|this extension)/.test(m.text)).length;
    const before = notices();
    proxy.mode = { proof: true };
    const checks = proxy.healthChecks();
    await vscode.commands.executeCommand('cactus.reconnectWebSocket');
    await waitFor('the extension to check the proxy', () => proxy.healthChecks() > checks);
    await sleep(1000);
    assert.strictEqual(notices(), before);
  });
});
