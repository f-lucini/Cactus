/**
 * API client for the claude-session backend.
 */

import * as vscode from 'vscode';
import type {
  SessionSummary,
  SessionDetail,
  ReportSummary,
  PermissionRequestInfo,
} from './types';

export class ApiClient {
  private baseUrl: string;

  constructor() {
    this.baseUrl = this.getBaseUrl();
  }

  private getBaseUrl(): string {
    const config = vscode.workspace.getConfiguration('claudeSession');
    return config.get('apiUrl', 'http://127.0.0.1:8420');
  }

  private async fetch<T>(path: string, options: RequestInit = {}): Promise<T> {
    const url = `${this.baseUrl}/api${path}`;
    
    const response = await fetch(url, {
      ...options,
      headers: {
        'Content-Type': 'application/json',
        ...options.headers,
      },
    });

    if (!response.ok) {
      let detail = `API error: ${response.status}`;
      try {
        const body = await response.json();
        detail = body.detail || body.error || detail;
      } catch {
        // Ignore JSON parse errors
      }
      throw new Error(detail);
    }

    if (response.status === 204) {
      return undefined as T;
    }

    return response.json();
  }

  async checkHealth(): Promise<{ status: string; version: string; sessions_active: number }> {
    return this.fetch('/health');
  }

  async isServerRunning(): Promise<boolean> {
    try {
      await this.checkHealth();
      return true;
    } catch {
      return false;
    }
  }

  // Sessions
  async getSessions(): Promise<SessionSummary[]> {
    return this.fetch('/sessions');
  }

  async getSession(sessionId: string): Promise<SessionDetail> {
    return this.fetch(`/sessions/${sessionId}`);
  }

  async startSession(workspace: string, options?: {
    profiles?: string[];
    askAccess?: boolean;
    launchIde?: boolean;
  }): Promise<{ session_id: string; status: string }> {
    return this.fetch('/sessions', {
      method: 'POST',
      body: JSON.stringify({
        workspace,
        profiles: options?.profiles,
        ask_access: options?.askAccess,
        launch_ide: options?.launchIde ?? true,
      }),
    });
  }

  async stopSession(sessionId: string): Promise<void> {
    return this.fetch(`/sessions/${sessionId}`, { method: 'DELETE' });
  }

  // Permissions
  async getPermissions(sessionId: string): Promise<PermissionRequestInfo[]> {
    return this.fetch(`/sessions/${sessionId}/permissions`);
  }

  async respondToPermission(
    sessionId: string,
    requestId: string,
    action: 'approve' | 'deny' | 'always'
  ): Promise<void> {
    return this.fetch(`/sessions/${sessionId}/permissions/${requestId}`, {
      method: 'POST',
      body: JSON.stringify({ action }),
    });
  }

  // Reports
  async getReports(): Promise<ReportSummary[]> {
    return this.fetch('/reports');
  }

  async getReportContent(sessionId: string): Promise<{ session_id: string; markdown: string }> {
    return this.fetch(`/reports/${sessionId}`);
  }

  async generateReport(sessionId: string): Promise<{ status: string; session_id: string }> {
    return this.fetch(`/reports/${sessionId}`, { method: 'POST' });
  }

  // AWS Profiles
  async getAwsProfiles(): Promise<Array<{ name: string; region?: string }>> {
    return this.fetch('/config/profiles');
  }
}
