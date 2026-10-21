/**
 * TypeScript types matching the API models (simplified for extension use).
 */

export type SessionStatus = 'starting' | 'running' | 'stopping' | 'stopped' | 'error';
export type CredentialStatus = 'active' | 'expiring_soon' | 'expired' | 'error';

export interface SessionSummary {
  session_id: string;
  workspace?: string | null;
  status: SessionStatus;
  profiles: string[];
  accounts: string[];
  /** One `profile=Policy[+Policy][+inline]` per profile, as started; [] = no AWS access. */
  permissions: string[];
  start_time?: string | null;
  end_time?: string | null;
  has_pending_permissions: boolean;
  /** The coding agents it ran (the first is the primary one) and the editor; absent from older servers. */
  agents?: string[];
  ide?: string | null;
  /** How the editor attached: ssh, or dev-container (its bridges to this computer). */
  attach?: string | null;
  error?: string | null;
  /** profile -> IAM escalation actions: the escalation guard was raised to medium at start. */
  guard_raised?: Record<string, string[]>;
}

export interface PermissionStatement {
  Sid?: string;
  Effect: 'Allow' | 'Deny';
  Action?: string | string[];
  NotAction?: string | string[];
  Resource?: string | string[];
  NotResource?: string | string[];
  Condition?: Record<string, unknown>;
}

export interface PermissionRequestInfo {
  id: string;
  /** 'network': hosts for the egress allowlist (`hosts`), no profile or statements. */
  type?: 'aws-policy' | 'network' | 'git-push';
  hosts?: string[];
  /** 'git-push' (git clone mode): the branch, its commits and its diff (stat first). */
  branch?: string;
  commits?: string[];
  diff?: string;
  profile: string;
  reason: string;
  statements: PermissionStatement[];
  expected_calls: string[];
  warnings: string[];
  /** Permissions granted earlier that the agent gives back with this request. */
  remove?: Array<{ id: string; scope: string; statements: PermissionStatement[] }>;
  /** IAM Access Analyzer (only with the analysis enabled): shown when ready. */
  analysis?: { status: 'off' | 'running' | 'done'; lines?: string[]; fixed_statements?: PermissionStatement[] | null };
  received_at: string;
}

export type PermissionAction = 'approve' | 'deny' | 'always';

/** A permission granted on top of the session's policies; it can be taken back. */
export interface GrantInfo {
  id: string;
  profile: string;
  statements: PermissionStatement[];
  scope: 'session' | 'workspace';
  reason: string;
  granted_at?: string | null;
}

export interface SessionDetail {
  session_id: string;
  workspace?: string | null;
  status: SessionStatus;
  profiles: Array<{ name: string; account_id?: string | null; region?: string | null; role_arn?: string | null }>;
  permissions: string[];
  credentials: Record<string, { status: CredentialStatus; expires_in_seconds?: number | null }>;
  start_time?: string | null;
  end_time?: string | null;
  pending_permissions: PermissionRequestInfo[];
  granted_permissions: GrantInfo[];
  credentials_revoked: boolean;
  git_findings: string[];
  agents?: string[];
  ide?: string | null;
  error?: string | null;
  start_options?: StartSessionOptions | null;
}

/** The options of `cactus start`, spelled as on the command line. */
export interface StartSessionOptions {
  workspace: string;
  permissions?: string[];   // PROFILE[:ROLE][=POLICY][/n[@SOURCE]]
  no_aws?: boolean | null;  // -p none: no AWS credentials at all
  policy_files?: string[];  // [PROFILE=]PATH
  roles?: string[];         // ROLE, every profile's
  no_role?: boolean | null; // -n: every profile assumes its own role
  direct?: boolean | null;  // --direct: every profile's own credentials, no session policy (discouraged)
  region?: string | null;
  ask_access?: boolean | null;
  agent?: string | string[] | null; // --agent claude-code|codex, or both (a list)
  ide?: string | null;      // --ide vscode|cursor|kiro
  attach?: string | null;   // --attach ssh|dev-container
  git_clone?: boolean | null; // --git clone=BOOL: work on a copy of the repository
  launch_ide?: boolean;
  create_workspace?: boolean;
  config_path?: string | null;
}

export interface ReportSummary {
  session_id: string;
  workspace?: string | null;
  start_time?: string | null;
  end_time?: string | null;
  profiles: string[];
  has_report: boolean;
  report_generated_at?: string | null;
  scan?: ScanStatus | null;
}

/** The last scan of a session (api/models.py ScanStatus): a failure is shown, never silent. */
export interface ScanStatus {
  status: string;  // queued, running, done, failed, stale
  stage?: string | null;
  error?: string | null;
  analysis_error?: string | null;
  finished_at?: string | null;
}

export type ReportLevel = 'critical' | 'medium' | 'low';

export interface ConfigInfo {
  profiles: string[];
  role_name: string;
  region: string | null;
  ask_access: boolean;
  /** The coding agents (`agent` the first) and the editor sessions get unless the start says otherwise. */
  agent?: string;
  agents?: string[];
  ide?: string;
  /** How the editor attaches unless the start says otherwise (ssh, dev-container). */
  attach?: string;
  /** The records the server knows (label, whether experimental); absent from older servers. */
  defaults?: {
    agents?: { value: string; label: string; experimental?: boolean }[];
    /** attaches: the ways it can attach, with the extension each needs and what it forwards from this computer. */
    ides?: { value: string; label: string; attach?: string; extension?: string; experimental?: boolean;
      attaches?: { value: string; extension?: string; forwards?: string[] }[] }[];
  };
  /** git.clone: whether sessions work on a copy of the repository (absent from older servers). */
  git?: { clone?: boolean };
  config_path: string;
  config_exists: boolean;
  /** The organization settings file in use, when one is selected. */
  org?: string | null;
}

/**
 * Raised by a finished activity analysis, and only when it found evidence of
 * dangerous actions or a security problem. A clean session produces none.
 */
export interface NotificationRecord {
  id: string;
  session_id: string;
  /** report: a finished analysis; monitor: an anomaly in a running session; budget: a running session over its budget. */
  kind?: 'report' | 'monitor' | 'login' | 'budget' | 'session' | 'remote' | 'limit' | 'resume' | 'schedule';
  /** budget: what may be done about it (stop the session, revoke its AWS credentials). */
  actions?: ('stop' | 'revoke' | 'resume' | 'resume-at' | 'resume-cancel')[];
  /** limit: when it would resume and when the limit resets (UTC ISO). */
  details?: { resume_at?: string | null; resets_at?: string | null; agent?: string };
  severity: 'info' | 'low' | 'medium' | 'high' | 'critical';
  title: string;
  reasons: string[];
  report_path: string | null;
  workspace: string | null;
  time: string;
  read: boolean;
}

export interface NotificationList {
  path: string;
  unread: number;
  notifications: NotificationRecord[];
}

export interface WSEvent {
  type: string;
  session_id: string;
  data: Record<string, unknown>;
  timestamp: string;
}
