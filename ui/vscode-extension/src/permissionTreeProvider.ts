/**
 * TreeView provider for the Permissions view: the requests waiting for an
 * answer, then, per running session, what it was granted on top of its
 * policies. A grant can be taken back (trash icon) and a session's AWS access
 * revoked (on the session row); the Web UI adds "remove all" and the details.
 */

import * as vscode from 'vscode';
import { ApiClient } from './api';
import type { GrantInfo, PermissionRequestInfo, SessionDetail, SessionSummary } from './types';
import { describeStatement } from './permissions';
import { workspaceName } from './paths';

export interface PermissionItem {
  sessionId: string;
  request: PermissionRequestInfo;
}

export class PermissionTreeProvider implements vscode.TreeDataProvider<PermissionTreeItem> {
  private _onDidChangeTreeData = new vscode.EventEmitter<PermissionTreeItem | undefined>();
  readonly onDidChangeTreeData = this._onDidChangeTreeData.event;

  private permissions: PermissionItem[] = [];
  private running: SessionDetail[] = [];

  constructor(private api: ApiClient) {}

  refresh(): void {
    this._onDidChangeTreeData.fire(undefined);
  }

  /** One detail per running session gives both its pending requests and its grants. */
  async loadPermissions(sessions: SessionSummary[]): Promise<void> {
    const details = await Promise.all(
      sessions.filter((s) => s.status === 'running').map((s) => this.api.getSession(s.session_id).catch(() => null))
    );
    // An API server started before an upgrade may not send the newer fields yet.
    this.running = details.filter((d): d is SessionDetail => d !== null).map((d) => ({
      ...d, granted_permissions: d.granted_permissions ?? [], pending_permissions: d.pending_permissions ?? [],
      credentials_revoked: d.credentials_revoked ?? false, permissions: d.permissions ?? [],
    }));
    this.permissions = this.running.flatMap((d) => d.pending_permissions.map((request) => ({ sessionId: d.session_id, request })));
    this._onDidChangeTreeData.fire(undefined);
  }

  addPermission(sessionId: string, request: PermissionRequestInfo): void {
    if (!this.permissions.some((p) => p.sessionId === sessionId && p.request.id === request.id)) {
      this.permissions.push({ sessionId, request });
    }
    this._onDidChangeTreeData.fire(undefined);
  }

  removePermission(sessionId: string, requestId: string): void {
    this.permissions = this.permissions.filter((p) => !(p.sessionId === sessionId && p.request.id === requestId));
    this._onDidChangeTreeData.fire(undefined);
  }

  removeSession(sessionId: string): void {
    this.permissions = this.permissions.filter((p) => p.sessionId !== sessionId);
    this.running = this.running.filter((d) => d.session_id !== sessionId);
    this._onDidChangeTreeData.fire(undefined);
  }

  all(): PermissionItem[] {
    return [...this.permissions];
  }

  getTreeItem(element: PermissionTreeItem): vscode.TreeItem {
    return element;
  }

  async getChildren(element?: PermissionTreeItem): Promise<PermissionTreeItem[]> {
    if (element?.session) {
      return this.grantItems(element.session);
    }
    if (element) {
      return [];
    }
    const pending = this.permissions.length > 0
      ? this.permissions.map((p) => this.requestItem(p))
      : [placeholder('No pending requests', 'check')];
    return [...pending, ...this.running.map((d) => this.sessionItem(d))];
  }

  private requestItem(p: PermissionItem): PermissionTreeItem {
    const item = new PermissionTreeItem(`Request #${p.request.id}`, vscode.TreeItemCollapsibleState.None);
    item.sessionId = p.sessionId;
    item.request = p.request;
    const analysing = p.request.analysis?.status === 'running' ? ' · analysing…' : '';
    const giving = p.request.remove?.length ? ` · gives back ${p.request.remove.length}` : '';
    const what = p.request.type === 'network' ? `network: ${(p.request.hosts || []).join(', ')}`
      : p.request.type === 'git-push' ? `push: ${p.request.branch}` : p.request.profile;
    item.description = `${truncate(what, 40)} - ${truncate(p.request.reason, 40)}${giving}${analysing}`;
    item.tooltip = this.buildTooltip(p);
    item.iconPath = new vscode.ThemeIcon('shield', new vscode.ThemeColor('notificationsWarningIcon.foreground'));
    item.contextValue = 'permissionRequest';
    item.command = { command: 'cactus.answerPermission', title: 'Answer', arguments: [item] };
    return item;
  }

  private sessionItem(d: SessionDetail): PermissionTreeItem {
    const name = workspaceName(d.workspace) || d.session_id;
    const item = new PermissionTreeItem(`Granted · ${name}`, vscode.TreeItemCollapsibleState.Expanded);
    item.session = d;
    item.sessionId = d.session_id;
    const count = d.granted_permissions.length;
    item.description = d.credentials_revoked ? 'AWS access revoked' : count ? `${count} granted` : 'nothing granted';
    item.tooltip = `${d.session_id}\n${(d.permissions || []).join(', ') || 'no AWS access'}`;
    item.iconPath = new vscode.ThemeIcon(d.credentials_revoked ? 'circle-slash' : 'key');
    // Revocation is offered only where there is AWS access left to revoke.
    item.contextValue = d.credentials_revoked || d.profiles.length === 0 ? 'grantedSessionClosed' : 'grantedSession';
    return item;
  }

  private grantItems(d: SessionDetail): PermissionTreeItem[] {
    if (d.credentials_revoked) {
      return [placeholder('The container runs without AWS access', 'info')];
    }
    if (d.granted_permissions.length === 0) {
      return [placeholder("Nothing beyond the session's policies", 'info')];
    }
    return d.granted_permissions.map((grant) => {
      const summary = grant.statements.map((s) => describeStatement(s).split(' → ')[0]).join(', ');
      const item = new PermissionTreeItem(`${grant.profile}: ${truncate(summary, 60)}`, vscode.TreeItemCollapsibleState.None);
      item.sessionId = d.session_id;
      item.grant = grant;
      item.description = grant.scope === 'workspace' ? 'saved for the workspace' : 'this session';
      item.tooltip = grantTooltip(grant);
      item.iconPath = new vscode.ThemeIcon('pass');
      item.contextValue = 'grant';
      return item;
    });
  }

  // What the container wrote (reason, calls, statements) goes in as text, never as
  // Markdown: it could fake a section of the tooltip or embed a remote image.
  private buildTooltip(p: PermissionItem): vscode.MarkdownString {
    const md = new vscode.MarkdownString();
    md.appendMarkdown(`**Permission Request #${p.request.id}**\n\n`);
    md.appendMarkdown(`**Session:** ${p.sessionId}\n\n`);
    if (p.request.type === 'network') {
      md.appendMarkdown(`**Hosts:** `).appendText((p.request.hosts || []).join(', ')).appendMarkdown(`\n\n`);
    } else if (p.request.type === 'git-push') {
      md.appendMarkdown(`**Branch:** `).appendText(p.request.branch || '').appendMarkdown(`\n\n`);
    } else {
      md.appendMarkdown(`**Profile:** `).appendText(p.request.profile).appendMarkdown(`\n\n`);
    }
    md.appendMarkdown(`**Reason:**\n`).appendText(p.request.reason).appendMarkdown(`\n\n`);
    if (p.request.expected_calls.length > 0) {
      md.appendMarkdown(`**Expected Calls:**\n`);
      p.request.expected_calls.forEach((call) => md.appendMarkdown(`- `).appendText(call).appendMarkdown(`\n`));
      md.appendMarkdown('\n');
    }
    md.appendMarkdown(`**Statements:** ${p.request.statements.length}\n\n`);
    p.request.statements.forEach((stmt, i) => {
      md.appendMarkdown(`${i + 1}. `).appendText(truncate(describeStatement(stmt), 80)).appendMarkdown(`\n`);
    });
    if (p.request.remove?.length) {
      md.appendMarkdown(`\n**Gives back:** ${p.request.remove.map((g) => `#${g.id}`).join(', ')}\n`);
    }
    if (p.request.analysis?.status === 'running') {
      md.appendMarkdown(`\n⏳ Analysis in progress (AI review, IAM Access Analyzer)…\n`);
    }
    if (p.request.warnings.length > 0) {
      md.appendMarkdown(`\n⚠️ **Warnings:**\n`);
      p.request.warnings.forEach((w) => md.appendMarkdown(`- `).appendText(w).appendMarkdown(`\n`));
    }
    return md;
  }
}

export class PermissionTreeItem extends vscode.TreeItem {
  sessionId?: string;
  request?: PermissionRequestInfo;
  session?: SessionDetail;
  grant?: GrantInfo;

  constructor(label: string, collapsibleState: vscode.TreeItemCollapsibleState) {
    super(label, collapsibleState);
  }
}

function placeholder(label: string, icon: string): PermissionTreeItem {
  const item = new PermissionTreeItem(label, vscode.TreeItemCollapsibleState.None);
  item.iconPath = new vscode.ThemeIcon(icon);
  return item;
}

function grantTooltip(grant: GrantInfo): vscode.MarkdownString {
  const md = new vscode.MarkdownString();
  md.appendMarkdown(`**${grant.id.startsWith('saved-') ? 'Saved for this workspace' : `Request #${grant.id}`}** (`).appendText(grant.profile).appendMarkdown(`)\n\n`);
  if (grant.reason) {
    md.appendText(grant.reason).appendMarkdown(`\n\n`);
  }
  for (const s of grant.statements) {
    md.appendMarkdown(`- `).appendText(describeStatement(s)).appendMarkdown(`\n`);
  }
  return md;
}

function truncate(text: string, maxLength: number): string {
  return text.length <= maxLength ? text : text.slice(0, maxLength - 3) + '...';
}
