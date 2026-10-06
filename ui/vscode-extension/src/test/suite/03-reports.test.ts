/**
 * The Reports view over two finished sessions written into ~/.cactus as the
 * server keeps them (meta.json, report.md): one scanned, one not, each named
 * after its workspace folder. Viewing opens the report; a scan the server
 * refuses is reported to the user.
 */

import * as assert from 'assert';
import { randomBytes } from 'crypto';
import * as vscode from 'vscode';
import { workspaceName } from '../../paths';
import { cactusBase, hostJoin, removeHostPath, writeHostFile } from '../host';
import { activated, labelOf, ui, waitFor } from './helpers';

const MARKER = `fixture-${randomBytes(4).toString('hex')}`;

function fixtureId(): string {
  return `cactus-${randomBytes(8).toString('hex')}`;  // session.generate_session_id
}

/** As Python's datetime.isoformat() writes it in meta.json. */
function isoTime(ms: number): string {
  return new Date(ms).toISOString().replace('Z', '+00:00');
}

describe('Reports view', function () {
  const scanned = fixtureId();
  const unscanned = fixtureId();
  let sessionsDir = '';

  before(async function () {
    sessionsDir = hostJoin(await cactusBase(), 'sessions');
    const now = Date.now();
    for (const [id, minutesAhead] of [[scanned, 1], [unscanned, 2]] as const) {
      const start = now + minutesAhead * 60_000;
      const meta = {
        session_id: id,
        // The newest, a little ahead of now: the server lists the ten latest sessions only, and the
        // same tests just run in another editor leave sessions of a minute ago.
        start_time: isoTime(start),
        end_time: isoTime(start + 30_000),
        workspace_path: hostJoin(await cactusBase(), '..', `cactus-ext-report-${id}`),
        profiles: [],
        accounts: [],
      };
      await writeHostFile(hostJoin(sessionsDir, id, 'meta.json'), JSON.stringify(meta, null, 2));
    }
    // The lock a scan in progress keeps: the server refuses another one, so no test scan reaches AWS.
    await writeHostFile(hostJoin(sessionsDir, unscanned, '.report-generating'), '');
    await writeHostFile(hostJoin(sessionsDir, scanned, 'report.md'),
      `# Activity report\n\nWritten by the VS Code extension tests: ${MARKER}\n`);
  });

  after(async function () {
    for (const id of [scanned, unscanned]) {
      await removeHostPath(hostJoin(sessionsDir, id));
    }
  });

  it('lists a scanned session to view and an unscanned one to scan', async function () {
    const api = await activated();
    const items = await api.reportProvider.getChildren();
    const done = items.find((i) => i.report?.session_id === scanned);
    const todo = items.find((i) => i.report?.session_id === unscanned);
    assert.ok(done && todo, `fixtures missing from the Reports view: ${items.map((i) => i.description).join(', ')}`);
    assert.strictEqual(done.contextValue, 'hasReport');
    assert.strictEqual(done.command?.command, 'cactus.viewReport');
    assert.strictEqual(todo.contextValue, 'noReport');
    assert.strictEqual(todo.command?.command, 'cactus.generateReport');
  });

  it('names each row after its workspace folder', async function () {
    const api = await activated();
    const items = await api.reportProvider.getChildren();
    for (const id of [scanned, unscanned]) {
      assert.strictEqual(labelOf(items.find((i) => i.report?.session_id === id) as vscode.TreeItem), `cactus-ext-report-${id}`);
    }
    // The one helper every view uses, on either kind of path whatever the platform here.
    assert.strictEqual(workspaceName('C:\\Users\\me\\project'), 'project');
    assert.strictEqual(workspaceName('\\\\wsl.localhost\\Ubuntu\\home\\me\\project\\'), 'project');
    assert.strictEqual(workspaceName('/home/me/project/'), 'project');
    assert.strictEqual(workspaceName(undefined), '');
  });

  it('opens a report as Markdown', async function () {
    await activated();
    await vscode.commands.executeCommand('cactus.viewReport', scanned);
    const document = await waitFor('the report to open', () =>
      vscode.workspace.textDocuments.find((d) => d.languageId === 'markdown' && d.getText().includes(MARKER)));
    assert.match(document.getText(), /^# Activity report/);
  });

  it('says so when a session has no report yet', async function () {
    await activated();
    await vscode.commands.executeCommand('cactus.viewReport', unscanned);
    await ui.waitForMessage(new RegExp(`Failed to load report: Report for session ${unscanned} not found`), 'error');
  });

  it('reports a scan the server refuses (one is already running)', async function () {
    await activated();
    ui.pickWith((items) => items.find((i) => i.label === 'critical'));
    ui.pickWith((items) => items.find((i) => i.label.startsWith('Evidence only')));
    await vscode.commands.executeCommand('cactus.generateReport', unscanned);
    await ui.waitForMessage(/Failed to start the scan: Report generation already in progress/, 'error');
  });
});
