/**
 * TypeScript types matching the API models.
 */

export type SessionStatus = 'starting' | 'running' | 'stopping' | 'stopped' | 'error';
export type CredentialStatus = 'active' | 'expiring_soon' | 'expired' | 'error';

export interface ProfileInfo {
  name: string;
  account_id?: string;
  region?: string;
  role_arn?: string;
}

export interface CredentialInfo {
  status: CredentialStatus;
  expires_at?: string;
  expires_in_seconds?: number;
  error?: string;
}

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
  profiles: ProfileInfo[];
  credentials: Record<string, CredentialInfo>;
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

export interface ReportContent {
  session_id: string;
  markdown: string;
  evidence?: Record<string, unknown>;
  generated_at?: string;
}

export interface ConfigResponse {
  profiles: string[];
  role_name: string;
  roles: Record<string, string>;
  region?: string;
  ask_access: boolean;
  policies: Record<string, unknown>;
  analysis: Record<string, unknown>;
  escalation_guard: Record<string, unknown>;
  config_path?: string;
}

// WebSocket event types
export type WSEventType =
  | 'session_started'
  | 'session_stopped'
  | 'session_error'
  | 'permission_request'
  | 'permission_responded'
  | 'credentials_renewed'
  | 'credentials_expiring';

export interface WSEvent {
  type: WSEventType;
  session_id: string;
  data: Record<string, unknown>;
  timestamp: string;
}

// API request types
export interface StartSessionRequest {
  workspace: string;
  profiles?: string[];
  policies?: Record<string, string[]>;
  ask_access?: boolean;
  launch_ide?: boolean;
}

export interface PermissionResponseRequest {
  action: 'approve' | 'deny' | 'always';
  edited_statements?: PermissionStatement[];
}
