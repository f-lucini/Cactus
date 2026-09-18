/**
 * API client for the claude-session backend.
 */

import type {
  SessionSummary,
  SessionDetail,
  ReportSummary,
  ReportContent,
  PermissionRequestInfo,
} from './types';

const BASE_URL = '';

async function apiFetch<T>(path: string, options: RequestInit = {}): Promise<T> {
  const url = `${BASE_URL}/api${path}`;
  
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

// Health
export async function checkHealth(): Promise<{ status: string; version: string; sessions_active: number }> {
  return apiFetch('/health');
}

// Sessions
export async function getSessions(): Promise<SessionSummary[]> {
  return apiFetch('/sessions');
}

export async function getSession(sessionId: string): Promise<SessionDetail> {
  return apiFetch(`/sessions/${sessionId}`);
}

export async function startSession(
  workspace: string,
  options?: {
    profiles?: string[];
    askAccess?: boolean;
    launchIde?: boolean;
  }
): Promise<{ session_id: string; status: string }> {
  return apiFetch('/sessions', {
    method: 'POST',
    body: JSON.stringify({
      workspace,
      profiles: options?.profiles,
      ask_access: options?.askAccess,
      launch_ide: options?.launchIde ?? true,
    }),
  });
}

export async function stopSession(sessionId: string): Promise<void> {
  return apiFetch(`/sessions/${sessionId}`, { method: 'DELETE' });
}

// Permissions
export async function getPermissions(sessionId: string): Promise<PermissionRequestInfo[]> {
  return apiFetch(`/sessions/${sessionId}/permissions`);
}

export async function respondToPermission(
  sessionId: string,
  requestId: string,
  action: 'approve' | 'deny' | 'always'
): Promise<void> {
  return apiFetch(`/sessions/${sessionId}/permissions/${requestId}`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  });
}

// Reports
export async function getReports(): Promise<ReportSummary[]> {
  return apiFetch('/reports');
}

export async function getReportContent(sessionId: string): Promise<ReportContent> {
  return apiFetch(`/reports/${sessionId}`);
}

export async function generateReport(sessionId: string): Promise<{ status: string; session_id: string }> {
  return apiFetch(`/reports/${sessionId}`, { method: 'POST' });
}

// Config
export async function getAwsProfiles(): Promise<Array<{ name: string; region?: string }>> {
  return apiFetch('/config/profiles');
}
