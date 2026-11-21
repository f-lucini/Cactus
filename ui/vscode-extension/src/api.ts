/**
 * API client for the cactus backend.
 */

import * as vscode from 'vscode';
import type {
  ConfigInfo,
  NotificationList,
  PermissionAction,
  PermissionRequestInfo,
  PermissionStatement,
  ReportLevel,
  ReportSummary,
  SessionDetail,
  SessionSummary,
  StartSessionOptions,
} from './types';
import { newChallenge, readToken, serverProofHolds, type ServerInfo } from './auth';

const DEFAULT_API_URL = 'http://127.0.0.1:8420';
// The API revision this build relies on (api/main.py API_REVISION, as the Web
// UI's REQUIRED_API_REVISION): a server that reports another one was updated
// without this extension, or the other way round (see onRevision).
export const API_REVISION = 14;
// The token goes only to this machine's loopback: a user setting cannot point it elsewhere either.
const LOOPBACK_RE = /^http:\/\/(?:127\.0\.0\.1|localhost):\d{1,5}$/;

export class ApiClient {
  // The token and the address of the server that proved it holds it: the proof
  // is worth nothing for another address (cactus.apiUrl changed).
  private proven: { baseUrl: string; token: string } | undefined;
  // The server's clock minus this one's, from the last health check (login codes are checked on the server's).
  private clockOffset = 0;
  // Called with the server's API revision at every health check that holds one.
  onRevision: ((revision: number) => void) | undefined;
  // The WSL distro the last server that proved itself runs in (VS Code on
  // Windows): kept after it stops, for starting it again in the same one.
  wslDistro: string | undefined;

  get baseUrl(): string {
    const configured = vscode.workspace.getConfiguration('cactus').get<string>('apiUrl', DEFAULT_API_URL).replace(/\/+$/, '');
    return LOOPBACK_RE.test(configured) ? configured : DEFAULT_API_URL;
  }

  /**
   * The API token for the server on `baseUrl`, read again when the server
   * refused the one held (a new token file). Handed out only after that
   * server has proved it holds the same token: something else may answer on
   * the port while the server is down, and must not be sent it. A token
   * proved by the server on another address (the setting changed since) is
   * dropped and the new one checked first.
   */
  async getToken(refresh = false, baseUrl: string = this.baseUrl): Promise<string | undefined> {
    if (refresh || this.proven?.baseUrl !== baseUrl) {
      this.proven = undefined;
      const challenge = newChallenge();
      let server: ServerInfo;
      try {
        server = (await (await fetch(`${baseUrl}/api/health?challenge=${challenge}`)).json()) as ServerInfo;
      } catch {
        return undefined;
      }
      const token = await readToken(server);
      this.proven = token && serverProofHolds(token, challenge, server.proof) ? { baseUrl, token } : undefined;
      if (this.proven && typeof server.wsl_distro === 'string') {
        this.wslDistro = server.wsl_distro;
      }
      this.clockOffset = typeof server.time === 'number' && Number.isFinite(server.time) ? server.time * 1000 - Date.now() : 0;
      if (typeof server.api_revision === 'number') {
        this.onRevision?.(server.api_revision);
      }
    }
    // Checked again on the way out: a concurrent check of another address may have replaced it meanwhile.
    return this.proven?.baseUrl === baseUrl ? this.proven.token : undefined;
  }

  /** Now on the server's clock, as of the last health check. */
  serverNow(): number {
    return Date.now() + this.clockOffset;
  }

  /** Where the Web UI is this time (its port changes at every server start). */
  async uiUrl(): Promise<string | undefined> {
    try {
      const { url } = await this.fetch<{ url: string }>('/ui');
      return /^http:\/\/127\.0\.0\.1:\d{1,5}$/.test(url) ? url : undefined;
    } catch {
      return undefined;
    }
  }

  private async fetch<T>(path: string, options: RequestInit = {}, retried = false): Promise<T> {
    // One address for the proof and the request: the setting may change while the proof is awaited.
    const baseUrl = this.baseUrl;
    const url = `${baseUrl}/api${path}`;
    const token = path === '/health' ? undefined : await this.getToken(retried, baseUrl);

    const response = await fetch(url, {
      ...options,
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...options.headers,
      },
    });

    if (response.status === 401 && !retried) {
      return this.fetch(path, options, true);
    }

    if (!response.ok) {
      let detail = `API error: ${response.status}`;
      try {
        const body = (await response.json()) as { detail?: unknown; error?: unknown };
        const d = body.detail ?? body.error;
        detail = Array.isArray(d)
          ? d.map((e: { loc?: unknown[]; msg: string }) => `${(e.loc || []).slice(1).join('.')}: ${e.msg}`).join('; ')
          : typeof d === 'string' && d ? d : detail;
      } catch {
        // Ignore JSON parse errors
      }
      throw new Error(detail);
    }

    if (response.status === 204) {
      return undefined as T;
    }

    return (await response.json()) as T;
  }

  async checkHealth(): Promise<{ status: string; version: string; sessions_active: number; platform?: string; authenticated?: boolean }> {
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

  async startSession(options: StartSessionOptions): Promise<{ session_id: string; status: string }> {
    return this.fetch('/sessions', { method: 'POST', body: JSON.stringify(options) });
  }

  async stopSession(sessionId: string): Promise<void> {
    return this.fetch(`/sessions/${sessionId}`, { method: 'DELETE' });
  }

  async restartSession(sessionId: string, createWorkspace = false): Promise<{ session_id: string; status: string; restarted_from: string; reconstructed: boolean }> {
    return this.fetch(`/sessions/${sessionId}/restart`, {
      method: 'POST',
      body: JSON.stringify({ create_workspace: createWorkspace }),
    });
  }

  // Permissions
  async getPermissions(sessionId: string): Promise<PermissionRequestInfo[]> {
    return this.fetch(`/sessions/${sessionId}/permissions`);
  }

  async respondToPermission(
    sessionId: string,
    requestId: string,
    action: PermissionAction,
    editedStatements?: PermissionStatement[]
  ): Promise<void> {
    return this.fetch(`/sessions/${sessionId}/permissions/${requestId}`, {
      method: 'POST',
      body: JSON.stringify({ action, edited_statements: editedStatements }),
    });
  }

  // Taking permissions back: the host issues new credentials without them; copies issued before stay
  // valid until they expire (on a cactus role they are revoked). The container keeps running.
  async removeGrant(sessionId: string, grantId: string): Promise<{ warnings: string[] }> {
    return this.fetch(`/sessions/${sessionId}/grants/${encodeURIComponent(grantId)}`, { method: 'DELETE' });
  }

  /** An agent at its usage limit: resume it at `at` (HH:MM, +2h, ISO; none: when the limit resets), now, or cancel. */
  async resumeSession(sessionId: string, action: 'schedule' | 'now' | 'cancel', at?: string | null): Promise<{ status: string; local?: string }> {
    return this.fetch(`/sessions/${sessionId}/resume`, { method: 'POST', body: JSON.stringify({ action, at: at ?? null }) });
  }

  async revokeCredentials(sessionId: string): Promise<{ warnings: string[] }> {
    return this.fetch(`/sessions/${sessionId}/revoke-credentials`, { method: 'POST' });
  }

  /** `aws sso login --no-browser` on the server's host for a profile's SSO login: where to approve it. */
  async startSignin(profile: string): Promise<{ profile: string; url: string; code: string }> {
    return this.fetch('/aws/signin', { method: 'POST', body: JSON.stringify({ profile }) });
  }

  // Reports
  async getReports(): Promise<ReportSummary[]> {
    return this.fetch('/reports');
  }

  async getReportContent(sessionId: string): Promise<{ session_id: string; markdown: string; generated_at?: string | null }> {
    return this.fetch(`/reports/${sessionId}`);
  }

  async generateReport(
    sessionId: string,
    options: { level?: ReportLevel; noAnalysis?: boolean } = {}
  ): Promise<{ status: string; session_id: string }> {
    const q = new URLSearchParams();
    if (options.level) q.set('level', options.level);
    if (options.noAnalysis) q.set('no_analysis', 'true');
    const query = q.toString();
    return this.fetch(`/reports/${sessionId}${query ? `?${query}` : ''}`, { method: 'POST' });
  }

  // Config
  async getConfig(): Promise<ConfigInfo> {
    return this.fetch('/config');
  }

  async getAwsProfiles(): Promise<Array<{ name: string; region?: string | null }>> {
    return this.fetch('/config/profiles');
  }

  async getRecentWorkspaces(): Promise<string[]> {
    return this.fetch('/workspaces');
  }

  // Notifications: raised by a finished activity analysis, and only when it
  // found dangerous actions or a security problem. An empty list is normal.
  async getNotifications(unreadOnly = true): Promise<NotificationList> {
    return this.fetch(`/notifications${unreadOnly ? '?unread_only=true' : ''}`);
  }

  /** `ids` omitted marks every notification read. */
  async markNotificationsRead(ids?: string[]): Promise<NotificationList> {
    return this.fetch('/notifications/read', {
      method: 'POST',
      body: JSON.stringify({ ids: ids ?? null }),
    });
  }
}
