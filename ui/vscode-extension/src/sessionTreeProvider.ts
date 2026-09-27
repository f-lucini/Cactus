/**
 * TreeView provider for sessions.
 */

import * as vscode from 'vscode';
import { ApiClient } from './api';
import type { SessionSummary } from './types';

export class SessionTreeProvider implements vscode.TreeDataProvider<SessionTreeItem> {
  private _onDidChangeTreeData = new vscode.EventEmitter<SessionTreeItem | undefined>();
  readonly onDidChangeTreeData = this._onDidChangeTreeData.event;

  private sessions: SessionSummary[] = [];

  constructor(private api: ApiClient) {}

  refresh(): void {
    this._onDidChangeTreeData.fire(undefined);
  }

  getTreeItem(element: SessionTreeItem): vscode.TreeItem {
    return element;
  }

  async getChildren(element?: SessionTreeItem): Promise<SessionTreeItem[]> {
    if (element) {
      return []; // No children for now
    }

    try {
      this.sessions = await this.api.getSessions();
    } catch (error) {
      // Show error in tree
      const item = new SessionTreeItem(
        'Error loading sessions',
        vscode.TreeItemCollapsibleState.None
      );
      item.description = error instanceof Error ? error.message : 'Unknown error';
      item.iconPath = new vscode.ThemeIcon('error');
      return [item];
    }

    if (this.sessions.length === 0) {
      const item = new SessionTreeItem(
        'No sessions',
        vscode.TreeItemCollapsibleState.None
      );
      item.description = 'Click + to start a new session';
      return [item];
    }

    return this.sessions.map((session) => {
      const workspaceName = session.workspace?.split('/').pop() || 'Unknown';
      const item = new SessionTreeItem(
        workspaceName,
        vscode.TreeItemCollapsibleState.None
      );

      item.session = session;
      // The backend lists every live session, then the latest run of each
      // workspace + permissions combination (up to 10): the permissions are
      // what tells two runs on the same workspace apart.
      item.description = describePermissions(session.permissions);
      item.tooltip = this.buildTooltip(session);

      // Status icon
      switch (session.status) {
        case 'running':
          item.iconPath = new vscode.ThemeIcon('play-circle', new vscode.ThemeColor('testing.runAction'));
          item.contextValue = 'runningSession';
          break;
        case 'starting':
          item.iconPath = new vscode.ThemeIcon('sync~spin');
          item.contextValue = 'startingSession';
          break;
        case 'stopping':
          item.iconPath = new vscode.ThemeIcon('sync~spin');
          item.contextValue = 'stoppingSession';
          break;
        case 'stopped':
          item.iconPath = new vscode.ThemeIcon('circle-outline');
          item.contextValue = 'stoppedSession';
          break;
        case 'error':
          item.iconPath = new vscode.ThemeIcon('error');
          item.contextValue = 'errorSession';
          break;
      }

      // Yellow triangle: broad IAM permissions, so the escalation guard was raised to medium
      if (Object.keys(session.guard_raised || {}).length > 0) {
        item.iconPath = new vscode.ThemeIcon('warning', new vscode.ThemeColor('notificationsWarningIcon.foreground'));
      }

      // Badge for pending permissions
      if (session.has_pending_permissions) {
        item.iconPath = new vscode.ThemeIcon('bell', new vscode.ThemeColor('notificationsWarningIcon.foreground'));
      }

      item.command = {
        command: 'cactus.viewSession',
        title: 'View Session',
        arguments: [session.session_id],
      };

      return item;
    });
  }

  private buildTooltip(session: SessionSummary): vscode.MarkdownString {
    const md = new vscode.MarkdownString();
    md.appendMarkdown(`**Session:** ${session.session_id}\n\n`);
    md.appendMarkdown(`**Status:** ${session.status}\n\n`);
    if (session.workspace) {
      md.appendMarkdown(`**Workspace:** ${session.workspace}\n\n`);
    }
    md.appendMarkdown(`**Permissions:** ${describePermissions(session.permissions)}\n\n`);
    if (describeAgents(session.agents, session.ide)) {
      md.appendMarkdown(`**Agent:** ${describeAgents(session.agents, session.ide)}\n\n`);
    }
    if (session.start_time) {
      md.appendMarkdown(`**Started:** ${new Date(session.start_time).toLocaleString()}\n\n`);
    }
    const raised = Object.keys(session.guard_raised || {});
    if (raised.length > 0) {
      md.appendMarkdown(`⚠️ **Escalation guard raised to medium** on ${raised.join(', ')}: broad IAM permissions, `
        + `so iam:PassRole, role creation and policy rewrites are denied\n\n`);
    }
    if (session.has_pending_permissions) {
      md.appendMarkdown(`⚠️ **Has pending permission requests**`);
    }
    return md;
  }
}

const AGENT_NAMES: Record<string, string> = { 'claude-code': 'Claude Code', codex: 'Codex' };
const EDITOR_NAMES: Record<string, string> = { vscode: 'VS Code', cursor: 'Cursor', kiro: 'Kiro' };

/** "Claude Code + Codex in VS Code": what a session ran, or '' when the server did not say. */
export function describeAgents(agents?: string[] | null, ide?: string | null): string {
  if (!agents?.length) return '';
  const names = agents.map((a) => AGENT_NAMES[a] || a).join(' + ');
  return ide ? `${names} in ${EDITOR_NAMES[ide] || ide}` : names;
}

/** `dev=PowerUserAccess, prod=ReadOnlyAccess`, or "no AWS access". */
export function describePermissions(permissions: string[] | undefined): string {
  return permissions && permissions.length > 0 ? permissions.join(', ') : 'no AWS access';
}

export class SessionTreeItem extends vscode.TreeItem {
  session?: SessionSummary;

  constructor(
    label: string,
    collapsibleState: vscode.TreeItemCollapsibleState
  ) {
    super(label, collapsibleState);
  }
}
