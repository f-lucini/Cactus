/**
 * TypeScript types matching the API models (simplified for extension use).
 */

export type SessionStatus = 'starting' | 'running' | 'stopping' | 'stopped' | 'error';
export type CredentialStatus = 'active' | 'expiring_soon' | 'expired' | 'error';

export interface SessionSummary {
  session_id: string;
  workspace?: string;
  status: SessionStatus;
  profiles: string[];
  accounts: string[];
  start_time?: string;
  end_time?: string;
  has_pending_permissions: boolean;
}

export interface PermissionStatement {
  Sid?: string;
  Effect: 'Allow' | 'Deny';
  Action: string | string[];
  Resource: string | string[];
  Condition?: Record<string, unknown>;
}

export interface PermissionRequestInfo {
  id: string;
  profile: string;
  reason: string;
  statements: PermissionStatement[];
  expected_calls: string[];
  warnings: string[];
  received_at: string;
}

export interface SessionDetail {
  session_id: string;
  workspace?: string;
  status: SessionStatus;
  profiles: Array<{ name: string; account_id?: string }>;
  credentials: Record<string, { status: CredentialStatus; expires_in_seconds?: number }>;
  start_time?: string;
  end_time?: string;
  pending_permissions: PermissionRequestInfo[];
  git_findings: string[];
}

export interface ReportSummary {
  session_id: string;
  workspace?: string;
  start_time?: string;
  end_time?: string;
  profiles: string[];
  has_report: boolean;
  report_generated_at?: string;
}

export interface WSEvent {
  type: string;
  session_id: string;
  data: Record<string, unknown>;
  timestamp: string;
}
