/**
 * TreeView provider for permission requests.
 */

import * as vscode from 'vscode';
import { ApiClient } from './api';
import type { PermissionRequestInfo, SessionSummary } from './types';

export interface PermissionItem {
  sessionId: string;
  request: PermissionRequestInfo;
}

export class PermissionTreeProvider implements vscode.TreeDataProvider<PermissionTreeItem> {
  private _onDidChangeTreeData = new vscode.EventEmitter<PermissionTreeItem | undefined>();
  readonly onDidChangeTreeData = this._onDidChangeTreeData.event;

  private permissions: PermissionItem[] = [];

  constructor(private api: ApiClient) {}

  refresh(): void {
    this._onDidChangeTreeData.fire(undefined);
  }

  async loadPermissions(sessions: SessionSummary[]): Promise<void> {
    this.permissions = [];
    
    for (const session of sessions) {
      if (session.status !== 'running' || !session.has_pending_permissions) {
        continue;
      }
      
      try {
        const requests = await this.api.getPermissions(session.session_id);
        for (const request of requests) {
          this.permissions.push({
            sessionId: session.session_id,
            request,
          });
        }
      } catch {
        // Ignore errors for individual sessions
      }
    }

    this._onDidChangeTreeData.fire(undefined);
  }

  addPermission(sessionId: string, request: PermissionRequestInfo): void {
    if (!this.permissions.some((p) => p.sessionId === sessionId && p.request.id === request.id)) {
      this.permissions.push({ sessionId, request });
    }
    this._onDidChangeTreeData.fire(undefined);
  }

  removePermission(sessionId: string, requestId: string): void {
    this.permissions = this.permissions.filter(
      (p) => !(p.sessionId === sessionId && p.request.id === requestId)
    );
    this._onDidChangeTreeData.fire(undefined);
  }

  removeSession(sessionId: string): void {
    this.permissions = this.permissions.filter((p) => p.sessionId !== sessionId);
    this._onDidChangeTreeData.fire(undefined);
  }

  all(): PermissionItem[] {
    return [...this.permissions];
  }

  getTreeItem(element: PermissionTreeItem): vscode.TreeItem {
    return element;
  }

  async getChildren(element?: PermissionTreeItem): Promise<PermissionTreeItem[]> {
    if (element) {
      return []; // No children
    }

    if (this.permissions.length === 0) {
      const item = new PermissionTreeItem(
        'No pending requests',
        vscode.TreeItemCollapsibleState.None
      );
      item.iconPath = new vscode.ThemeIcon('check');
      return [item];
    }

    return this.permissions.map((p) => {
      const item = new PermissionTreeItem(
        `Request #${p.request.id}`,
        vscode.TreeItemCollapsibleState.None
      );

      item.sessionId = p.sessionId;
      item.request = p.request;
      item.description = `${p.request.profile} - ${truncate(p.request.reason, 40)}`;
      item.tooltip = this.buildTooltip(p);
      item.iconPath = new vscode.ThemeIcon('shield', new vscode.ThemeColor('notificationsWarningIcon.foreground'));
      item.contextValue = 'permissionRequest';
      item.command = {
        command: 'cactus.answerPermission',
        title: 'Answer',
        arguments: [item],
      };

      return item;
    });
  }

  private buildTooltip(p: PermissionItem): vscode.MarkdownString {
    const md = new vscode.MarkdownString();
    md.appendMarkdown(`**Permission Request #${p.request.id}**\n\n`);
    md.appendMarkdown(`**Session:** ${p.sessionId}\n\n`);
    md.appendMarkdown(`**Profile:** ${p.request.profile}\n\n`);
    md.appendMarkdown(`**Reason:**\n${p.request.reason}\n\n`);
    
    if (p.request.expected_calls.length > 0) {
      md.appendMarkdown(`**Expected Calls:**\n`);
      p.request.expected_calls.forEach((call) => {
        md.appendMarkdown(`- ${call}\n`);
      });
      md.appendMarkdown('\n');
    }

    md.appendMarkdown(`**Statements:** ${p.request.statements.length}\n\n`);
    p.request.statements.forEach((stmt, i) => {
      const actions = Array.isArray(stmt.Action) ? stmt.Action.join(', ') : stmt.Action;
      md.appendMarkdown(`${i + 1}. ${truncate(actions, 60)}\n`);
    });

    if (p.request.warnings.length > 0) {
      md.appendMarkdown(`\n⚠️ **Warnings:**\n`);
      p.request.warnings.forEach((w) => {
        md.appendMarkdown(`- ${w}\n`);
      });
    }

    return md;
  }
}

export class PermissionTreeItem extends vscode.TreeItem {
  sessionId?: string;
  request?: PermissionRequestInfo;

  constructor(
    label: string,
    collapsibleState: vscode.TreeItemCollapsibleState
  ) {
    super(label, collapsibleState);
  }
}

function truncate(text: string, maxLength: number): string {
  if (text.length <= maxLength) {
    return text;
  }
  return text.slice(0, maxLength - 3) + '...';
}
