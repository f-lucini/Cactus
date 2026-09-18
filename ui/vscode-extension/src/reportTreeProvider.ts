/**
 * TreeView provider for reports.
 */

import * as vscode from 'vscode';
import { ApiClient } from './api';
import type { ReportSummary } from './types';

export class ReportTreeProvider implements vscode.TreeDataProvider<ReportTreeItem> {
  private _onDidChangeTreeData = new vscode.EventEmitter<ReportTreeItem | undefined>();
  readonly onDidChangeTreeData = this._onDidChangeTreeData.event;

  private reports: ReportSummary[] = [];

  constructor(private api: ApiClient) {}

  refresh(): void {
    this._onDidChangeTreeData.fire(undefined);
  }

  getTreeItem(element: ReportTreeItem): vscode.TreeItem {
    return element;
  }

  async getChildren(element?: ReportTreeItem): Promise<ReportTreeItem[]> {
    if (element) {
      return [];
    }

    try {
      this.reports = await this.api.getReports();
    } catch (error) {
      const item = new ReportTreeItem(
        'Error loading reports',
        vscode.TreeItemCollapsibleState.None
      );
      item.description = error instanceof Error ? error.message : 'Unknown error';
      item.iconPath = new vscode.ThemeIcon('error');
      return [item];
    }

    if (this.reports.length === 0) {
      const item = new ReportTreeItem(
        'No reports available',
        vscode.TreeItemCollapsibleState.None
      );
      item.description = 'Complete a session to generate a report';
      return [item];
    }

    return this.reports.map((report) => {
      const workspaceName = report.workspace?.split('/').pop() || 'Unknown';
      const item = new ReportTreeItem(
        workspaceName,
        vscode.TreeItemCollapsibleState.None
      );

      item.report = report;
      item.description = report.session_id;
      item.tooltip = this.buildTooltip(report);

      if (report.has_report) {
        item.iconPath = new vscode.ThemeIcon('file-text');
        item.contextValue = 'hasReport';
        item.command = {
          command: 'claudeSession.viewReport',
          title: 'View Report',
          arguments: [report.session_id],
        };
      } else {
        item.iconPath = new vscode.ThemeIcon('file-add');
        item.contextValue = 'noReport';
        item.command = {
          command: 'claudeSession.generateReport',
          title: 'Generate Report',
          arguments: [report.session_id],
        };
      }

      return item;
    });
  }

  private buildTooltip(report: ReportSummary): vscode.MarkdownString {
    const md = new vscode.MarkdownString();
    md.appendMarkdown(`**Session:** ${report.session_id}\n\n`);
    if (report.workspace) {
      md.appendMarkdown(`**Workspace:** ${report.workspace}\n\n`);
    }
    md.appendMarkdown(`**Profiles:** ${report.profiles.join(', ') || 'None'}\n\n`);
    if (report.start_time) {
      md.appendMarkdown(`**Started:** ${new Date(report.start_time).toLocaleString()}\n\n`);
    }
    if (report.end_time) {
      md.appendMarkdown(`**Ended:** ${new Date(report.end_time).toLocaleString()}\n\n`);
    }
    if (report.has_report) {
      md.appendMarkdown(`✅ Report available`);
      if (report.report_generated_at) {
        md.appendMarkdown(` (${new Date(report.report_generated_at).toLocaleString()})`);
      }
    } else {
      md.appendMarkdown(`⏳ No report yet - click to generate`);
    }
    return md;
  }
}

export class ReportTreeItem extends vscode.TreeItem {
  report?: ReportSummary;

  constructor(
    label: string,
    collapsibleState: vscode.TreeItemCollapsibleState
  ) {
    super(label, collapsibleState);
  }
}
