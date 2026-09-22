/**
 * API client for the cactus backend.
 */

import type {
  AwsProfile,
  ConfigFile,
  ConfigResponse,
  DirListing,
  DocPage,
  DocSummary,
  PathStat,
  PermissionAction,
  PermissionRequestInfo,
  PermissionStatement,
  PolicyFileSaved,
  ReportContent,
  ReportLevel,
  ReportSummary,
  SessionDetail,
  SessionStarted,
  SessionSummary,
  StartSessionOptions,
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
      const d = body.detail ?? body.error;
      detail = Array.isArray(d) ? d.map((e: { loc?: unknown[]; msg: string }) => `${(e.loc || []).slice(1).join('.')}: ${e.msg}`).join('; ') : d || detail;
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

function query(params: Record<string, string | boolean | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined) q.set(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : '';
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

export async function startSession(options: StartSessionOptions): Promise<SessionStarted> {
  return apiFetch('/sessions', { method: 'POST', body: JSON.stringify(options) });
}

/** Start a finished session again with the options it was started with (its `start_options`). */
export async function restartSession(sessionId: string, createWorkspace = false): Promise<SessionStarted> {
  return apiFetch(`/sessions/${sessionId}/restart`, { method: 'POST', body: JSON.stringify({ create_workspace: createWorkspace }) });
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
  action: PermissionAction,
  editedStatements?: PermissionStatement[]
): Promise<void> {
  return apiFetch(`/sessions/${sessionId}/permissions/${requestId}`, {
    method: 'POST',
    body: JSON.stringify({ action, edited_statements: editedStatements }),
  });
}

// Reports
export async function getReports(): Promise<ReportSummary[]> {
  return apiFetch('/reports');
}

export async function getReportContent(sessionId: string): Promise<ReportContent> {
  return apiFetch(`/reports/${sessionId}`);
}

export async function generateReport(
  sessionId: string,
  options: { level?: ReportLevel; noAnalysis?: boolean } = {}
): Promise<{ status: string; session_id: string }> {
  return apiFetch(`/reports/${sessionId}${query({ level: options.level, no_analysis: options.noAnalysis })}`, {
    method: 'POST',
  });
}

// Config
export async function getConfig(): Promise<ConfigResponse> {
  return apiFetch('/config');
}

export async function saveConfig(data: Record<string, unknown>): Promise<ConfigResponse> {
  return apiFetch('/config', { method: 'PUT', body: JSON.stringify({ data }) });
}

export async function getConfigFile(): Promise<ConfigFile> {
  return apiFetch('/config/file');
}

export async function saveConfigFile(content: string): Promise<ConfigFile> {
  return apiFetch('/config/file', { method: 'PUT', body: JSON.stringify({ content }) });
}

export async function getAwsProfiles(): Promise<AwsProfile[]> {
  return apiFetch('/config/profiles');
}

/** Save a policy typed in the UI under ~/.cactus/policies; the path goes into --policy-file. */
export async function savePolicyFile(content: string, name?: string): Promise<PolicyFileSaved> {
  return apiFetch('/config/policy-files', { method: 'POST', body: JSON.stringify({ content, name: name || null }) });
}

// Filesystem
export async function listDirectory(path?: string, files = false): Promise<DirListing> {
  return apiFetch(`/fs/list${query({ path, files: files || undefined })}`);
}

export async function statPath(path: string): Promise<PathStat> {
  return apiFetch(`/fs/stat${query({ path })}`);
}

export async function getRecentWorkspaces(): Promise<string[]> {
  return apiFetch('/workspaces');
}

// Documentation
export async function getDocs(): Promise<DocSummary[]> {
  return apiFetch('/documentation');
}

export async function getDoc(name: string): Promise<DocPage> {
  return apiFetch(`/documentation/${encodeURIComponent(name)}`);
}
