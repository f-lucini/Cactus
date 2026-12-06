/**
 * API client for the cactus backend.
 */

import type {
  AnalysisEngine,
  AssistantAnswer,
  AssistantStatus,
  AssistantTurn,
  AwsProfile,
  ConfigFile,
  ConfigResponse,
  HostCanaryChange,
  HostCanaryStatus,
  DirListing,
  DocHit,
  DocPage,
  DocSummary,
  NotificationList,
  ScheduleJob,
  OrgList,
  PathStat,
  PermissionAction,
  PermissionRequestInfo,
  PermissionStatement,
  PolicyFileSaved,
  PolicyMeasure,
  SavedPolicy,
  RemoteLive,
  RemotePlan,
  RemoteRow,
  ReportContent,
  ReportLevel,
  ReportSummary,
  RevocationResult,
  ReconfigureResult,
  SavedGrants,
  SessionDetail,
  SessionStarted,
  SessionSummary,
  SessionTimeline,
  StartSessionOptions,
  UpdateStatus,
} from './types';
import { authHeaders } from './auth';
import type { ThemeMode } from './ui';

const BASE_URL = '';

async function apiFetch<T>(path: string, options: RequestInit = {}): Promise<T> {
  const url = `${BASE_URL}/api${path}`;
  const response = await fetch(url, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...authHeaders(),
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
// Fields a server started before an upgrade does not send yet get their empty
// value, so an older API degrades the page instead of breaking it.
function normalizeRequest(r: PermissionRequestInfo): PermissionRequestInfo {
  return { ...r, warnings: r.warnings ?? [], expected_calls: r.expected_calls ?? [], remove: r.remove ?? [], analysis: r.analysis ?? { status: 'off' } };
}

export async function getSessions(): Promise<SessionSummary[]> {
  const sessions = await apiFetch<SessionSummary[]>('/sessions');
  return sessions.map((s) => ({ ...s, permissions: s.permissions ?? [], profiles: s.profiles ?? [] }));
}

/** The chat, the AWS calls (once scanned), the requests and the refusals on one time axis. */
export async function getSessionTimeline(sessionId: string): Promise<SessionTimeline> {
  const t = await apiFetch<SessionTimeline>(`/sessions/${sessionId}/timeline`);
  return { ...t, aws: t.aws ?? false, scanning: t.scanning ?? false, items: t.items ?? [], notes: t.notes ?? [] };
}

export async function getSession(sessionId: string): Promise<SessionDetail> {
  const d = await apiFetch<SessionDetail>(`/sessions/${sessionId}`);
  return {
    ...d,
    permissions: d.permissions ?? [],
    profiles: d.profiles ?? [],
    credentials: d.credentials ?? {},
    pending_permissions: (d.pending_permissions ?? []).map(normalizeRequest),
    granted_permissions: d.granted_permissions ?? [],
    given_back: d.given_back ?? [],
    credentials_revoked: d.credentials_revoked ?? false,
    git_findings: d.git_findings ?? [],
  };
}

export async function startSession(options: StartSessionOptions): Promise<SessionStarted> {
  return apiFetch('/sessions', { method: 'POST', body: JSON.stringify(options) });
}

/** How much of the session layer each profile of these start options would use (no credential issued). */
export async function measureStart(options: StartSessionOptions): Promise<PolicyMeasure[]> {
  return apiFetch('/sessions/measure', { method: 'POST', body: JSON.stringify(options) });
}

/** Start a finished session again with the options it was started with (its `start_options`). */
export async function restartSession(sessionId: string, createWorkspace = false): Promise<SessionStarted> {
  return apiFetch(`/sessions/${sessionId}/restart`, { method: 'POST', body: JSON.stringify({ create_workspace: createWorkspace }) });
}

export async function stopSession(sessionId: string): Promise<void> {
  return apiFetch(`/sessions/${sessionId}`, { method: 'DELETE' });
}

/** Opens the editor again on a running session whose window was closed (the session's own process does it). */
export async function reopenEditor(sessionId: string): Promise<void> {
  return apiFetch(`/sessions/${sessionId}/editor`, { method: 'POST' });
}

/** Removes a finished session from the Recent list (its records stay, in Analysis). */
/** What a removal from a list takes with it: Analysis too (`analysis`), and the records on disk (`delete`). */
export interface Removal {
  analysis: boolean;
  delete: boolean;
}

export interface Removed {
  sessions: string[];
  deleted: string[];
}

/** A finished session's workspace + permissions out of Recent, with the runs it stands for; Analysis and the disk optionally. */
export async function hideSession(sessionId: string, removal: Removal = { analysis: false, delete: false }): Promise<Removed> {
  return apiFetch(`/sessions/${sessionId}/hide`, { method: 'POST', body: JSON.stringify(removal) });
}

/** A finished session out of Analysis (and Recent); its records deleted from disk with `remove`. */
export async function removeReport(sessionId: string, remove: boolean): Promise<Removed> {
  return apiFetch(`/reports/${sessionId}${remove ? '?delete=true' : ''}`, { method: 'DELETE' });
}

/** A terminated remote session off the list; Analysis and the disk optionally. */
export async function removeRemote(remoteId: string, removal: Removal): Promise<Removed> {
  return apiFetch(`/remote/${remoteId}/remove`, { method: 'POST', body: JSON.stringify(removal) });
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

// Granted permissions: taking them back scopes the credentials down again without
// them; copies issued before stay valid until they expire. The container keeps running.
export async function removeGrant(sessionId: string, grantId: string): Promise<RevocationResult> {
  return apiFetch(`/sessions/${sessionId}/grants/${encodeURIComponent(grantId)}`, { method: 'DELETE' });
}

export async function removeAllGrants(sessionId: string): Promise<RevocationResult> {
  return apiFetch(`/sessions/${sessionId}/grants`, { method: 'DELETE' });
}

export async function revokeCredentials(sessionId: string): Promise<RevocationResult> {
  return apiFetch(`/sessions/${sessionId}/revoke-credentials`, { method: 'POST' });
}

/**
 * A running session's AWS access changed with the start form's options (profiles, credentials, policies,
 * ceiling, region, guards); any other option must stay as it started. The container keeps running.
 */
export async function reconfigureSession(sessionId: string, options: StartSessionOptions): Promise<ReconfigureResult> {
  return apiFetch(`/sessions/${sessionId}/reconfigure`, { method: 'POST', body: JSON.stringify(options) });
}

/** The permissions saved with "Always", by workspace and profile; one workspace's with `workspace`. */
export async function getSavedGrants(workspace?: string): Promise<SavedGrants[]> {
  return apiFetch(`/permissions/saved${query({ workspace: workspace || undefined })}`);
}

/** One saved statement (or, without `statement`, all of the profile's) out of a workspace. */
export async function removeSavedGrant(workspaceHash: string, profile: string, statement?: PermissionStatement): Promise<void> {
  return apiFetch('/permissions/saved/remove', {
    method: 'POST', body: JSON.stringify({ workspace_hash: workspaceHash, profile, statement: statement ?? null }),
  });
}

// Reports
export async function getReports(): Promise<ReportSummary[]> {
  return apiFetch('/reports');
}

export async function getReportContent(sessionId: string): Promise<ReportContent> {
  return apiFetch(`/reports/${sessionId}`);
}

/** `cactus scan`'s options; an absent one keeps the configuration's. */
export interface ScanOptions {
  /** 'agent': the session's own agents choose, whatever the file's engine. */
  level?: ReportLevel; noAnalysis?: boolean; engine?: AnalysisEngine | 'agent'; athena?: boolean; notify?: boolean;
}

export async function generateReport(
  sessionId: string,
  options: ScanOptions = {}
): Promise<{ status: string; session_id: string }> {
  const { level, noAnalysis, engine, athena, notify } = options;
  return apiFetch(`/reports/${sessionId}${query({ level, no_analysis: noAnalysis, engine, athena, notify })}`, {
    method: 'POST',
  });
}

// Config: the main file, or with `org` an organization's file laid over it.
// The same routes read and write both, as a mapping (the form) or as text.
export async function getConfig(org?: string | null): Promise<ConfigResponse> {
  return apiFetch(`/config${query({ org: org || undefined })}`);
}

/** Fired on `window` after the config was saved: what shows a setting outside its page reads it again. */
export const CONFIG_SAVED = 'cactus:config-saved';

function configSaved<T>(result: T): T {
  window.dispatchEvent(new Event(CONFIG_SAVED));
  return result;
}

export async function saveConfig(data: Record<string, unknown>, org?: string | null): Promise<ConfigResponse> {
  return configSaved(await apiFetch(`/config${query({ org: org || undefined })}`, { method: 'PUT', body: JSON.stringify({ data }) }));
}

export async function getConfigFile(org?: string | null): Promise<ConfigFile> {
  return apiFetch(`/config/file${query({ org: org || undefined })}`);
}

/** Writes (or, for a new organization, creates) the file. */
export async function saveConfigFile(content: string, org?: string | null): Promise<ConfigFile> {
  return configSaved(await apiFetch(`/config/file${query({ org: org || undefined })}`, { method: 'PUT', body: JSON.stringify({ content }) }));
}

export async function getAwsProfiles(): Promise<AwsProfile[]> {
  return apiFetch('/config/profiles');
}

// Organization settings files: listed, deleted and selected here (their content
// goes through the config routes above). The selection is shared with the CLI
// through ~/.cactus/active-org.
export async function getOrgs(): Promise<OrgList> {
  return apiFetch('/config/orgs');
}

/** `name: null` goes back to the base config alone. */
export async function selectOrg(name: string | null): Promise<OrgList> {
  return apiFetch('/config/orgs/active', { method: 'PUT', body: JSON.stringify({ name }) });
}

export async function deleteOrg(name: string): Promise<OrgList> {
  return apiFetch(`/config/orgs/${encodeURIComponent(name)}`, { method: 'DELETE' });
}

// Notifications: raised by a finished analysis, and only when it found
// dangerous actions or a security problem. An empty list is the normal state.
// The Web UI's preferences, kept on the host: this page's origin (and its
// localStorage) is new at every server start.
export async function getPreferences(): Promise<{ theme: ThemeMode }> {
  return apiFetch('/preferences');
}

export async function savePreferences(preferences: { theme: ThemeMode }): Promise<{ theme: ThemeMode }> {
  return apiFetch('/preferences', { method: 'PUT', body: JSON.stringify(preferences) });
}

/** The last check for a new release; the server checks again in the background once a day. */
/** The host canary lines written, and those the configuration asks for that wait for the user's confirmation. */
export async function getHostCanaries(): Promise<HostCanaryStatus> {
  return apiFetch('/canaries/host');
}

/** Write exactly the pending changes shown (the server refuses them if they are no longer the pending ones). */
export async function applyHostCanaries(changes: HostCanaryChange[]): Promise<{ problems: string[]; status: HostCanaryStatus }> {
  return apiFetch('/canaries/host', { method: 'POST', body: JSON.stringify({ changes, confirm: true }) });
}

/** A new token: its lines replace the old ones once confirmed; `cancel` drops it. */
export async function rotateHostCanaries(cancel = false): Promise<HostCanaryStatus> {
  return apiFetch('/canaries/host/rotate', { method: cancel ? 'DELETE' : 'POST' });
}

export async function getUpdates(): Promise<UpdateStatus> {
  return apiFetch('/updates');
}

/** Ask GitHub now, even with update_check off. */
export async function checkUpdates(): Promise<UpdateStatus> {
  return apiFetch('/updates/check', { method: 'POST' });
}

/** No banner for this release; a newer one brings it back. */
export async function dismissUpdate(version: string): Promise<UpdateStatus> {
  return apiFetch('/updates/dismiss', { method: 'POST', body: JSON.stringify({ version }) });
}

export async function getNotifications(unreadOnly = false): Promise<NotificationList> {
  return apiFetch(`/notifications${query({ unread_only: unreadOnly || undefined })}`);
}

/** `ids` omitted marks every notification read. */
export async function markNotificationsRead(ids?: string[]): Promise<NotificationList> {
  return apiFetch('/notifications/read', { method: 'POST', body: JSON.stringify({ ids: ids ?? null }) });
}

/** `aws sso login --no-browser` on the host for a profile's SSO login: where to approve it. */
export async function startSignin(profile: string): Promise<{ profile: string; url: string; code: string }> {
  return apiFetch('/aws/signin', { method: 'POST', body: JSON.stringify({ profile }) });
}

/** Save a policy typed in the UI under ~/.cactus/policies; the path goes into --policy-file. */
export async function savePolicyFile(content: string, name?: string): Promise<PolicyFileSaved> {
  return apiFetch('/config/policy-files', { method: 'POST', body: JSON.stringify({ content, name: name || null }) });
}

export async function listPolicyFiles(): Promise<SavedPolicy[]> {
  return apiFetch('/config/policy-files');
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

export async function searchDocs(query: string): Promise<DocHit[]> {
  return apiFetch(`/documentation/search?q=${encodeURIComponent(query)}`);
}

// --- help assistant ---------------------------------------------------------

export async function getAssistant(): Promise<AssistantStatus> {
  return apiFetch<AssistantStatus>('/assistant');
}

export async function askAssistant(question: string, history: AssistantTurn[]): Promise<AssistantAnswer> {
  return apiFetch<AssistantAnswer>('/assistant/ask', { method: 'POST', body: JSON.stringify({ question, history }) });
}

// The mobile channel (api/routes/channel.py): pairing Telegram, the authenticator app, the companion, session bots.

export interface PairingStarted { type: string; title: string; bot: string; link: string; code: string; instructions: string }
export interface AuthenticatorStarted { key: string; uri: string; qr_svg: string | null }

export async function startPairing(secret?: string, type?: string | null): Promise<PairingStarted> {
  return apiFetch('/channel/pairing', { method: 'POST', body: JSON.stringify({ secret: secret || null, type: type || null }) });
}

export async function waitForPairing(type?: string | null): Promise<{ type: string; title: string; username: string }> {
  return apiFetch('/channel/pairing/wait', { method: 'POST', body: JSON.stringify({ type: type || null }) });
}

export async function sendTestMessage(type?: string | null): Promise<{ sent: string }> {
  return apiFetch('/channel/test', { method: 'POST', body: JSON.stringify({ type: type || null }) });
}

/** `starts`: the entry for starting instances from the chat, kept on this computer alone; else the sessions'. */
export async function startAuthenticator(starts = false): Promise<AuthenticatorStarted> {
  return apiFetch(`/channel/authenticator${starts ? '?starts=true' : ''}`, { method: 'POST' });
}

export async function verifyAuthenticator(code: string, starts = false): Promise<{ saved: boolean }> {
  return apiFetch('/channel/authenticator/verify', { method: 'POST', body: JSON.stringify({ code, starts }) });
}

export interface CompanionPairing { qr_svg: string; fingerprint: string; portals: string[]; bot: string; created: boolean }

export async function pairCompanion(newKey: boolean): Promise<CompanionPairing> {
  return apiFetch('/channel/companion', { method: 'POST', body: JSON.stringify({ new_key: newKey }) });
}

/** The session bots no remote session uses, given up (token replaced, cactus's name off); the user deletes them. */
export async function removeSessionBots(): Promise<{ retired: string[]; kept: string[]; help: string }> {
  return apiFetch('/channel/bots/remove', { method: 'POST' });
}

// Remote sessions (api/routes/remote.py).

export async function planRemote(options: StartSessionOptions): Promise<RemotePlan> {
  return apiFetch('/remote/plan', { method: 'POST', body: JSON.stringify(options) });
}

export async function getRemoteSessions(): Promise<RemoteRow[]> {
  return apiFetch('/remote');
}

/** A running remote session as its instance shows it (one SSH exchange; kept a few seconds unless `fresh`). */
export async function getRemoteLive(remoteId: string, fresh = false): Promise<RemoteLive> {
  return apiFetch(`/remote/${encodeURIComponent(remoteId)}/live${fresh ? '?fresh=true' : ''}`);
}

/** A remote session's request answered on the version shown (its digest), edited or not. */
export async function answerRemoteRequest(remoteId: string, requestId: string, action: 'approve' | 'deny', digest: string,
  editedStatements?: PermissionStatement[]): Promise<void> {
  return apiFetch(`/remote/${encodeURIComponent(remoteId)}/permissions/${encodeURIComponent(requestId)}`, {
    method: 'POST', body: JSON.stringify({ action, digest, edited_statements: editedStatements }),
  });
}

export async function answerRemoteTool(remoteId: string, num: number, verdict: 'allow' | 'always' | 'deny'): Promise<void> {
  return apiFetch(`/remote/${encodeURIComponent(remoteId)}/tool-calls/${num}`, { method: 'POST', body: JSON.stringify({ verdict }) });
}

export async function removeRemoteGrant(remoteId: string, grantId: string): Promise<RevocationResult> {
  return apiFetch(`/remote/${encodeURIComponent(remoteId)}/grants/${encodeURIComponent(grantId)}`, { method: 'DELETE' });
}

export async function removeRemoteGrants(remoteId: string): Promise<RevocationResult> {
  return apiFetch(`/remote/${encodeURIComponent(remoteId)}/grants`, { method: 'DELETE' });
}

export async function revokeRemote(remoteId: string): Promise<RevocationResult> {
  return apiFetch(`/remote/${encodeURIComponent(remoteId)}/revoke-credentials`, { method: 'POST' });
}

/** A running remote session's AWS access and allowlist changed, as reconfigureSession does for a local one. */
export async function reconfigureRemote(remoteId: string, options: StartSessionOptions): Promise<ReconfigureResult> {
  return apiFetch(`/remote/${encodeURIComponent(remoteId)}/reconfigure`, { method: 'POST', body: JSON.stringify(options) });
}

export async function fetchRemote(remoteId: string, stopRunning = false): Promise<{ status: string }> {
  return apiFetch(`/remote/${encodeURIComponent(remoteId)}/fetch`, { method: 'POST', body: JSON.stringify({ stop_running: stopRunning }) });
}

export async function applyRemote(remoteId: string): Promise<{ written: string[]; deleted: string[]; conflicts: string[]; elsewhere: string | null; folder?: string | null; notes?: string[] }> {
  return apiFetch(`/remote/${encodeURIComponent(remoteId)}/apply`, { method: 'POST' });
}

export async function destroyRemote(remoteId: string): Promise<{ status: string }> {
  return apiFetch(`/remote/${encodeURIComponent(remoteId)}/destroy`, { method: 'POST' });
}

/** Something cactus keeps for remote sessions in the remote account (src/remote.py, Leftover). */
export interface RemoteLeftover { kind: string; id: string; detail: string; cost: string; removable: boolean; why_kept: string; vpc: string }

export async function getRemoteLeftovers(): Promise<{ profile: string; region: string; items: RemoteLeftover[] }> {
  return apiFetch('/remote/leftovers');
}

export async function cleanUpRemote(): Promise<{ done: string[]; kept: RemoteLeftover[] }> {
  return apiFetch('/remote/cleanup', { method: 'POST' });
}

/** What Set up made in the remote account and what the settings preselect (api/routes/remote.py, remotesetup.py). */
export interface RemoteSetupState {
  profile: string;
  region: string;
  subnet: string | null;
  network: { kind: string; vpc: string; subnet: string; nat_kept?: boolean } | null;
  image: { id: string; built_at: string; sets: string[][]; tools: string[] } | null;
  /** The images built for templates of remote.templates, by template. */
  images?: Record<string, { id: string; built_at: string }>;
  /** The templates of the settings, for an image of their own. */
  templates?: string[];
  disk_key: string | null;
  defaults: { network: string; agents: string[]; tools: string[]; companion: boolean };
  /** The companion's page Set up hosted (its address), or null. */
  companion: string | null;
  /** The kind a network of cactus's would be, from remote.public_subnet (the advanced part's preselection). */
  suggested_network: string;
  job: { action: string; lines: string[]; running: boolean; error: string | null } | null;
}

export interface RemoteSetupChoice {
  network: string;
  keep_nat: boolean;
  keep_disk_key: boolean;
  image: boolean;
  companion: boolean;
  agents: string[];
  tools: string[];
  /** The image for this template (its base and tools), kept apart from the general one. */
  template?: string | null;
}

export async function getRemoteSetup(): Promise<RemoteSetupState> {
  return apiFetch('/remote/setup');
}

export async function runRemoteSetup(choice: RemoteSetupChoice): Promise<{ status: string }> {
  return apiFetch('/remote/setup', { method: 'POST', body: JSON.stringify(choice) });
}

/**
 * A local session's agent resumed (when its limit resets, at `at`, or now), or the resume cancelled; with
 * `message`, the instruction it gets instead of resume.message.
 */
export async function resumeSession(sessionId: string, action: 'schedule' | 'now' | 'cancel', at?: string | null, message = ''): Promise<{ status: string; local?: string }> {
  return apiFetch(`/sessions/${encodeURIComponent(sessionId)}/resume`, { method: 'POST', body: JSON.stringify({ action, at: at ?? null, message }) });
}

/** A new session, local or remote, started at `at` (HH:MM, +2h, ISO) with the start form's options. */
export async function scheduleStart(at: string, start: StartSessionOptions): Promise<{ status: string; local?: string; job: ScheduleJob }> {
  return apiFetch('/remote/schedule', { method: 'POST', body: JSON.stringify({ at, start }) });
}

/** A remote session carried on, on its stopped instance: now, or scheduled at `at` (HH:MM, +2h, ISO). */
export async function continueRemoteSession(remoteId: string, task: string, at?: string | null): Promise<{ status: string; local?: string; job?: ScheduleJob }> {
  return apiFetch(`/remote/${encodeURIComponent(remoteId)}/continue`, { method: 'POST', body: JSON.stringify({ task, at: at ?? null }) });
}

export async function getSchedule(): Promise<{ jobs: ScheduleJob[]; runner: { running: boolean; here: boolean } }> {
  return apiFetch('/remote/schedule');
}

export async function cancelScheduled(jobId: string): Promise<ScheduleJob> {
  return apiFetch(`/remote/schedule/${encodeURIComponent(jobId)}`, { method: 'DELETE' });
}

export async function continueRemote(sessionId: string, task: string): Promise<SessionStarted> {
  return apiFetch(`/sessions/${encodeURIComponent(sessionId)}/continue-remote`, { method: 'POST', body: JSON.stringify({ task }) });
}
