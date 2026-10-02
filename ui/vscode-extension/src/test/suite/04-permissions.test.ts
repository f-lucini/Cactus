/**
 * Permission requests end to end: a session with AWS access on
 * CACTUS_E2E_PROFILE (the cactus role deployed there, as tests/e2e need it),
 * `cactus-perm request` run in its container as the agent would, the request
 * in the Permissions view with a notification, approved and denied from the
 * view, the container reading the answers with `cactus-perm wait`, and the
 * grant taken back (that one changes IAM: only with CACTUS_E2E_AWS_WRITE=1).
 * A request can only be prepared against a profile's session policy, so
 * without AWS there is nothing to show: skipped.
 */

import * as assert from 'assert';
import * as vscode from 'vscode';
import type { PermissionTreeItem } from '../../permissionTreeProvider';
import {
  cleanUp, devcontainerUp, dockerUnavailable, host, newWorkspace, runOk, startSession, waitForStatus, type TestSession,
} from '../host';
import { activated, escapeRegExp, ui, waitFor } from './helpers';

describe('Permission requests (AWS)', function () {
  this.timeout(45 * 60_000);
  let workspace = '';
  let session: TestSession | undefined;
  let containerId = '';

  /** What the agent runs: the request on stdin, its id on stdout. */
  async function send(reason: string, action: string): Promise<string> {
    const request = {
      profile: host.awsProfile,
      reason,
      statements: [{ Effect: 'Allow', Action: [action], Resource: '*' }],
      expected_calls: ['aws s3 ls'],
    };
    const out = await runOk('docker', ['exec', '-i', '-u', 'vscode', containerId, 'cactus-perm', 'request'],
      { input: JSON.stringify(request) });
    return out.trim().split(/\r?\n/)[0];
  }

  /** What the agent reads back. */
  async function answer(id: string): Promise<{ status: string; message: string }> {
    const out = await runOk('docker', ['exec', '-u', 'vscode', containerId, 'cactus-perm', 'wait', id], { timeoutMs: 90_000 });
    return JSON.parse(out.trim()) as { status: string; message: string };
  }

  async function requestRow(id: string): Promise<PermissionTreeItem> {
    const api = await activated();
    return waitFor(`request #${id} in the Permissions view`, async () =>
      (await api.permissionProvider.getChildren()).find((i) => i.request?.id === id), 60_000);
  }

  async function grantedRow(): Promise<PermissionTreeItem> {
    const api = await activated();
    await vscode.commands.executeCommand('cactus.refresh');
    const row = (await api.permissionProvider.getChildren()).find((i) => i.session && i.sessionId === session?.sessionId);
    assert.ok(row, 'no "Granted" row for the session');
    return row;
  }

  before(async function () {
    if (!host.awsProfile) {
      // Any credentials the profile resolves to will do (SSO, keys, an instance role): `aws sts get-caller-identity --profile` must work.
      console.log('    skipped: set CACTUS_E2E_PROFILE to an AWS profile with the cactus role');
      this.skip();
    }
    const reason = await dockerUnavailable();
    if (reason) {
      console.log(`    skipped: ${reason}`);
      this.skip();
    }
    workspace = await newWorkspace('permissions');
    session = await startSession(workspace, {
      permissions: [host.awsProfile], roles: host.awsRole ? [host.awsRole] : [], ask_access: true,
    });
    await waitForStatus(session.sessionId, ['running'], 20 * 60_000);
    containerId = await devcontainerUp(session);
  });

  after(async function () {
    if (workspace) {
      await cleanUp(workspace, session ? [session] : []);
    }
  });

  let approvedId = '';

  it('shows a request from the container, with a notification', async function () {
    const api = await activated();
    approvedId = await send('Extension test: list the buckets', 's3:ListAllMyBuckets');
    await ui.waitForMessage(new RegExp(`^Permission request #${approvedId} \\(${escapeRegExp(host.awsProfile)}\\)`),
      'warning', 60_000);
    const item = await requestRow(approvedId);
    assert.strictEqual(item.contextValue, 'permissionRequest');
    assert.match(String(item.description), /list the buckets/);
    const sessions = await api.sessionProvider.getChildren();
    assert.ok(sessions.find((s) => s.session?.session_id === session?.sessionId)?.session?.has_pending_permissions);
  });

  it('approves it from the view: granted, and the container reads "approved"', async function () {
    const item = await requestRow(approvedId);
    await vscode.commands.executeCommand('cactus.approvePermission', item);
    await ui.waitForMessage(new RegExp(`Permission request #${approvedId}: approved for this session`), 'info', 120_000);
    assert.strictEqual((await answer(approvedId)).status, 'approved');
    const api = await activated();
    const grants = await api.permissionProvider.getChildren(await grantedRow());
    assert.ok(grants.some((g) => g.grant?.id === approvedId && g.contextValue === 'grant'),
      `no grant #${approvedId} under the session`);
  });

  it('denies another one from the view, and the container reads "denied"', async function () {
    const id = await send('Extension test: to be denied', 's3:ListBucket');
    const item = await requestRow(id);
    await vscode.commands.executeCommand('cactus.denyPermission', item);
    await ui.waitForMessage(new RegExp(`Permission request #${id}: denied`), 'info', 60_000);
    assert.strictEqual((await answer(id)).status, 'denied');
  });

  it('takes the grant back after the confirmation', async function () {
    if (!host.awsWrite) {
      // Taking a grant back writes the revocation Deny (an inline policy) on the cactus role.
      console.log('    skipped: changes IAM in the account (an inline policy on the cactus role): set CACTUS_E2E_AWS_WRITE=1');
      this.skip();
    }
    const api = await activated();
    const grant = (await api.permissionProvider.getChildren(await grantedRow())).find((g) => g.grant?.id === approvedId);
    assert.ok(grant, `no grant #${approvedId} to take back`);
    ui.reply(new RegExp(`^Take back permission #${approvedId}`), 'Take back');
    await vscode.commands.executeCommand('cactus.removeGrant', grant);
    await ui.waitForMessage(new RegExp(`Permission taken back from ${escapeRegExp(host.awsProfile)}`), 'info', 120_000);
    const left = await api.permissionProvider.getChildren(await grantedRow());
    assert.ok(!left.some((g) => g.grant?.id === approvedId), 'the grant is still listed');
  });
});
