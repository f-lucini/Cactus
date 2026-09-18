/**
 * API client hook with React Query-like interface.
 */

import { useCallback, useEffect, useState } from 'react';
import type {
  ConfigResponse,
  PermissionResponseRequest,
  ReportContent,
  ReportSummary,
  SessionDetail,
  SessionSummary,
  StartSessionRequest,
} from '../types';

const DEFAULT_BASE_URL = 'http://127.0.0.1:8420';

export interface ApiClientOptions {
  baseUrl?: string;
}

export interface ApiError extends Error {
  status?: number;
  detail?: string;
}

async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  baseUrl: string = DEFAULT_BASE_URL
): Promise<T> {
  const url = `${baseUrl}/api${path}`;
  
  const response = await fetch(url, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...options.headers,
    },
  });

  if (!response.ok) {
    const error: ApiError = new Error(`API error: ${response.status}`);
    error.status = response.status;
    try {
      const body = await response.json();
      error.detail = body.detail || body.error;
      error.message = error.detail || error.message;
    } catch {
      // Ignore JSON parse errors
    }
    throw error;
  }

  // Handle 204 No Content
  if (response.status === 204) {
    return undefined as T;
  }

  return response.json();
}

// --- Individual hooks for each endpoint ---

export function useSessions(baseUrl?: string) {
  const [data, setData] = useState<SessionSummary[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);

  const refetch = useCallback(async () => {
    setLoading(true);
    try {
      const sessions = await apiFetch<SessionSummary[]>('/sessions', {}, baseUrl);
      setData(sessions);
      setError(null);
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setLoading(false);
    }
  }, [baseUrl]);

  useEffect(() => {
    refetch();
  }, [refetch]);

  return { data, error, loading, refetch };
}

export function useSession(sessionId: string | null, baseUrl?: string) {
  const [data, setData] = useState<SessionDetail | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(false);

  const refetch = useCallback(async () => {
    if (!sessionId) {
      setData(null);
      return;
    }
    setLoading(true);
    try {
      const session = await apiFetch<SessionDetail>(`/sessions/${sessionId}`, {}, baseUrl);
      setData(session);
      setError(null);
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setLoading(false);
    }
  }, [sessionId, baseUrl]);

  useEffect(() => {
    refetch();
  }, [refetch]);

  return { data, error, loading, refetch };
}

export function useReports(baseUrl?: string) {
  const [data, setData] = useState<ReportSummary[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);

  const refetch = useCallback(async () => {
    setLoading(true);
    try {
      const reports = await apiFetch<ReportSummary[]>('/reports', {}, baseUrl);
      setData(reports);
      setError(null);
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setLoading(false);
    }
  }, [baseUrl]);

  useEffect(() => {
    refetch();
  }, [refetch]);

  return { data, error, loading, refetch };
}

export function useReport(sessionId: string | null, baseUrl?: string) {
  const [data, setData] = useState<ReportContent | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(false);

  const refetch = useCallback(async () => {
    if (!sessionId) {
      setData(null);
      return;
    }
    setLoading(true);
    try {
      const report = await apiFetch<ReportContent>(`/reports/${sessionId}`, {}, baseUrl);
      setData(report);
      setError(null);
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setLoading(false);
    }
  }, [sessionId, baseUrl]);

  useEffect(() => {
    refetch();
  }, [refetch]);

  return { data, error, loading, refetch };
}

export function useConfig(baseUrl?: string) {
  const [data, setData] = useState<ConfigResponse | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);

  const refetch = useCallback(async () => {
    setLoading(true);
    try {
      const config = await apiFetch<ConfigResponse>('/config', {}, baseUrl);
      setData(config);
      setError(null);
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setLoading(false);
    }
  }, [baseUrl]);

  useEffect(() => {
    refetch();
  }, [refetch]);

  return { data, error, loading, refetch };
}

// --- Mutation functions ---

export async function startSession(
  request: StartSessionRequest,
  baseUrl?: string
): Promise<{ session_id: string; status: string }> {
  return apiFetch('/sessions', {
    method: 'POST',
    body: JSON.stringify(request),
  }, baseUrl);
}

export async function stopSession(sessionId: string, baseUrl?: string): Promise<void> {
  return apiFetch(`/sessions/${sessionId}`, { method: 'DELETE' }, baseUrl);
}

export async function respondToPermission(
  sessionId: string,
  requestId: string,
  response: PermissionResponseRequest,
  baseUrl?: string
): Promise<void> {
  return apiFetch(`/sessions/${sessionId}/permissions/${requestId}`, {
    method: 'POST',
    body: JSON.stringify(response),
  }, baseUrl);
}

export async function generateReport(
  sessionId: string,
  options?: { level?: string; noAnalysis?: boolean },
  baseUrl?: string
): Promise<{ status: string; session_id: string }> {
  const params = new URLSearchParams();
  if (options?.level) params.set('level', options.level);
  if (options?.noAnalysis) params.set('no_analysis', 'true');
  
  const query = params.toString() ? `?${params}` : '';
  return apiFetch(`/reports/${sessionId}${query}`, { method: 'POST' }, baseUrl);
}

export async function updateConfig(
  updates: Partial<ConfigResponse>,
  baseUrl?: string
): Promise<ConfigResponse> {
  return apiFetch('/config', {
    method: 'PUT',
    body: JSON.stringify(updates),
  }, baseUrl);
}

export async function getAwsProfiles(baseUrl?: string): Promise<Array<{ name: string; region?: string }>> {
  return apiFetch('/config/profiles', {}, baseUrl);
}

export async function checkHealth(baseUrl?: string): Promise<{ status: string; version: string; sessions_active: number }> {
  return apiFetch('/health', {}, baseUrl);
}
