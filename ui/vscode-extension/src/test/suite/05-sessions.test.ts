/**
 * The Sessions view against real sessions (Docker and the Dev Containers
 * CLI, no AWS): a `-p none` session started through the API as the Web UI
 * does, with its container up, announced over the WebSocket, shown running
 * under its workspace folder's name, stopped from the view, its container
 * gone; then started
 * again with the extension's own commands, after which the extension must
 * still hear about sessions started elsewhere. (The empty view: 01, on a
 * machine with no sessions yet.) After the permission tests.
 */

import * as assert from 'assert';
import * as path from 'path';
import * as vscode from 'vscode';
import type { SessionTreeItem } from '../../sessionTreeProvider';
import {
  callApi, cleanUp, containerExists, devcontainerUp, dockerUnavailable, newWorkspace, startSession,
  waitForStatus, type TestSession,
} from '../host';
import { activated, labelOf, ui, waitFor } from './helpers';

/** The view's row for a session, once the server lists it with `contextValue`. */
async function row(sessionId: string, contextValue: string, timeoutMs = 60_000): Promise<SessionTreeItem> {
  const api = await activated();
  return waitFor(`session ${sessionId} as ${contextValue} in the Sessions view`, async () =>
    (await api.sessionProvider.getChildren()).find((i) => i.session?.session_id === sessionId && i.contextValue === contextValue),
  timeoutMs, 1000);
}

/** Start a `-p none` session as the Web UI does and wait until it runs. */
async function startedElsewhere(workspace: string, sessions: TestSession[]): Promise<TestSession> {
  const session = await startSession(workspace, { no_aws: true });
  sessions.push(session);
  await waitForStatus(session.sessionId, ['running'], 20 * 60_000);
  return session;
}

/** Stop a session through the API and wait until it has. */
async function stopped(sessionId: string): Promise<void> {
  await callApi('DELETE', `/sessions/${sessionId}`);
  await waitForStatus(sessionId, ['stopped'], 120_000);
}

describe('Sessions view: a real -p none session', function () {
  this.timeout(45 * 60_000);  // the first start builds the images
  let workspace = '';
  const sessions: TestSession[] = [];

  before(async function () {
    const reason = await dockerUnavailable();
    if (reason) {
      console.log(`    skipped: ${reason}`);
      this.skip();
    }
    workspace = await newWorkspace('sessions');
  });

  after(async function () {
    if (workspace) {
      await cleanUp(workspace, sessions);
    }
  });

  it('shows a session started through the API as running, announced over the WebSocket, its container up', async function () {
    const session = await startedElsewhere(workspace, sessions);
    await ui.waitForMessage(new RegExp(`^Session ${session.sessionId} started$`), 'info');
    const item = await row(session.sessionId, 'runningSession');
    // path.basename on Windows takes both separators: the server's path is a WSL one there.
    assert.strictEqual(labelOf(item), path.basename(workspace), 'the row is not named after the workspace folder');
    const container = await devcontainerUp(session);
    assert.ok(await containerExists(container));
  });

  it('lists it in the Permissions view with no AWS access to grant or revoke', async function () {
    const api = await activated();
    const [session] = sessions;
    assert.ok(session, 'no session started');
    await vscode.commands.executeCommand('cactus.refresh');
    const items = await api.permissionProvider.getChildren();
    assert.strictEqual(labelOf(items[0]), 'No pending requests');
    const granted = items.find((i) => i.sessionId === session.sessionId);
    assert.ok(granted, `no "Granted" row for ${session.sessionId}: ${items.map(labelOf).join(', ')}`);
    assert.strictEqual(labelOf(granted), `Granted · ${path.basename(workspace)}`);
    assert.strictEqual(granted.contextValue, 'grantedSessionClosed');  // nothing to revoke
    assert.strictEqual(granted.description, 'nothing granted');
    assert.deepStrictEqual((await api.permissionProvider.getChildren(granted)).map(labelOf),
      ["Nothing beyond the session's policies"]);
  });

  it('shows its details', async function () {
    const [session] = sessions;
    assert.ok(session, 'no session started');
    ui.pickWith(() => undefined);
    const picks = ui.picks.length;
    await vscode.commands.executeCommand('cactus.viewSession', session.sessionId);
    const shown = await waitFor('the session details', () => ui.picks[picks]);
    const field = (label: string) => shown.items.find((i) => i.label === label)?.description;
    assert.strictEqual(field('Session ID'), session.sessionId);
    assert.strictEqual(field('Status'), 'running');
    assert.strictEqual(field('Permissions'), 'no AWS access');
    assert.ok(shown.items.some((i) => i.label.includes('Stop this session')));
  });

  it('stops it from the view after the confirmation, and its container is gone', async function () {
    const api = await activated();
    const [session] = sessions;
    assert.ok(session?.containerId, 'no session container');
    const item = await row(session.sessionId, 'runningSession');
    ui.reply(new RegExp(`^Stop session ${session.sessionId}\\?`), 'Stop');
    await vscode.commands.executeCommand('cactus.stopSession', item);
    const confirmation = ui.shown.find((m) => m.text.startsWith(`Stop session ${session.sessionId}?`));
    assert.ok(confirmation?.modal, 'stopping asks first, in a modal dialog');
    await ui.waitForMessage(new RegExp(`Session ${session.sessionId} stopping`), 'info');
    await waitForStatus(session.sessionId, ['stopped'], 120_000);
    await row(session.sessionId, 'stoppedSession');
    assert.ok(!(await containerExists(session.containerId)), 'the container outlived its session');
    await waitFor('its row to leave the Permissions view', async () => {
      await vscode.commands.executeCommand('cactus.refresh');
      return !(await api.permissionProvider.getChildren()).some((i) => i.sessionId === session.sessionId);
    });
  });

  it('starts it again with "Start Session Again"', async function () {
    const [first] = sessions;
    assert.ok(first, 'no stopped session');
    const item = await row(first.sessionId, 'stoppedSession');
    const shown = ui.shown.length;
    await vscode.commands.executeCommand('cactus.restartSession', item);
    const started = await ui.waitForMessage(new RegExp(`starting \\(restarted from ${first.sessionId}\\)`), 'info');
    assert.ok(ui.shown.indexOf(started) >= shown);
    const id = /^Session (\S+) starting/.exec(started.text)?.[1] as string;
    sessions.push({ sessionId: id, workspace });
    await waitForStatus(id, ['running'], 10 * 60_000);
    await row(id, 'runningSession');
    await stopped(id);
  });

  it('starts it again with "Edit & Start Session Again", the options kept', async function () {
    const last = sessions[sessions.length - 1];
    assert.ok(last, 'no stopped session');
    // Every option on one list: change the editor window to none, keep the rest, start.
    ui.pickWith((items) => items.find((i) => i.label.includes('Editor window')));
    ui.pickWith((items) => items.find((i) => i.label.includes('Do not open the editor')));
    ui.pickWith((items, options) => {
      assert.strictEqual(options?.title, 'Edit & Start again');
      assert.ok(items.find((i) => i.label.includes('Editor window'))?.description?.includes('--ide none'));
      return items.find((i) => i.label.includes('Start with these options'));
    });
    await vscode.commands.executeCommand('cactus.editAndRestartSession', last.sessionId);
    const started = await ui.waitForMessage(/^Session \S+ starting: cactus start -p none .*--ide none/, 'info');
    const id = /^Session (\S+) starting/.exec(started.text)?.[1] as string;
    assert.notStrictEqual(id, last.sessionId);
    sessions.push({ sessionId: id, workspace });
    await waitForStatus(id, ['running'], 10 * 60_000);
    await row(id, 'runningSession');
    await stopped(id);
  });

  it('still hears about sessions started elsewhere (the Web UI) after starting some itself', async function () {
    // A WebSocket that subscribes to a session hears only the sessions it
    // subscribed to (api/websocket.py): the extension's must never subscribe,
    // or the permission requests of the Web UI's sessions go unnoticed.
    const session = await startedElsewhere(workspace, sessions);
    await ui.waitForMessage(new RegExp(`^Session ${session.sessionId} started$`), 'info', 30_000);
    await stopped(session.sessionId);
  });
});
