/**
 * TreeView provider for reports.
 */

import * as vscode from 'vscode';
import { ApiClient } from './api';
import { workspaceName } from './paths';
import type { ReportSummary } from './types';

// An analysis the model refused (analyzer.AnalysisRefused in the Python package): said as such, not as a failure.
const REFUSED = /refused to review the evidence/;

export class ReportTreeProvider implements vscode.TreeDataProvider<ReportTreeItem> {
  private _onDidChangeTreeData = new vscode.EventEmitter<ReportTreeItem | undefined>();
  readonly onDidChangeTreeData = this._onDidChangeTreeData.event;

  private reports: ReportSummary[] = [];
  // Each session's scan status at the previous refresh: a scan seen running
  // that then fails is said in a message, as the scan runs out of sight.
  private scanStatus = new Map<string, string>();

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
      this.announceScanOutcomes();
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
      item.description = 'Finish a session, then scan it';
      return [item];
    }

    return this.reports.map((report) => {
      const item = new ReportTreeItem(
        workspaceName(report.workspace) || 'Unknown',
        vscode.TreeItemCollapsibleState.None
      );

      item.report = report;
      item.description = report.session_id;
      item.tooltip = this.buildTooltip(report);
      const scan = report.scan?.status;

      if (scan === 'queued' || scan === 'running') {
        item.iconPath = new vscode.ThemeIcon('sync~spin');
        item.description = `scanning: ${report.scan?.stage || 'starting'}`;
        item.contextValue = report.has_report ? 'hasReport' : 'noReport';
        if (report.has_report) {
          item.command = { command: 'cactus.viewReport', title: 'View Report', arguments: [report.session_id] };
        }
      } else if (scan === 'failed' || scan === 'stale') {
        item.iconPath = new vscode.ThemeIcon('error', new vscode.ThemeColor('errorForeground'));
        item.description = scan === 'failed' ? 'scan failed: hover for why' : 'scan interrupted';
        item.contextValue = report.has_report ? 'hasReport' : 'noReport';
        item.command = report.has_report
          ? { command: 'cactus.viewReport', title: 'View Report', arguments: [report.session_id] }
          : { command: 'cactus.generateReport', title: 'Scan Session', arguments: [report.session_id] };
      } else if (report.has_report) {
        item.iconPath = new vscode.ThemeIcon('file-text');
        item.contextValue = 'hasReport';
        item.command = {
          command: 'cactus.viewReport',
          title: 'View Report',
          arguments: [report.session_id],
        };
      } else {
        item.iconPath = new vscode.ThemeIcon('file-add');
        item.contextValue = 'noReport';
        item.command = {
          command: 'cactus.generateReport',
          title: 'Scan Session',
          arguments: [report.session_id],
        };
      }

      return item;
    });
  }

  /** A scan seen queued or running that has now failed, or whose analysis failed, said in a message. */
  private announceScanOutcomes(): void {
    for (const report of this.reports) {
      const before = this.scanStatus.get(report.session_id);
      const scan = report.scan;
      this.scanStatus.set(report.session_id, scan?.status ?? '');
      if (!scan || (before !== 'queued' && before !== 'running')) continue;
      const name = workspaceName(report.workspace) || report.session_id;
      if (scan.status === 'failed') {
        void vscode.window.showErrorMessage(`Cactus: the scan of ${name} failed: ${scan.error || 'unknown error'}`);
      } else if (scan.status === 'done' && scan.analysis_error && REFUSED.test(scan.analysis_error)) {
        void vscode.window.showErrorMessage(`Cactus: the model refused to review ${name} (possible context bomb or attempt to blind the review): no AI review, inspect the parts the report lists by hand. ${scan.analysis_error}`);
      } else if (scan.status === 'done' && scan.analysis_error) {
        void vscode.window.showWarningMessage(`Cactus: the report of ${name} was written, but the model's analysis failed: ${scan.analysis_error}`);
      }
    }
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
    if (report.scan?.status === 'failed') {
      md.appendMarkdown(`❌ **The last scan failed:** `);
      md.appendText(report.scan.error || 'unknown error');
      md.appendMarkdown(`\n\n`);
    } else if (report.scan?.status === 'stale') {
      md.appendMarkdown(`⚠️ The last scan stopped without finishing: scan again.\n\n`);
    } else if (report.scan?.analysis_error) {
      md.appendMarkdown(REFUSED.test(report.scan.analysis_error)
        ? `⚠️ **The model refused to review this session (possible context bomb or attempt to blind the review):** `
        : `⚠️ **The model's analysis failed:** `);
      md.appendText(report.scan.analysis_error);
      md.appendMarkdown(`\n\n`);
    }
    if (report.has_report) {
      md.appendMarkdown(`✅ Report available`);
      if (report.report_generated_at) {
        md.appendMarkdown(` (${new Date(report.report_generated_at).toLocaleString()})`);
      }
    } else {
      md.appendMarkdown(`⏳ No report yet: click to scan the session`);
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
