/**
 * TypeScript types matching the API models (api/models.py).
 */

/** How the editor attaches to the container (launcher.py). */
export type AttachWay = 'ssh' | 'dev-container';

export type SessionStatus = 'starting' | 'running' | 'stopping' | 'stopped' | 'error';
export type CredentialStatus = 'active' | 'expiring_soon' | 'expired' | 'error';

export interface ProfileInfo {
  name: string;
  account_id?: string | null;
  region?: string | null;
  /** Your own session in that account, which the credentials are scoped down from. */
  caller_arn?: string | null;
  /** On a cactus role: the role assumed. */
  role_arn?: string | null;
}

export interface CredentialInfo {
  status: CredentialStatus;
  expires_at?: string | null;
  expires_in_seconds?: number | null;
  error?: string | null;
}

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
  attach?: AttachWay | null;
  /** Started with its editor (not --ide none): Reopen editor can open it again. */
  launch_ide?: boolean;
  error?: string | null;
  /** profile -> IAM escalation actions it could use: the escalation guard was raised to medium at start. */
  guard_raised?: Record<string, string[]>;
  /** A live session's resume: after its usage limit, or an instruction the user scheduled. */
  resume?: ResumeState | null;
  /** In Recent: the runs of its workspace + permissions it stands for (itself and the earlier ones). */
  runs?: number;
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
  remove: { id: string; scope: 'session' | 'workspace'; statements: PermissionStatement[] }[];
  /** AI review + IAM Access Analyzer, when the analysis is enabled: the request is shown at once, the findings follow. */
  analysis: { status: 'off' | 'running' | 'done'; lines?: string[]; fixed_statements?: PermissionStatement[] | null; clean?: boolean };
  received_at: string;
}

/** A permission granted on top of the session's policies; the user can take it back. */
export interface GrantInfo {
  id: string;
  profile: string;
  statements: PermissionStatement[];
  /** "workspace" when it is also saved for later sessions on this workspace. */
  scope: 'session' | 'workspace';
  reason: string;
  granted_at?: string | null;
}

/** A grant the agent gave back on its own (a request with only `remove`), applied at once. */
export interface GivenBackInfo {
  id: string;
  profile: string;
  statements: PermissionStatement[];
  /** "workspace": it left this session only, and stays saved for later sessions. */
  scope: 'session' | 'workspace';
  request_id: string;
  reason: string;
  at?: string | null;
}

/** One workspace's permissions saved with "Always", for one profile (api/routes/permissions.py). */
export interface SavedGrants {
  workspace_hash: string;
  /** Its path, from the sessions' records; null when no record is left. */
  workspace?: string | null;
  profile: string;
  statements: PermissionStatement[];
  error?: string | null;
}

export interface RevocationResult {
  warnings: string[];
}

/** What changing a running session's AWS access did. */
export interface ReconfigureResult extends RevocationResult {
  /** False when every profile kept the credentials it had (the warnings say nothing changes). */
  changed: boolean;
  /** Pending requests of the profiles removed, answered as denied. */
  denied: string[];
}

export interface SessionDetail {
  session_id: string;
  workspace?: string | null;
  status: SessionStatus;
  profiles: ProfileInfo[];
  permissions: string[];
  credentials: Record<string, CredentialInfo>;
  start_time?: string | null;
  end_time?: string | null;
  pending_permissions: PermissionRequestInfo[];
  granted_permissions: GrantInfo[];
  /** What the agent gave back on its own during the session (running sessions only). */
  given_back: GivenBackInfo[];
  /** The user revoked the session's AWS credentials; the container keeps running. */
  credentials_revoked: boolean;
  git_findings: string[];
  /** As in SessionSummary. */
  agents?: string[];
  ide?: string | null;
  attach?: AttachWay | null;
  error?: string | null;
  /** As in SessionSummary: profiles whose escalation guard was raised to medium at start. */
  guard_raised?: Record<string, string[]>;
  /** The `cactus start` options recorded at start (absent for sessions older than the record). */
  start_options?: Partial<StartSessionOptions> | null;
  /** The session's budget and what it used so far (null without a budget). */
  budget?: BudgetUsage | null;
  /** Live monitoring while it runs (null when off or stopped). */
  monitor?: MonitorStatus | null;
  /** The agent's usage limit and its resume (null until one was reached). */
  resume?: ResumeState | null;
}

/** A request waiting in a running remote session: answered on the version shown (its digest). */
export interface RemoteRequestInfo extends PermissionRequestInfo {
  digest: string;
  /** What its chat calls it (r1, r2...). */
  alias: string;
  tier: 'low' | 'high';
}

/** A tool call waiting in a running remote session (remote.agent_permissions: ask). */
export interface RemoteToolCall {
  number: number;
  tool: string;
  shown: string;
  clipped: boolean;
}

/** A running remote session as its instance shows it (api/routes/remote.py, GET /remote/{id}/live). */
export interface RemoteLive {
  status: string;
  busy: boolean;
  turns: number;
  ends_by?: string | null;
  session_id?: string | null;
  /** When the instance wrote it, and when this computer read it. */
  time?: string | null;
  looked_at: string;
  pending: RemoteRequestInfo[];
  asks: RemoteToolCall[];
  granted_permissions: GrantInfo[];
  given_back: GivenBackInfo[];
  credentials_revoked: boolean;
  profiles: string[];
  monitor?: MonitorStatus | null;
  budget?: BudgetUsage | null;
  start_options?: Partial<StartSessionOptions> | null;
}

/** A running session's live monitor (src/monitor.py, Monitor.status). */
export interface MonitorStatus {
  every_minutes: number;
  /** Wake-ups so far; a window with no activity is looked at but not sent to a model. */
  checks: number;
  last_check: string | null;
  /** Windows with activity the model reviewed. */
  reviewed: number;
  alerts: number;
  /** The last thing that went wrong (a CloudTrail lookup, the model), null when the last check went well. */
  last_error: string | null;
}

/** budget.json of a session (src/budget.py). */
export interface BudgetUsage {
  updated: string;
  enforce: boolean;
  agent_tokens: { budget: number | null; used: number; cache_read: number; by_agent: Record<string, number> };
  /** checked: the live monitor estimates the AWS spend in this session. */
  aws_usd: {
    budget: number | null; checked: boolean; estimate: number; hourly: number; windows: number; basis: string[];
    /** The part the host priced from the AWS Price List, by resource (src/pricing.py). */
    priced_by_host?: { usd: number; hourly: number; resources: { resource: string; what: string; usd_per_hour: number; source: string; since: string; until: string | null }[]; notes: string[] };
  };
  exceeded: { agent_tokens: string | null; aws_usd: string | null };
  actions: string[];
}

/** remote: sessions on an EC2 instance of an account of their own (src/remote.py); off until `profile` is set. */
export interface RemoteConfig {
  profile: string | null;
  region: string | null;
  subnet: string | null;
  security_group: string | null;
  /** A subnet whose way out is an internet gateway: the instance gets a public address (closed to the internet). */
  public_subnet: boolean;
  instance_type: string;
  spot: boolean;
  volume_gb: number;
  max_hours: number;
  idle_minutes: number;
  /** After the agent said the task is done: how long the session waits for a reply. */
  done_minutes: number;
  /** edits, ask (on the mobile device) or all; null: ask with a channel, edits without. */
  agent_permissions: 'edits' | 'ask' | 'all' | null;
  end_with_credentials: boolean;
  /** The folder's branch goes with its history, and the agent's commits come back onto it. */
  git_history: boolean;
  /** Renewed by a sign-in on the mobile device (null: when the companion is set up). */
  mobile_signin: boolean;
  /** cactus (the user's own KMS key), account (the account's EBS key), or a key's ARN or alias. */
  disk_key: string;
  /** remote.templates, by name; `template` names the one a start uses when it names none. */
  templates?: Record<string, RemoteTemplate>;
  template?: string | null;
  /** Where a session on a new folder comes back (default ~/cactus-remote). */
  folders?: string;
}

/** A repository a template clones into a new folder, on the instance. */
export interface RepoSpec {
  url: string;
  branch?: string | null;
  /** Its folder in the session's folder; "." for the folder itself. */
  path?: string;
}

/** remote.templates.<name>: what a remote session on a new folder starts with (src/config.py RemoteTemplate). */
export interface RemoteTemplate {
  name?: string;
  description?: string | null;
  /** debian-13 (default), debian-12, or an image of the instances' account's own (ami-...). */
  base?: string;
  repos?: (RepoSpec | string)[];
  tools?: string[];
  instance_type?: string | null;
  volume_gb?: number | null;
  spot?: boolean | null;
  setup?: string | null;
  task?: string | null;
  instructions?: string | null;
}

/** resume: an agent stopped at its plan's usage limit (src/limits.py). */
export interface ResumeConfig {
  /** Local sessions resume by themselves when the limit resets (else they ask). */
  local: boolean;
  /** Remote sessions resume by themselves (default on). */
  remote: boolean;
  message: string;
  /** What a local session's agent may do when it resumes with nobody at the editor. */
  permissions: 'edits' | 'all';
}

/** The agent's usage limit and its resume, in a session's details (resume.json). */
export interface ResumeState {
  limit?: { agent: string; resets_at: string | null; kind: string; text: string; thread_id?: string | null } | null;
  at?: string | null;
  by?: string;
  auto?: boolean;
  status: 'idle' | 'waiting' | 'scheduled' | 'resuming' | 'resumed' | 'failed' | 'cancelled';
  detail?: string;
  updated?: string;
  /** The instruction the user scheduled (empty: resume.message). */
  message?: string;
}

/** What runs at a time (src/schedule.py): a remote session continued, or a new session started. */
export interface ScheduleJob {
  id: string;
  kind: 'continue' | 'start';
  /** continue: the remote session's id; start: the workspace, or the new folder's name. */
  target: string;
  at: string;
  task: string;
  by: string;
  status: 'scheduled' | 'running' | 'done' | 'failed' | 'missed' | 'cancelled';
  created: string;
  finished: string;
  detail: string;
  /** start: local or remote, and the session it started. */
  where?: 'local' | 'remote' | '';
  started?: string;
}

/** channel: Telegram on the mobile device (src/channel.py); off until `type` is set. */
export interface ChannelConfig {
  /** `telegram` (`channel_types` in the defaults), or null for none. */
  type: string | null;
  notify: boolean;
  agent_replies: boolean;
  /** null: on when an authenticator app is set up. */
  totp: boolean | null;
  voice: boolean;
  /** The languages voice messages are in (it, en): the transcription chooses among these. Empty: any. */
  voice_languages?: string[];
  /** The cactus chat takes commands (src/phone.py), read while the Web UI's server (cactus-ui) runs. */
  commands?: boolean;
  /** `cactus setup channel` was run here (never the token itself). */
  paired?: boolean;
  /** An authenticator app was set up (`cactus setup channel --totp`). */
  authenticator?: boolean;
  /** Its entry for starting instances from the chat (`--totp-starts`), kept on this computer alone. */
  authenticator_starts?: boolean;
  /** The companion was paired with this computer (`cactus setup channel companion`). */
  companion_paired?: boolean;
  /** The session bots the cactus bot made (src/sessionbots.py), by username. */
  session_bots?: string[];
  /** qrencode is installed on this computer: the companion's pairing (a QR code) needs it. */
  qrencode?: boolean;
}

/** canaries: in the config file (src/canaries.py). */
export interface CanariesConfig {
  container: { aws: boolean; network: boolean };
  host: { cactus_files: boolean; user_files: string[] };
}

/** One host canary line: written (planted) or waiting for the user's confirmation (pending). */
export interface HostCanaryChange {
  path: string;
  label: string;
  action: 'add' | 'remove';
  line: string;
  /** The file is there (a line cannot go into a missing file). */
  exists: boolean;
}

/** GET /api/canaries/host. */
export interface HostCanaryStatus {
  planted: HostCanaryChange[];
  pending: HostCanaryChange[];
  /** A new token waits for its lines to be confirmed. */
  rotating: boolean;
  user_files: Record<string, string>;
}

/** budget: in the config file (null: no limit). */
export interface BudgetConfig {
  agent_tokens: number | null;
  aws_usd: number | null;
  enforce: boolean;
  /** A host profile that may call pricing:GetProducts (null: the session's own profiles). */
  pricing_profile?: string | null;
}

/** The deny set a session policy carries; each level is a compact set with a fixed character budget. */
export type SessionEscalationLevel = 'off' | 'low' | 'medium' | 'high';
export type EscalationLevel = SessionEscalationLevel;

/** The options of `cactus start`, spelled as on the command line. */
export interface StartSessionOptions {
  workspace: string;
  /** --remote: on an EC2 instance (remote:), no editor; the agent works on `task`. */
  remote?: boolean | null;
  task?: string | null;
  /** A local session carried on remotely (its conversation resumed). */
  continue_session?: string | null;
  /** --template: a template of remote.templates. */
  template?: string | null;
  /** --new-folder: a new folder under remote.folders, made here only when the work comes back. */
  new_folder?: string | null;
  permissions?: string[];   // PROFILE[=POLICY]
  no_aws?: boolean | null;  // -p none: no AWS credentials at all
  policy_files?: string[];  // [PROFILE=]PATH
  roles?: string[];         // -r ROLE: a cactus role for every profile (recorded by earlier starts too)
  no_role?: boolean | null; // -n (discouraged): every profile's own role_arn
  region?: string | null;
  ask_access?: boolean | null;
  escalation_guard?: SessionEscalationLevel | null;
  exfiltration_guard?: ExfiltrationGuard | null; // null: the config's (egress.exfiltration_guard)
  egress?: EgressMode | null; // --egress open|allowlist
  agent?: string | string[] | null; // --agent claude-code|codex, or both (a list)
  ide?: string | null;      // --ide vscode|cursor|kiro
  attach?: AttachWay | null; // --ide NAME,attach=ssh|dev-container
  extensions?: string[];    // -w ext=ID
  tools?: string[];         // -w tool=PACKAGE
  report_after?: number | null;  // --scan after=MINUTES (0: off)
  monitor_every?: number | null; // --scan every=MINUTES (0: off)
  token_budget?: number | null;  // -b tokens=N (0: none)
  aws_budget?: number | null;    // -b aws=USD (0: none)
  launch_ide?: boolean;     // --ide none when false
  create_workspace?: boolean;
  config_path?: string | null;
  /** --org: the organization's settings laid over the config (default: the one selected in Settings). */
  org?: string | null;
  /** --set KEY=VALUE (or KEY+=VALUE): keys of the config file for this session. */
  settings?: string[];
  // The settings the form edits, each sent as the --set it stands for (cli.ts shows them as --egress and --git items).
  /** egress.allow / egress.deny / egress.undeny: entries added to the config's. */
  egress_allow?: string[];
  egress_deny?: string[];
  egress_undeny?: string[];
  egress_packages?: boolean | null;
  /** git.identity: host, none, or a name and email (null: the config's). */
  git_identity?: 'host' | 'none' | { name: string; email: string } | null;
  /** git.host_config: keys added to the config's. */
  git_host_config?: string[];
  /** git.credentials: tokens for this session, added to the config's. */
  git_tokens?: GitCredential[];
  /** --git token=HOST: hosts of the config's git.credentials this session gets a token for (null: all, []: none). */
  git_credentials?: string[] | null;
  /** false: the configured git.ssh_key is not copied into this session. */
  git_ssh_key?: boolean | null;
  /** --git ssh_key=PATH: a private key file on this computer for this session, in place of the config's. */
  git_ssh_key_file?: string | null;
  /** git.clone: the container works on a copy of the repository (null: the config's). */
  git_clone?: boolean | null;
  /** git.push_branches: in clone mode, the branches the agent may have pushed back, instead of the config's. */
  git_push_branches?: string[];
}

export interface SessionStarted {
  session_id: string;
  /** Set for a remote start: the remote session's id (src/remote.py), and no local session. */
  remote_id?: string;
  status: string;
  options?: Partial<StartSessionOptions>;
  /** Set by /sessions/{id}/restart */
  restarted_from?: string;
}

export interface PathStat {
  path: string;
  exists: boolean;
  is_dir: boolean;
}

export interface PolicyFileSaved {
  path: string;
  statements: number;
}

/** A policy saved under ~/.cactus/policies, offered as a custom session policy. */
export interface SavedPolicy {
  name: string;
  path: string;
  statements: number;
  chars: number;
}

export interface PolicyOption {
  value: string;
  label: string;
  group: string;
  /** This policy lets a session rewrite IAM, so the escalation guard is raised to medium at start. */
  escalates?: boolean;
  /** Cactus's own: what it is on a cactus role (the AWS policy itself, by ARN); `label` is the scoped one. */
  role_label?: string;
}

/** The label of a policy for a profile on a role or on scoped credentials: the value is the same for both. */
export function policyLabel(p: PolicyOption, role: boolean): string {
  return role && p.role_label ? p.role_label : p.label;
}

/** How much of the session layer a profile would use at a start (POST /api/sessions/measure). */
export interface PolicyMeasure {
  profile: string;
  /** On a role the named policies go by ARN: nothing of theirs is measured. */
  role: boolean;
  used: number | null;
  /** What is left for the requests approved in the session. */
  room: number | null;
  /** Statements saved for the workspace with "always", counted in `used`. */
  grants: number;
  /** The IAM escalation actions its policies allow, read from their statements (custom ones too). */
  escalates: string[];
  /**
   * Scoped credentials: the guards' own layers before the session layer (at most 2). On a role: the scoped
   * layers its guards' denies moved to, not fitting its inline policy (services that refuse scoped credentials).
   */
  guard_layers: number;
  /** Their characters: a guard's level changes them, the session layer only once they are full. */
  guard_used: number;
  /**
   * How many layers the guards may take: on scoped credentials their own (2, or 1 when AWS Credential Daemon's
   * boundary takes one); on a role, the scoped layers its session may carry.
   */
  guard_room: number;
  /** The named policies; on a role passed by ARN, at most `max_named`. */
  named: number;
  max_named: number;
  /** Why it would not start as chosen, or could not be read. */
  error: string | null;
}

export interface DocSummary {
  name: string;
  /** The index groups pages by section: Overview, Get started, the three pillars (Permissions and oversight, Governance, Sessions), Reference, Architecture and design, Contribute. */
  section: string;
  title: string;
  available: boolean;
}

/** A section of the documentation that holds every word searched for. */
export interface DocHit {
  page: string;
  title: string; // the page's
  heading: string;
  anchor: string; // "" for the text above the page's first heading
  snippet: string;
}

export interface DocPage {
  name: string;
  title: string;
  path: string;
  base: string; // directory of the page relative to the repository ("" or "docs")
  markdown: string;
  section: string;
  /** The pages before and after this one in reading order. */
  previous: string | null;
  next: string | null;
}

export type PermissionAction = 'approve' | 'deny' | 'always';

export interface ReportSummary {
  session_id: string;
  workspace?: string | null;
  start_time?: string | null;
  end_time?: string | null;
  profiles: string[];
  agents?: string[];
  ide?: string | null;
  has_report: boolean;
  report_generated_at?: string | null;
  /**
   * The report's verdict: consistent, partially consistent, inconsistent, no aws activity (each may end in
   * "(partial review)"), analysis failed, analysis refused, not analysed.
   */
  verdict?: string | null;
  scan?: ScanStatus | null;
}

/** The last scan of a session: a failure (an expired AWS sign-in, most often) is shown, never silent. */
export interface ScanStatus {
  status: 'queued' | 'running' | 'done' | 'failed' | 'stale' | string;
  stage?: string | null;
  error?: string | null;
  analysis_error?: string | null;
  finished_at?: string | null;
}

export interface ReportContent {
  session_id: string;
  markdown: string;
  evidence?: Record<string, unknown> | null;
  generated_at?: string | null;
}

export type ReportLevel = 'critical' | 'medium' | 'low';

export interface PolicySpec {
  managed: string[];
  inline: string | null;
}

export interface PolicyRule extends PolicySpec {
  match: string[];
}

export interface PolicyValidationConfig {
  /** Run ValidatePolicy on a permission request before it is shown (free, on by default). */
  validate: boolean;
  /** Offer Access Analyzer's correction before asking for the decision. */
  auto_fix: boolean;
  /** CheckAccessNotGranted is billed per call, so it is off unless asked for. */
  check_access_not_granted: boolean;
  critical_actions: string[];
}

export interface LoggingAccountConfig {
  profile: string | null;
  region: string | null;
  athena: {
    enabled: boolean;
    database: string;
    table: string;
    workgroup: string;
    output_location?: string | null;
    organization_id?: string | null;
    cloudtrail_bucket?: string | null;
    cloudtrail_prefix?: string;
    timeout_seconds?: number;
  };
}

/** One organization settings file, as the settings window's switcher shows it. */
export interface OrgSummary {
  name: string;
  path: string;
  active: boolean;
  valid: boolean;
  error: string | null;
  profiles: string[];
  analysis_auto: boolean | null;
  /** "athena" when the report queries the logging account, else "cloudtrail". */
  events_backend: string | null;
  logging_profile: string | null;
}

export interface OrgList {
  orgs_dir: string;
  active: string | null;
  orgs: OrgSummary[];
}

/** Raised by a finished analysis, only when it found something worth interrupting for. */
export interface NotificationRecord {
  id: string;
  session_id: string;
  severity: 'info' | 'low' | 'medium' | 'high' | 'critical';
  title: string;
  reasons: string[];
  report_path: string | null;
  workspace: string | null;
  time: string;
  /** report: a finished analysis; monitor: an anomaly in a running session (with a Revoke button); budget: a running session over its budget; remote: a remote session's work to bring back. */
  kind?: 'report' | 'monitor' | 'login' | 'budget' | 'session' | 'remote' | 'limit' | 'resume' | 'schedule';
  /** budget: what may be done about it (stop the session, revoke its AWS credentials); limit: resume it. */
  actions?: ('stop' | 'revoke' | 'resume' | 'resume-at' | 'resume-cancel' | 'signin')[];
  /** limit: when it would resume, when the limit resets, and the agent (UTC ISO). */
  details?: { resume_at?: string | null; resets_at?: string | null; agent?: string; profile?: string };
  read: boolean;
}

export interface NotificationList {
  path: string;
  unread: number;
  notifications: NotificationRecord[];
}

export type AuthMode = 'login' | 'bedrock';
export type AnalysisEngine = 'claude' | 'codex' | 'bedrock';

export interface AuthConfig {
  mode: AuthMode;
  /** bedrock: host profile prepared for the agent, copied into the container's AWS config. */
  agent_profile: string | null;
  region: string | null;
  model: string | null;
  /** login: the host's sign-in shared with the containers (and Claude Code's kept alive there), or not. */
  host_login?: 'share' | 'separate';
}

export type EgressMode = 'open' | 'allowlist';
/** egress.exfiltration_guard: no denies, data kept in the organization, or in the account. */
export type ExfiltrationGuard = 'off' | 'org' | 'account';
/** The guards `profile_guards` sets for some profiles; a level left out is the session's. */
export interface ProfileGuards {
  escalation_guard?: EscalationLevel;
  destructive_guard?: 'off' | 'on' | 'own';
  exfiltration_guard?: ExfiltrationGuard;
}

export interface EgressConfig {
  /** open: anything is reachable; allowlist: only through the session's proxy, to the built-in groups and `allow`. */
  mode: EgressMode;
  allow: string[];
  /** allowlist: also PyPI, npm and the Terraform registry. */
  packages: boolean;
  /** Never reachable, built-in entries included. */
  deny?: string[];
  /** Entries of the built-in deny list lifted (egress_builtin.denied). */
  undeny?: string[];
  /** Also confine the analysis sandbox to the model's API. */
  analysis: boolean;
  /** The network's own proxy, http://HOST:PORT, that the session's proxy goes through. */
  upstream?: string | null;
  /** A file on the host with USER:PASSWORD for the upstream proxy's Basic sign-in. */
  upstream_credentials?: string | null;
  /** The file's exfiltration guard (null: account with the allowlist, else off). */
  exfiltration_guard?: ExfiltrationGuard | null;
}

export interface GitCredential {
  host: string;
  /** The file holding the token; absent with from_host. */
  token_file?: string | null;
  username?: string;
  remotes?: string[];
  /** The credential this computer's git has for the host, instead of a token file. */
  from_host?: boolean;
}

export interface GitConfig {
  /** host: user.name/user.email from the host's git config; none; set: the name and email given. */
  identity: 'host' | 'none' | 'set';
  name?: string | null;
  email?: string | null;
  credentials: GitCredential[];
  /** A private key copied into the session for SSH remotes; null (the default) is none. */
  ssh_key?: string | null;
  /** Keys of the host's git config carried into the session. */
  host_config?: string[];
  /** Clone mode: the container gets a copy of the repository; branches come back on approval. */
  clone?: boolean;
  /** The branches (globs) the agent may have pushed back in clone mode. */
  push_branches?: string[];
}

export interface ConfigResponse {
  profiles: string[];
  region: string | null;
  ask_access: boolean;
  /** The tools the agent may call (names or globs); null or absent: every tool. */
  allowed_tools?: string[] | null;
  /** The coding agents in the container (`agent` is the first), and the editor that opens on it. */
  agent: string;
  agents?: string[];
  /** Whether the file names the agents; if not, they follow the editor (none with Cursor and Kiro). */
  agents_set?: boolean;
  /** The agents the file names (Claude Code when none): a session with no agent analyses on their CLI. */
  config_agents?: string[];
  ide: string;
  /** How the editor attaches (attach:); Kiro attaches over SSH whatever it says. */
  attach?: AttachWay;
  /** The agent's CLI baked into the image. */
  agent_cli: boolean;
  /** No MCP server, hook, plugin or extension added inside the session. */
  lock_installs?: boolean;
  /** AWS only through the AWS MCP Server: a deny in every session policy. */
  mcp_only?: boolean;
  /** The optional cactus role, for every profile (null: scoped credentials) and per profile glob. */
  role_name?: string | null;
  roles?: Record<string, unknown>;
  /** A ceiling of Cactus's own under the user's permissions (a named policy or a JSON file), or one per profile glob. */
  ceiling?: string | Record<string, string | null> | null;
  /** Deny deleting: off, on, or own (all but what the agent creates). */
  destructive_guard?: 'off' | 'on' | 'own';
  /** With own: the tag (key=value) the agent's EC2, ELB, EFS and VPC Lattice resources get at creation; null: workspace=<marker>. */
  destructive_tag?: string | null;
  /** Guard levels of some profiles only: profile glob -> the levels it sets, first match wins. */
  profile_guards?: Record<string, ProfileGuards>;
  editor: string | null;
  extensions: string[];
  tools: string[];
  /** Your own layer on the tools image: the name of ~/.cactus/dockerfiles/<name>.Dockerfile. */
  dockerfile?: string | null;
  /** What cactus removes from Docker by itself: work images unused for images_days (0: only unusable ones), at each stop with auto. */
  cleanup?: { auto: boolean; images_days: number };
  /** Experimental tripwires, all off by default: decoys in each container, a token line in host files. */
  canaries?: CanariesConfig;
  default_profile: string | null;
  debug_renewal_seconds: number | null;
  policies: { default: PolicySpec | null; rules: PolicyRule[] };
  analysis: {
    /** A report N minutes after a session ends; 0 is off, the default (it sends session data to a model). */
    auto_minutes: number;
    level: ReportLevel;
    /** Raise a notification when the finished analysis found something dangerous. */
    notify: boolean;
    /** Live monitoring: review the new activity every N minutes while a session runs; 0 is off. */
    monitor_minutes: number;
    /** Where the analyses run: Claude or Codex in the sandbox, or Amazon Nova on Bedrock (no Claude or OpenAI tokens). */
    engine: AnalysisEngine;
    /** The engine the file names, if any: claude or codex is a preference among a session's agents, bedrock is kept. */
    engine_preference?: AnalysisEngine | null;
    /** Whether the file names the engine; if not, a session with other agents gets their default (Codex alone: codex). */
    engine_set: boolean;
    /** bedrock: host profile Nova runs on; never copied into the container. */
    profile: string | null;
    region: string | null;
  };
  /** The deny set in every session's guard layer. */
  escalation_guard: { level: SessionEscalationLevel };
  /** The exfiltration guard's level as it applies (egress.exfiltration_guard, or the egress mode's default). */
  exfiltration_guard: ExfiltrationGuard;
  /** IAM Access Analyzer checks run (with the AI review) before a permission request is approved. */
  policy_validation: PolicyValidationConfig;
  /** The organization's log archive account; empty unless configured. */
  logging_account: LoggingAccountConfig;
  /** How the agent signs in: its own login (default) or Amazon Bedrock through a host profile. */
  auth: AuthConfig;
  /** Git in the container: the identity and the HTTPS tokens (token file paths only, never the tokens). */
  git: GitConfig;
  /** Outbound network access of the work container. */
  egress: EgressConfig;
  /** A session's token and AWS budgets (none by default). */
  budget: BudgetConfig;
  /** Remote sessions (none until remote.profile is set). */
  remote: RemoteConfig;
  /** What happens at an agent's usage limit. */
  resume: ResumeConfig;
  /** The model and effort each agent starts with (models:). */
  models: Record<string, { model: string | null; effort: string | null }>;
  /** Telegram on the mobile device (none until channel.type is set). */
  channel: ChannelConfig;
  /** Folders besides the workspace the agent may read, mounted read-only (a remote session gets copies). */
  read_only_folders?: string[];
  /** The Web UI's help assistant. */
  assistant: boolean;
  /** The Claude model it asks in the analysis sandbox. */
  assistant_model?: string;
  /** It reads the excerpts of Cactus's own source that match the question, too. */
  assistant_code?: boolean;
  /** Ask GitHub once a day for the latest release (src/updates.py). */
  update_check: boolean;
  /** The organization whose file this is (null: the main config). */
  org: string | null;
  /** The organization sessions use when none is named (null: the main config alone). */
  active_org: string | null;
  orgs_dir: string | null;
  config_path: string;
  config_exists: boolean;
  file_data: Record<string, unknown>;
  defaults: {
    profiles: string[];
    region: string | null;
    ask_access: boolean;
    agent: string;
    ide: string;
    attach?: AttachWay;
    agent_cli: boolean;
    lock_installs?: boolean;
    mcp_only?: boolean;
    editor: string | null;
    extensions: string[];
    tools: string[];
    builtin_extensions: string[];
    builtin_extensions_by_agent: Record<string, string[]>;
    /** What each editor adds to the agents' extensions (Live Preview in VS Code; nothing in Cursor and Kiro). */
    editor_extensions?: Record<string, string[]>;
    agents: { value: string; label: string; extension: string; experimental?: boolean }[];
    /** own_ai: the editor brings its own AI, so a session gets no agent unless one is chosen. */
    /** attach: its default way; attaches: every way it can attach, with the extension it needs and what it forwards from this computer. */
    ides: { value: string; label: string; attach: AttachWay; extension: string; command?: string; experimental?: boolean; own_ai?: boolean;
      attaches?: { value: AttachWay; extension: string; forwards: string[] }[] }[];
    builtin_tools: string[];
    removable_extensions?: string[];
    removable_tools?: string[];
    policies: { default: PolicySpec; rules: PolicyRule[] };
    analysis: { auto_minutes: number; level: ReportLevel; notify: boolean };
    escalation_guard: { level: SessionEscalationLevel };
    analysis_levels: ReportLevel[];
    analysis_engines: AnalysisEngine[];
    escalation_levels: SessionEscalationLevel[];
    escalation_costs: Record<SessionEscalationLevel, number>;
    /** The exfiltration guard's levels, and what each one's statements take of the guard layer (as the escalation guard's do). */
    exfiltration_levels: ExfiltrationGuard[];
    exfiltration_costs: Record<ExfiltrationGuard, number>;
    inline_policy_max_chars: number;
    auth: AuthConfig;
    auth_modes: AuthMode[];
    egress_modes: EgressMode[];
    egress_builtin: {
      aws: string[]; claude: string[]; editor: string[]; packages: string[]; denied: string[];
      agent_hosts: Record<string, string[]>; editor_hosts: Record<string, string[]>;
    };
    common_policies: PolicyOption[];
    remote: RemoteConfig;
    remote_agent_permissions: string[];
    model_agents: string[];
    effort_levels: string[];
    /** Models the forms suggest, by agent (any other name is accepted too). */
    model_suggestions?: Record<string, string[]>;
    /** The effort levels each agent takes (none: it takes no effort of its own, Cursor's comes with the model). */
    agent_efforts?: Record<string, string[]>;
    /** Where each agent lists the models of the user's account. */
    model_lists?: Record<string, string>;
    channel: ChannelConfig;
    resume: ResumeConfig;
    /** The messaging services, by `channel.type`, with their names. */
    channel_types: { value: string; label: string }[];
    known_keys: string[];
    orgs_dir: string;
  };
}

export interface ConfigFile {
  path: string;
  exists: boolean;
  content: string;
}

export interface DirEntry {
  name: string;
  path: string;
  type: 'dir' | 'file';
}

export interface DirListing {
  path: string;
  parent: string | null;
  entries: DirEntry[];
}

export interface AwsProfile {
  name: string;
  region?: string | null;
}

export interface WSEvent {
  type: string;
  session_id: string;
  data: Record<string, unknown>;
  timestamp: string;
}

/** The help assistant (api/routes/assistant.py). */
export interface AssistantStatus {
  enabled: boolean;
  model: string;
  error: string;
}

export interface AssistantTurn {
  role: 'user' | 'assistant';
  text: string;
}

export interface AssistantSource {
  page: string;
  anchor: string;
  title: string;
  heading: string;
}

export interface AssistantAnswer {
  answer: string;
  on_topic: boolean;
  sources: AssistantSource[];
  model: string;
}

/** One point of a session's timeline (GET /sessions/{id}/timeline); every text came from the agent's side. */
export interface TimelineItem {
  time: string;
  lane: 'chat' | 'aws' | 'requests' | 'refused';
  kind: string;
  status: 'ok' | 'error' | 'denied' | 'approved' | 'rejected' | 'revoked' | 'pending' | string;
  title: string;
  detail: string;
  /** The tool of a tool call (run or refused); empty for every other point. */
  tool: string;
}

export interface SessionTimeline {
  session_id: string;
  start: string;
  end: string;
  running: boolean;
  aws: boolean;
  cloudtrail_scanned_at: string | null;
  scanning: boolean;
  scan_error?: string | null;
  items: TimelineItem[];
  notes: string[];
}

/** What a remote start would do and send (POST /api/remote/plan). */
export interface RemotePlan {
  lines: string[];
  folder: string[];
  git: boolean;
  profiles: string[];
}

/** A long action on a remote session, and what it said so far. */
export interface RemoteJob {
  action: 'start' | 'fetch' | 'destroy';
  lines: string[];
  running: boolean;
  error: string | null;
  result: Record<string, unknown> | null;
  /** A start's options, as the form sent them. */
  options?: Partial<StartSessionOptions> | null;
}

/** A remote session of this computer (~/.cactus/remote/<id>/state.json), with its job if any. */
export interface RemoteRow {
  id: string;
  status: string;
  workspace: string;
  instance_id?: string | null;
  launched_at?: string;
  ends_by?: string;
  task?: string;
  error?: string | null;
  session_id?: string | null;
  job: RemoteJob | null;
  /** The instance's EC2 state (running, stopped...), looked up at most once a minute; null when unknown. */
  instance_state?: string | null;
  /** Its continuation scheduled on this computer, if any. */
  scheduled?: ScheduleJob | null;
  template?: string | null;
  /** A session on a new folder: its folder exists here only once the work is back. */
  new_folder?: boolean;
  /** How many runs it had on its instance (Continue adds one). */
  runs?: number;
  continued_at?: string | null;
  /** The options it started with (its whole task included); none for a session started before they were kept. */
  start_options?: Partial<StartSessionOptions> | null;
}

/** A release newer than the one running (api/routes/updates.py). */
export interface Release {
  version: string;
  tag: string;
  name: string;
  date: string;
  /** The first bullets of its notes, as plain text. */
  highlights: string[];
  /** Its notes have a Security section: it fixes a vulnerability. */
  security: boolean;
  /** Its page on GitHub, built by the server from the repository and the tag. */
  url: string;
}

/** What the last check for a new release found (no network call to read it). */
export interface UpdateStatus {
  /** update_check in Settings. */
  enabled: boolean;
  /** owner/name on GitHub; empty: no release channel. */
  repository: string;
  current: string;
  latest: string;
  newer: Release[];
  security: boolean;
  checked: string | null;
  error: string | null;
  /** The banner was closed for the newest release. */
  dismissed: boolean;
  /** Installed from a git checkout, which `./install.sh --update` updates. */
  checkout: boolean;
}
