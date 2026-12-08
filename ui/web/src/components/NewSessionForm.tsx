/**
 * Start a session with the options `cactus start` takes:
 *
 *   workspace, -p PROFILE[=POLICY] (repeatable, -p none), -a, -g,
 *   -b tokens=,aws=,enforce=, -w tool=,ext=, -s KEY=VALUE, -c, -y (create the directory), --agent, --ide (NAME,attach=WAY, none),
 *   --egress MODE,allow=,deny=,undeny=,packages=,analysis=,exfiltration=, --git token=,identity=,ssh_key=,host_config=,
 *   clone=,push_branches=, --scan after=,every=,level=,notify=, --policy-file [PROFILE=]PATH, --region.
 *
 * The form builds the same strings the CLI takes, so the backend applies the
 * CLI's own parsing and the equivalent command at the bottom is exact. A
 * workspace that does not exist is created only after a confirmation dialog.
 *
 * What most starts change comes first: the workspace, one line of chips for
 * what the page's bar holds (the agents, the editor, how it attaches, the
 * remote instance: ChipRow), a recap the panel opens with and can change for
 * this session, with the container's options folded next to it, and the AWS
 * profiles. Every other option is in a tab of "Options", each tab counting
 * what differs from the config; none repeats a chip. A policy that can
 * rewrite IAM raises the escalation guard and scrolls to it, so the user
 * sees it was raised.
 *
 * Under the workspace, on one line, what happens at the agent's usage limit
 * (resume.local or resume.remote, for a session started now or later) and
 * "Schedule": ticked, the session starts at a time instead, from this
 * computer's schedule (src/schedule.py), with a first instruction for a
 * local one too.
 *
 * The network and git settings are keys of the config file: they are sent
 * as fields, which the backend turns into the `--set KEY=VALUE` items they
 * stand for (so the file's own checks apply), and the command shows them as
 * the --egress and --git items that do the same. A few other keys a session
 * may change (SETTING_FIELDS: the budget, the scans' model, the agent's tools
 * and models...) have a field too and are sent as `-s` items; any other key goes
 * in the More tab's list.
 * A token is a file on this machine: the form sends its path, never the token.
 */

import { useEffect, useId, useMemo, useRef, useState, type CSSProperties, type FormEvent, type KeyboardEvent, type ReactNode } from 'react';
import * as api from '../api';
import { policyLabel, type AnalysisEngine, type AwsProfile, type ConfigResponse, type EgressMode, type EscalationLevel, type ExfiltrationGuard,
  type GitCredential, type OrgList, type PolicyMeasure, type ProfileGuards, type ReconfigureResult, type RemotePlan, type SavedGrants, type SavedPolicy,
  type ScheduleJob, type StartSessionOptions } from '../types';
import { Button, DefaultSelect, Field, Modal, colors, s } from '../ui';
import { ChipRow, type Chip } from './ChipRow';
import { WhenField } from './WhenPicker';
import { ATTACH_LABELS, CLOUDTRAIL_SOURCES, chipSettings, regionOptions, type StartChips } from '../bars';
import { PathInput } from './PathPicker';
import { CUSTOM, CeilingSelect, DEFAULT_ROLE_NAME, ProfilePicker, SizeMeter, UNRESTRICTED, configCeilingFor, configGuardsFor, configPolicyFor, entryProblem, onRole, parsePermission,
  permissionArg, type ProfileEntry, type RoleMode, type SharedChoices } from './ProfilePicker';
import { EscalationSlider, LEVEL_COLORS } from './EscalationSlider';
import { BuiltInList, ListEditor } from './ListEditor';
import { EMPTY_GIT_DRAFT, GitCredentialsEditor, gitDraftProblem, type GitCredentialDraft } from './GitCredentialsEditor';
import { InlinePolicyInput } from './PolicyJsonModal';
import { ENGINE_LABELS } from './ConfigSections';
import { agentList, cliCommand } from '../cli';
import { discardDraft, saveDraft, setPanelOpen, type DraftKind } from '../drafts';
import { AWS_MCP_TOOLS } from '../configData';
import { addedOnly, analysisEngineFor, AWS_ESTIMATE_WARNING, builtinEgressHosts, builtinExtensions, defaultAgents, deniedBy, EXFILTRATION_LABELS, exfiltrationHint, leftOut, LIFT_TITLE, LIFTED_TITLE } from '../defaults';

const EXTENSION_ID = /^[A-Za-z0-9][A-Za-z0-9-]{0,63}\.[A-Za-z0-9][A-Za-z0-9-]{0,63}$/;
const PACKAGE_NAME = /^[a-z0-9][a-z0-9+.-]{1,63}$/;
const SESSION_LEVELS: EscalationLevel[] = ['off', 'low', 'medium', 'high'];
// The shapes the config file takes (the backend checks them with its own parser).
const EGRESS_HOST = /^(\*\.)?[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)+$/i;
const GIT_CONFIG_KEY = /^[A-Za-z][A-Za-z0-9-]*(\.[^\s\\"[\]]{1,128})?\.[A-Za-z][A-Za-z0-9-]*$/;
// git.push_branches: a branch name or glob (config.py, PUSH_BRANCH_PATTERN).
const BRANCH_GLOB = /^[A-Za-z0-9._*?][A-Za-z0-9._/*?-]{0,199}$/;
// `-s KEY=VALUE` or `KEY+=VALUE` (config.py, SETTING_PATTERN).
const SETTING_ITEM = /^\s*[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)*\s*\+?=.*$/s;
// allowed_tools: a tool name as the agents' hooks give it, or a glob (config.py, AGENT_TOOL_PATTERN).
const TOOL_NAME = /^[A-Za-z0-9_.:*?[\]-]{1,128}$/;
// What limiting the tools starts from, when the config has no list: Claude Code's file and shell tools.
const STARTER_TOOLS = ['Read', 'Edit', 'Write', 'Glob', 'Grep', 'Bash', 'TodoWrite'];

// Keys of the config a session may change that have a field here, sent as `-s KEY=VALUE`.
// `models` is the whole mapping: an agent's name (claude-code) cannot be a step of a KEY.
const SETTING_FIELDS = ['budget.enforce', 'egress.analysis', 'analysis.level', 'analysis.notify', 'analysis.engine',
  'logging_account.athena.enabled', 'agent_cli',
  'lock_installs', 'mcp_only', 'allowed_tools', 'resume.local', 'resume.remote', 'models', 'remote.mobile_signin',
  'read_only_folders', 'role_name', 'destructive_guard', 'destructive_tag', 'ceiling', 'remote.region', 'profile_guards',
  'remote.git_history'];
// An AWS region name (config.py REGION_PATTERN).
const REGION = /^[a-z0-9-]{1,32}$/;
// An IAM role name (config.py, ROLE_NAME_PATTERN); `none` for scoped credentials.
const ROLE_NAME = /^[A-Za-z0-9][A-Za-z0-9+=,.@_-]{0,63}$/;
const DESTRUCTIVE_OPTIONS = [
  { value: 'off', label: 'Allowed' },
  { value: 'on', label: 'Denied' },
  { value: 'own', label: 'Only what the agent creates' },
];
// destructive.py TAG_PATTERN: key=value, a key not starting with aws: or cactus:.
const DESTRUCTIVE_TAG = /^(?!aws:)(?!cactus:)[\w.:/+\-@ ]{1,128}=[\w.:/=+\-@ ]{1,256}$/;
// A folder path a mount can carry (config.py parse_read_only_folders: no comma, no quote).
const FOLDER_PATH = /^[^,"\n\r]{1,1024}$/;

/**
 * Start errors a setting of this session fixes: the setting, and what the button says. The error comes
 * back from the check of a remote start, with the form still open, so the fix keeps everything else.
 */
const FIXES: { match: RegExp; key: string; value: string; label: string }[] = [
  { match: /remote\.mobile_signin needs the companion/, key: 'remote.mobile_signin', value: 'false',
    label: 'Start without the phone sign-in' },
];
const isFieldKey = (key: string) => SETTING_FIELDS.includes(key);
type ModelChoices = Record<string, { model?: string; effort?: string }>;

/** A `models=` value (JSON, which YAML reads): the choices it holds, agent by agent. */
function modelChoices(value: string | undefined): ModelChoices {
  try {
    const parsed: unknown = value ? JSON.parse(value) : {};
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed as ModelChoices : {};
  } catch {
    return {};
  }
}

/** The config's models with this session's choices laid over them: `-s models=` replaces the whole mapping. */
function mergedModels(config: ConfigResponse | null, choices: ModelChoices): ModelChoices {
  const merged: ModelChoices = {};
  for (const [agent, c] of Object.entries(config?.models ?? {})) {
    merged[agent] = { ...(c.model ? { model: c.model } : {}), ...(c.effort ? { effort: c.effort } : {}) };
  }
  for (const [agent, c] of Object.entries(choices)) merged[agent] = { ...merged[agent], ...c };
  return Object.fromEntries(Object.entries(merged).filter(([, c]) => c.model || c.effort));
}
type SettingValues = Record<string, string | undefined>;

/** A start's `-s` items: the values of the keys with a field here (the last one wins, as in the CLI), and the others. */
function splitSettings(items: string[]): { fields: SettingValues; other: string[] } {
  const fields: SettingValues = {};
  const other: string[] = [];
  for (const item of items) {
    const m = /^\s*([a-z_.-]+)\s*=(.*)$/s.exec(item);
    if (m && isFieldKey(m[1])) fields[m[1]] = m[2].trim();
    else other.push(item);
  }
  return { fields, other };
}

/** An `allowed_tools=` value: null (every tool), or the list it names (sent as JSON, which YAML reads). */
function toolList(value: string | undefined): string[] | null | undefined {
  if (value === undefined) return undefined;
  if (value === '' || value === 'null' || value === '~') return null;
  try {
    const parsed: unknown = JSON.parse(value);
    if (Array.isArray(parsed)) return parsed.map(String);
  } catch {
    // YAML's flow list, [Read, Bash]
  }
  return value.replace(/^\[|\]$/g, '').split(',').map((t) => t.trim().replace(/^["']|["']$/g, '')).filter(Boolean);
}

/** A minutes field: empty is "from config". */
const minutes = (v: string): number | null => (v.trim() === '' ? null : Number(v));

type Tab = 'aws' | 'network' | 'git' | 'scans' | 'more';
const TABS: { id: Tab; label: string }[] = [
  { id: 'aws', label: 'AWS' },
  { id: 'network', label: 'Network' },
  { id: 'git', label: 'Git' },
  { id: 'scans', label: 'Analysis and budget' },
  { id: 'more', label: 'More' },
];

const ON_OFF = [{ value: 'true', label: 'On' }, { value: 'false', label: 'Off' }];

// A profile name, not a glob: only those get guards of their own in the form (the config's globs stay the config's).
const isProfileName = (name: string) => !/[*?[\]]/.test(name);

/** The picked profiles' own guard levels, those set only: [name, levels]. */
function ownGuards(guards: Record<string, ProfileGuards>, entries: ProfileEntry[]): [string, ProfileGuards][] {
  return entries.filter((e) => isProfileName(e.name) && guards[e.name])
    .map((e): [string, ProfileGuards] => [e.name, Object.fromEntries(Object.entries(guards[e.name]).filter(([, v]) => v))])
    .filter(([, levels]) => Object.keys(levels).length > 0);
}

interface NewSessionFormProps {
  onStarted: (sessionId: string) => void;
  /** A remote start (src/remote.py): its id, and no local session to show. */
  onRemoteStarted?: (remoteId: string) => void;
  /** Pre-fill the form from previous session options. */
  initialOptions?: Partial<StartSessionOptions>;
  /** Show a cancel button. */
  onCancel?: () => void;
  /** Custom label for the submit button. */
  submitLabel?: string;
  /** In a page's panel: a local session only, or a remote one (on the workspace or a new folder). */
  where?: 'local' | 'remote';
  /** The page bar's items that have no field here (bars.ts startPanel), shown as chips. */
  chips?: StartChips;
  /** Offers "Schedule": the session starts at a time, and this gets the job once it is set. */
  onScheduled?: (job: ScheduleJob, local?: string) => void;
  /**
   * Keeps what the form holds as this kind's draft (drafts.ts) once it differs from how it opened, or at
   * once when it opened from the draft (`fromDraft`); a start or a schedule discards it.
   */
  draft?: { kind: DraftKind; fromDraft?: boolean };
  /**
   * A running session's options (initialOptions are its start options): its AWS access (profiles, credentials,
   * policies, ceiling, region, guards), the allowlist's lists and git's access can change, applied at once
   * (POST /sessions/{id}/reconfigure); the rest is hidden and sent as it started, since it changes only at a start.
   */
  live?: {
    sessionId: string; onApplied: (result: ReconfigureResult) => void;
    /** A running remote session (POST /remote/{id}/reconfigure): git keeps the start's files there, so no git tab. */
    remoteId?: string;
  };
}

// A running session's form shows only what it can change: its AWS access, the allowlist's lists and the
// exfiltration guard, and git's identity, tokens, key and settings (src/session.py, LIVE_*). Not the network
// mode, clone mode, agents, editor or analyses: the container is set up with them when it starts.
const LIVE_TABS: Tab[] = ['aws', 'network', 'git'];

export function NewSessionForm({ onStarted, onRemoteStarted, initialOptions, onCancel, submitLabel, where, chips, onScheduled, draft, live }: NewSessionFormProps) {
  const [config, setConfig] = useState<ConfigResponse | null>(null);
  const [orgs, setOrgs] = useState<OrgList | null>(null);
  // The organization whose settings apply ('' = the main config alone); starts
  // as the one in use (Settings › Configuration files), like `cactus start` without --org.
  const [org, setOrg] = useState<string | null>(initialOptions?.org ?? null);
  const [hostProfiles, setHostProfiles] = useState<AwsProfile[]>([]);
  const [recent, setRecent] = useState<string[]>([]);
  const initialSettings = useMemo(() => splitSettings(initialOptions?.settings || []), [initialOptions]);

  const [workspace, setWorkspace] = useState(initialOptions?.workspace || '');
  const [entries, setEntries] = useState<ProfileEntry[]>([]);
  const [noAws, setNoAws] = useState(initialOptions?.no_aws === true);
  const [region, setRegion] = useState(initialOptions?.region || '');
  // '': the config's (sent as null, so the command says nothing about it).
  const [askAccess, setAskAccess] = useState<'' | 'true' | 'false'>(initialOptions?.ask_access == null ? '' : initialOptions.ask_access ? 'true' : 'false');
  const [escalation, setEscalation] = useState<EscalationLevel | null>(initialOptions?.escalation_guard || null);
  const [exfiltration, setExfiltration] = useState<'' | ExfiltrationGuard>(initialOptions?.exfiltration_guard || '');
  const [egress, setEgress] = useState<EgressMode | ''>(initialOptions?.egress || '');
  // [] = the default agents (the config's, else those of the editor); ['none'] = none, the editor's
  // own AI only; otherwise the ones ticked, the first being the primary one.
  const [agents, setAgents] = useState<string[]>(agentList(initialOptions?.agent));
  const [ide, setIde] = useState(initialOptions?.ide || '');
  const [attach, setAttach] = useState<string>(initialOptions?.attach || '');
  const [extensions, setExtensions] = useState<string[]>(initialOptions?.extensions || []);
  const [tools, setTools] = useState<string[]>(initialOptions?.tools || []);
  const [reportAfter, setReportAfter] = useState(initialOptions?.report_after != null ? String(initialOptions.report_after) : '');
  const [monitorEvery, setMonitorEvery] = useState(initialOptions?.monitor_every != null ? String(initialOptions.monitor_every) : '');
  const [tokenBudget, setTokenBudget] = useState(initialOptions?.token_budget != null ? String(initialOptions.token_budget) : '');
  const [awsBudget, setAwsBudget] = useState(initialOptions?.aws_budget != null ? String(initialOptions.aws_budget) : '');
  const [launchIde, setLaunchIde] = useState(initialOptions?.launch_ide !== false);
  // Where it runs: here, with the editor, or on an EC2 instance (remote:) working on `task`.
  const [remote, setRemote] = useState(where === 'remote' || (where !== 'local' && initialOptions?.remote === true));
  const [task, setTask] = useState(initialOptions?.task || '');
  // A remote session on a new folder (its name: made under remote.folders when the work comes back), and its template.
  // A remote workspace that does not exist, confirmed as a new folder: nothing of this computer's is
  // sent, and the folder is made here when the work comes back. Another path asks again.
  const [onNewFolder, setOnNewFolder] = useState(false);
  useEffect(() => setOnNewFolder(false), [workspace, remote]);
  const [template, setTemplate] = useState(initialOptions?.template || '');
  const [plan, setPlan] = useState<RemotePlan | null>(null);
  const [planning, setPlanning] = useState(false);
  const [egressAllow, setEgressAllow] = useState<string[]>(initialOptions?.egress_allow || []);
  const [egressDeny, setEgressDeny] = useState<string[]>(initialOptions?.egress_deny || []);
  const [egressUndeny, setEgressUndeny] = useState<string[]>(initialOptions?.egress_undeny || []);
  const [egressPackages, setEgressPackages] = useState<'' | 'true' | 'false'>(
    initialOptions?.egress_packages == null ? '' : initialOptions.egress_packages ? 'true' : 'false'
  );
  const initialIdentity = initialOptions?.git_identity;
  const [gitIdentity, setGitIdentity] = useState<'' | 'host' | 'none' | 'set'>(
    initialIdentity == null ? '' : typeof initialIdentity === 'string' ? initialIdentity : 'set'
  );
  const [gitName, setGitName] = useState(typeof initialIdentity === 'object' && initialIdentity ? initialIdentity.name : '');
  const [gitEmail, setGitEmail] = useState(typeof initialIdentity === 'object' && initialIdentity ? initialIdentity.email : '');
  const [gitHostConfig, setGitHostConfig] = useState<string[]>(initialOptions?.git_host_config || []);
  // null: every token the config has; a list: only these hosts.
  const [gitCredentials, setGitCredentials] = useState<string[] | null>(initialOptions?.git_credentials ?? null);
  const [gitTokens, setGitTokens] = useState<GitCredential[]>(initialOptions?.git_tokens || []);
  // The new-token row of Tokens for this session, kept here so that it outlives a switch of tab: what is
  // typed there and not added holds the start back (gitDraftProblem) instead of being dropped.
  const [gitTokenDraft, setGitTokenDraft] = useState<GitCredentialDraft>(EMPTY_GIT_DRAFT);
  const [gitSshKey, setGitSshKey] = useState(initialOptions?.git_ssh_key !== false);
  // A key file of this session's own (its path only), in place of the config's git.ssh_key.
  const [gitSshKeyFile, setGitSshKeyFile] = useState(String(initialOptions?.git_ssh_key_file ?? ''));
  const [gitClone, setGitClone] = useState<'' | 'true' | 'false'>(initialOptions?.git_clone == null ? '' : initialOptions.git_clone ? 'true' : 'false');
  const [gitPushBranches, setGitPushBranches] = useState<string[]>(initialOptions?.git_push_branches || []);
  // A recorded -r ROLE comes back in the Cactus role field; a recorded -n is carried over as it was.
  // The page bar's instance region is the form's own chip (it is there for "Edit and start again" too).
  const [fieldSettings, setFieldSettings] = useState<SettingValues>(() => ({
    ...(typeof chips?.picked?.region === 'string' ? { 'remote.region': chips.picked.region } : {}),
    ...initialSettings.fields,
    ...(initialOptions?.roles?.[0] && !initialSettings.fields.role_name ? { role_name: initialOptions.roles[0] } : {}),
  }));
  const carriedNoRole = initialOptions?.no_role === true;
  // "For all profiles" › Credentials set to Role before a name is typed (with no role_name in the config to use).
  const [allRoleChosen, setAllRoleChosen] = useState(false);
  // "For all profiles" › Profile role (/n): every profile's own role_arn (-n), or with a profile after @ the
  // role named there assumed from it (each picked profile without a choice of its own: -p PROFILE:ROLE/n@SOURCE).
  const [allOwn, setAllOwn] = useState(carriedNoRole);
  const [allSource, setAllSource] = useState('');
  // "For all profiles" › Session policy: each picked profile with none of its own gets it ('' the config's).
  const [allPolicy, setAllPolicy] = useState('');
  // Guards of one picked profile (-s profile_guards=): its levels where they differ from all profiles'. The bar
  // above the guards picks whose are shown: '' all profiles (the session's levels), else a profile's own.
  const [profileGuards, setProfileGuards] = useState<Record<string, ProfileGuards>>({});
  const [guardScope, setGuardScope] = useState('');
  const [otherSettings, setOtherSettings] = useState<string[]>(initialSettings.other);
  const [globalPolicyFile, setGlobalPolicyFile] = useState('');
  const [configPath, setConfigPath] = useState(initialOptions?.config_path || '');
  const [profileDetails, setProfileDetails] = useState(false);
  const [tab, setTab] = useState<Tab>('aws');
  // The container's options, folded next to the chips.
  const [containerOpen, setContainerOpen] = useState(false);
  const containerId = useId();
  // The chips' choices (the page bar's, then this panel's): `-s` items.
  const [picked, setPicked] = useState<Record<string, string | string[]>>(() => {
    const { region: _region, ...rest } = chips?.picked ?? {};
    return rest;
  });
  // "Schedule" ticked: when it starts.
  const [later, setLater] = useState(false);
  const [when, setWhen] = useState('+1h');
  // A field the form points the user at (the escalation guard it raised): scrolled to and marked for a moment.
  const [attention, setAttention] = useState(false);
  const guardRef = useRef<HTMLDivElement>(null);

  // A missing workspace, confirmed before it is created: then the session starts, or the remote start is checked.
  const [confirmCreate, setConfirmCreate] = useState<{ path: string; then: 'start' | 'plan' } | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const setField = (key: string, value: string | undefined) => setFieldSettings((f) => ({ ...f, [key]: value || undefined }));
  const scheduled = later && Boolean(onScheduled);
  // The model and effort: a remote session always runs its agent's CLI; a local one is started in the editor,
  // where the user picks them, so only a scheduled one (its first instruction run unattended) takes them here.
  const modelsShown = remote || scheduled;

  useEffect(() => {
    api.getOrgs().then((list) => {
      setOrgs(list);
      setOrg((current) => current ?? list.active ?? '');
    }).catch(() => setOrg((current) => current ?? ''));
    api.getAwsProfiles().then(setHostProfiles).catch(() => setHostProfiles([]));
    api.getRecentWorkspaces().then(setRecent).catch(() => setRecent([]));
  }, []);

  // What applies with the chosen configuration: the placeholders and defaults below.
  useEffect(() => {
    if (org === null) return;
    api.getConfig(org || null).then(setConfig).catch(() => setConfig(null));
  }, [org]);

  // Initialize entries from initialOptions.permissions
  useEffect(() => {
    if (initialOptions?.permissions && initialOptions.permissions.length > 0) {
      const newEntries: ProfileEntry[] = [];
      const policyFiles = initialOptions.policy_files || [];

      for (const perm of initialOptions.permissions) {
        const { profile, policy, roleMode, roleName, source } = parsePermission(perm);
        // Check if this profile already exists
        const existing = newEntries.find((e) => e.name === profile);
        if (existing) {
          // A second policy: both go in the names-or-ARNs field.
          if (policy) {
            const before = existing.policy === CUSTOM ? existing.custom : existing.policy;
            existing.policy = CUSTOM;
            existing.custom = before ? `${before}, ${policy}` : policy;
          }
        } else {
          // The inline file for this profile
          const fileEntry = policyFiles.find((f) => f.startsWith(`${profile}=`));
          const inlineFile = fileEntry ? fileEntry.split('=', 2)[1] : '';
          // One of the listed policies, or a saved one (a .json), is chosen again as it was.
          const listed = policy && ((config?.defaults.common_policies || []).some((p) => p.value === policy)
            || policy.endsWith('.json') || policy === UNRESTRICTED);
          newEntries.push({
            name: profile,
            pattern: false,
            policy: !policy ? '' : listed ? policy : CUSTOM,
            custom: listed ? '' : policy || '',
            inlineFile,
            roleMode,
            roleName,
            source,
            ceiling: '',
          });
        }
      }

      // What a start gave every profile (--policy-file PATH, -s role_name=, -r, a plain -s ceiling=) comes
      // back in "For all profiles"; a ceiling mapping's own entries on their profiles, its "*" there.
      const globalFile = policyFiles.find((f) => !f.includes('='));
      if (globalFile) setGlobalPolicyFile(globalFile);
      const ceiling = initialSettings.fields.ceiling;
      let ceilings: Record<string, string | null> | null = null;
      try {
        const parsed: unknown = ceiling ? JSON.parse(ceiling) : null;
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) ceilings = parsed as Record<string, string | null>;
      } catch {
        // a policy name or a file: every profile's, as it was
      }
      if (ceilings) {
        const mapping = ceilings;
        for (const e of newEntries) {
          if (e.name in mapping) e.ceiling = mapping[e.name] ?? 'none';
        }
        const rest = mapping['*'];
        setFieldSettings((f) => ({ ...f, ceiling: rest === undefined ? undefined : rest ?? 'none' }));
      }
      // A profile's own guards come back on it (the config's globs among them stay the config's).
      try {
        const parsed: unknown = JSON.parse(initialSettings.fields.profile_guards || 'null');
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
          const mapping = parsed as Record<string, ProfileGuards>;
          setProfileGuards(Object.fromEntries(newEntries.filter((e) => e.name in mapping).map((e) => [e.name, mapping[e.name]])));
        }
      } catch {
        // not a mapping: nothing of a profile's own
      }

      setEntries(newEntries);
      // A profile started with an inline policy, a role or a ceiling of its own shows them.
      if (newEntries.some((e) => e.inlineFile || e.roleMode || e.ceiling)) setProfileDetails(true);
    } else if (initialOptions?.policy_files?.length) {
      // No profile picked: the config's, with the inline file every profile got.
      setGlobalPolicyFile(initialOptions.policy_files.find((f) => !f.includes('=')) || '');
    }
  }, [initialOptions, initialSettings]);

  const tokenHosts = useMemo(() => Array.from(new Set((config?.git?.credentials || []).map((c) => c.host))), [config]);

  // Rows opened from recorded options before the config arrived took a listed policy for a typed name:
  // once the list is known, a single listed name is chosen in it again, as it was.
  useEffect(() => {
    const listed = new Set((config?.defaults.common_policies || []).map((p) => p.value));
    if (listed.size === 0) return;
    setEntries((rows) => rows.some((e) => e.policy === CUSTOM && listed.has(e.custom.trim()))
      ? rows.map((e) => (e.policy === CUSTOM && listed.has(e.custom.trim()) ? { ...e, policy: e.custom.trim(), custom: '' } : e))
      : rows);
  }, [config]);

  // The workspace's permissions saved with "Always": a session there gets them on top of its policy, a
  // narrower one too, so the form says so (Permissions › Saved for workspaces removes them).
  const [savedHere, setSavedHere] = useState<SavedGrants[]>([]);
  useEffect(() => {
    const path = workspace.trim();
    if (!path || remote || noAws) {
      setSavedHere([]);
      return;
    }
    const timer = window.setTimeout(() => {
      api.getSavedGrants(path).then((list) => setSavedHere(list.filter((g) => g.statements.length > 0)))
        .catch(() => setSavedHere([]));
    }, 400);
    return () => window.clearTimeout(timer);
  }, [workspace, remote, noAws]);

  // mcp_only is a deny in the guard layer: none without AWS.
  const mcpOnlyAvailable = !noAws;
  const mcpOnlyOn = mcpOnlyAvailable && (fieldSettings.mcp_only ? fieldSettings.mcp_only === 'true' : Boolean(config?.mcp_only));
  // The organization trail through Athena needs the chosen configuration's log archive profile: another
  // configuration (organization) may have none, and its sessions then use LookupEvents.
  const logArchive = config?.logging_account?.profile || null;
  const allowlistOn = (egress || config?.egress?.mode) === 'allowlist';
  // The config's exfiltration guard: its file's level, else account with the allowlist (this session's), else off.
  const configExfiltration: ExfiltrationGuard = config?.egress?.exfiltration_guard ?? (allowlistOn ? 'account' : 'off');

  const options = useMemo<StartSessionOptions>(() => {
    const permissions: string[] = [];
    const policyFiles: string[] = [];
    // "For all profiles" goes on the command line as the CLI's own forms for every profile (-s role_name=,
    // --policy-file PATH, -s ceiling=): what a profile's row chooses takes precedence there, as it does here.
    const roleSetting = fieldSettings.role_name;
    const allKind = roleSetting === undefined ? (allRoleChosen ? 'role' : '') : roleSetting === 'none' ? 'none' : 'role';
    const allOnRoleNow = allKind === 'role' || (allKind === '' && Boolean(config?.role_name));
    const everyOwn = allOnRoleNow && allOwn;
    const source = everyOwn && entries.length ? allSource.trim() : '';
    // With /n the name for all profiles is not a cactus role: a row's plain "Role" keeps the config's.
    const defaultRole = !everyOwn && roleSetting && roleSetting !== 'none' ? roleSetting : config?.role_name;
    for (const row of entries) {
      // /n@SOURCE for all profiles has no CLI form of its own either: each picked profile without a choice gets it.
      const e = source && row.roleMode === '' ? { ...row, roleMode: 'source' as RoleMode, roleName: roleSetting || '', source } : row;
      // A session policy for all profiles has no CLI form of its own: each picked profile without one gets it.
      const chosen = e.policy || allPolicy;
      const policies = chosen === '' ? [] : chosen === CUSTOM ? e.custom.split(',').map((x) => x.trim()).filter(Boolean) : [chosen];
      if (policies.length === 0) permissions.push(permissionArg(e, '', defaultRole));
      for (const p of policies) permissions.push(permissionArg(e, p, defaultRole));
      // A saved policy is that profile's inline file already (its field is disabled).
      if (e.inlineFile.trim() && !chosen.endsWith('.json')) policyFiles.push(`${e.name}=${e.inlineFile.trim()}`);
    }
    // Every profile's, after the profiles' own (the CLI leaves a saved policy alone).
    if (globalPolicyFile.trim()) policyFiles.push(globalPolicyFile.trim());
    // Ceilings set per profile: `-s ceiling=` is a mapping, these first, then the one for all profiles
    // ("*"), else what the config gives the others.
    const allCeiling = fieldSettings.ceiling;
    const ceilings = entries.filter((e) => e.ceiling && !onRole(e, config, allKind));
    const own = Object.fromEntries(ceilings.map((e) => [e.name, e.ceiling === 'none' ? null : e.ceiling]));
    const configCeiling = config?.ceiling;
    const ceilingItem = ceilings.length === 0
      ? (allCeiling ? [`ceiling=${allCeiling}`] : [])
      : [`ceiling=${JSON.stringify({
        ...own,
        ...(allCeiling ? { '*': allCeiling === 'none' ? null : allCeiling }
          : typeof configCeiling === 'string' ? { '*': configCeiling } : configCeiling ?? {}),
        ...own,
      })}`];
    // A role chosen for all profiles with no name: the config's role_name, else the template's name.
    const allRole = allRoleChosen && !everyOwn &&fieldSettings.role_name === undefined && !config?.role_name
      ? [`role_name=${DEFAULT_ROLE_NAME}`] : [];
    // A picked profile's own guards: `-s profile_guards=` replaces the config's mapping, so each carries what the
    // config's glob gives it besides, and the config's globs follow for the other profiles (first match wins).
    const guarded = ownGuards(profileGuards, entries);
    const guardItem = guarded.length === 0 ? [] : [`profile_guards=${JSON.stringify({
      ...Object.fromEntries(guarded.map(([name, levels]) => [name, { ...configGuardsFor(name, config), ...levels }])),
      ...Object.fromEntries(Object.entries(config?.profile_guards || {}).filter(([glob]) => !guarded.some(([name]) => name === glob))),
    })}`];
    return {
      // A new folder: where it comes back (remote.folders), named; the server makes nothing there until then.
      workspace: workspace.trim(),
      template: remote ? template || null : null,
      new_folder: remote && onNewFolder ? workspace.trim() || null : null,
      permissions: noAws ? [] : permissions,
      no_aws: noAws,
      // -n: every profile's own role_arn (with a profile after @, the rows above carry it instead).
      no_role: !noAws && everyOwn && !source ? true : null,
      policy_files: noAws ? [] : policyFiles,
      // Without AWS nothing of the profiles' applies: their region, requests, the guards, the AWS budget.
      region: noAws ? null : region.trim() || null,
      ask_access: noAws || askAccess === '' ? null : askAccess === 'true',
      escalation_guard: noAws ? null : escalation,
      exfiltration_guard: noAws ? null : exfiltration || null,
      egress: egress || null,
      agent: agents.length === 0 ? null : agents.length === 1 ? agents[0] : agents,
      ide: ide || null,
      attach: (attach || null) as StartSessionOptions['attach'],
      extensions,
      tools,
      report_after: minutes(reportAfter),
      monitor_every: minutes(monitorEvery),
      token_budget: minutes(tokenBudget),
      aws_budget: noAws ? null : minutes(awsBudget),
      launch_ide: remote ? false : launchIde,
      remote: remote || null,
      task: remote ? task.trim() || null : null,
      create_workspace: false,
      config_path: configPath.trim() || null,
      // '' asks for the main config alone; null would mean "the one in use".
      org: org ?? null,
      settings: [...(chips ? chipSettings(chips, picked) : []), ...otherSettings, ...(noAws ? [] : [...ceilingItem, ...allRole, ...guardItem]),
        // Of the usage-limit choices, only this kind of session's: the other one's is left from before a switch.
        ...Object.entries(fieldSettings).filter(([k, v]) => v !== undefined && k !== 'ceiling' && k !== 'profile_guards'
          && (!k.startsWith('resume.') || k === (remote ? 'resume.remote' : 'resume.local'))
          && (k !== 'mcp_only' || mcpOnlyAvailable) && (k !== 'logging_account.athena.enabled' || (logArchive && !noAws))
          && !(['role_name', 'destructive_guard', 'destructive_tag'].includes(k) && noAws)
          && (k !== 'remote.region' || (remote && REGION.test(v.trim())))
          && (k !== 'role_name' || (ROLE_NAME.test(v.trim()) && !everyOwn))
          && (k !== 'destructive_tag' || (DESTRUCTIVE_TAG.test(v.trim())
            && ((fieldSettings.destructive_guard || config?.destructive_guard) === 'own'
              || guarded.some(([, levels]) => levels.destructive_guard === 'own')
              || Object.values(config?.profile_guards || {}).some((levels) => levels.destructive_guard === 'own'))))
          && (k !== 'remote.mobile_signin' || remote) && (k !== 'agent_cli' || !remote) && (k !== 'remote.git_history' || remote) && (k !== 'models' || modelsShown))
          .map(([k, v]) => `${k}=${k === 'models' ? JSON.stringify(mergedModels(config, modelChoices(v))) : v}`)],
      egress_allow: allowlistOn ? egressAllow : [],
      egress_deny: allowlistOn ? egressDeny : [],
      egress_undeny: allowlistOn ? egressUndeny : [],
      egress_packages: allowlistOn && egressPackages ? egressPackages === 'true' : null,
      git_identity: gitIdentity === '' ? null : gitIdentity === 'set' ? { name: gitName.trim(), email: gitEmail.trim() } : gitIdentity,
      git_host_config: gitHostConfig,
      // Only hosts the loaded config still has a token for: one kept from a
      // previous org or a recorded session has no checkbox to untick it, and
      // the server would refuse the start.
      git_credentials: config && gitCredentials ? gitCredentials.filter((h) => tokenHosts.includes(h)) : gitCredentials,
      git_tokens: gitTokens,
      git_ssh_key: config?.git?.ssh_key && !gitSshKey && !gitSshKeyFile.trim() ? false : null,
      git_ssh_key_file: gitSshKeyFile.trim() || null,
      git_clone: gitClone === '' ? null : gitClone === 'true',
      git_push_branches: gitPushBranches,
    };
  }, [entries, noAws, allOwn, allSource, workspace, region, askAccess, escalation, exfiltration, egress, agents, ide, attach,
      extensions, tools, reportAfter, monitorEvery, tokenBudget, awsBudget, launchIde, remote, task, onNewFolder, template,
      egressAllow, egressDeny, egressUndeny, egressPackages, allowlistOn, gitIdentity, gitName, gitEmail, gitHostConfig, gitCredentials,
      gitTokens, gitSshKey, gitSshKeyFile, gitClone, gitPushBranches, fieldSettings, otherSettings, globalPolicyFile, configPath, org, config, tokenHosts,
      chips, picked, mcpOnlyAvailable, logArchive, allRoleChosen, allPolicy, profileGuards]);

  // How much of the session layer each profile would use, measured by the server as a start works it out
  // (reads only: the caller's account, the named policies from IAM), again a moment after an AWS option changes.
  const [measures, setMeasures] = useState<PolicyMeasure[] | null>(null);
  // The policies saved from the UI, offered as a ceiling too.
  const [savedPolicies, setSavedPolicies] = useState<SavedPolicy[]>([]);
  useEffect(() => { api.listPolicyFiles().then(setSavedPolicies).catch(() => setSavedPolicies([])); }, []);
  const measureKey = JSON.stringify([options.permissions, options.policy_files, options.settings, options.escalation_guard,
    options.exfiltration_guard, options.region, options.no_role, options.org, options.config_path, options.workspace]);
  // The bar dims at once when an option changes, and the measure follows a moment later (one per burst of
  // typing): the server answers in about a tenth of a second, its reads kept.
  const [measuring, setMeasuring] = useState(false);
  useEffect(() => {
    // Shown under the picked profiles only: none picked, nothing to measure.
    if (noAws || !config || entries.length === 0) { setMeasures(null); setMeasuring(false); return; }
    let gone = false;
    setMeasuring(true);
    const timer = window.setTimeout(() => {
      // Only the saved grants need the workspace: until it is typed in full, none.
      const path = options.workspace;
      api.measureStart({ ...options, workspace: path.startsWith('/') || path.startsWith('~') ? path : '~' })
        .then((found) => { if (!gone) setMeasures(found); })
        .catch(() => { if (!gone) setMeasures(null); })
        .finally(() => { if (!gone) setMeasuring(false); });
    }, 200);
    return () => { gone = true; window.clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- measured again when an AWS option changes, not at every keystroke elsewhere
  }, [measureKey, noAws, config, entries.length === 0]);

  // "Main config only" needs saying (--org '') only when Settings selects an organization; else it is the default.
  const cliPreview = useMemo(() => cliCommand({ ...options, org: options.org === '' && !orgs?.active ? null : options.org,
    new_folder: remote && onNewFolder ? (workspace.trim() || '<folder>') : null },
    Boolean(confirmCreate)), [options, confirmCreate, orgs, remote, onNewFolder, workspace]);
  // A plan is about one start: any change to it asks for a new one. Except the change the plan itself brings:
  // a new folder, confirmed in the dialog, is checked as one and then becomes the form's (checkPlan).
  const keepPlan = useRef(false);
  useEffect(() => {
    if (keepPlan.current) {
      keepPlan.current = false;
      return;
    }
    setPlan(null);
  }, [options]);
  // What is sent is shown above the options: brought into view when it comes, as the button is far below it.
  const planRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!plan) return;
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    planRef.current?.scrollIntoView?.({ behavior: reduce ? 'auto' : 'smooth', block: 'center' });
  }, [plan]);

  // The draft (drafts.ts): kept from the first thing the user changes, or from the start when the form
  // opened from it; while the panel is open, the dock leaves it out.
  const [touched, setTouched] = useState(Boolean(draft?.fromDraft));
  const draftKind = draft?.kind;
  useEffect(() => {
    if (!draftKind) return;
    setPanelOpen(draftKind, true);
    return () => setPanelOpen(draftKind, false);
  }, [draftKind]);
  useEffect(() => {
    if (!draftKind || !touched) return;
    const chipItems = chips ? chipSettings(chips, picked).length : 0;
    saveDraft({ kind: draftKind, initial: { ...options, settings: (options.settings ?? []).slice(chipItems), task: task || null,
      remote: remote || null }, chips: chips ? { ...chips, picked } : undefined });
  }, [draftKind, touched, options, task, remote, chips, picked]);

  const chosenHosts = gitCredentials ?? tokenHosts;
  const toggleToken = (host: string) => {
    const next = chosenHosts.includes(host) ? chosenHosts.filter((h) => h !== host) : [...chosenHosts, host];
    // Every token ticked again is "the config's", so a later token in the config is included too.
    setGitCredentials(tokenHosts.every((h) => next.includes(h)) ? null : next);
  };
  const configIdentity = config?.git?.identity === 'set' ? `${config.git.name} <${config.git.email}>` : config?.git?.identity || 'host';

  // Profiles whose session policy lets them rewrite IAM (AdministratorAccess, a custom policy with iam:*...).
  // At start, cactus reads the policies' statements and raises the guard to medium; the form says so first,
  // so the choice is made before the container runs, and a level set here is kept as it is. By content, from
  // the measure (whatever the names); by name at once, before the measure comes back.
  const escalating = useMemo(() => {
    const broad = new Set([UNRESTRICTED, ...(config?.defaults.common_policies || []).filter((p) => p.escalates).map((p) => p.value)]);
    const byName = entries
      .filter((e) => (e.policy === CUSTOM ? e.custom.split(/[\s,]+/).some((ref) => broad.has(ref)) : broad.has(e.policy)))
      .map((e) => e.name);
    const byContent = (measures || []).filter((m) => m.escalates.length > 0).map((m) => m.profile);
    // A profile with an escalation level of its own (picked here, or the config's glob for it) keeps it: the
    // start raises none there, and all profiles' slider does not reach it.
    const ownLevel = (name: string) => Boolean(profileGuards[name]?.escalation_guard || configGuardsFor(name, config).escalation_guard);
    return [...new Set([...byName, ...byContent])].filter((name) => !ownLevel(name));
  }, [entries, config, measures, profileGuards]);
  // The level the all-profiles guard has at start on such profiles: the one picked here, else the config's,
  // raised to medium (as the start does). The warning says it as it is, an off chosen here included.
  const configGuardLevel = config?.escalation_guard.level || 'off';
  const guardAtStart = escalation
    ?? (SESSION_LEVELS.indexOf(configGuardLevel) >= SESSION_LEVELS.indexOf('medium') ? configGuardLevel : 'medium');
  const guardHolds = SESSION_LEVELS.indexOf(guardAtStart) >= SESSION_LEVELS.indexOf('medium');

  // Raised once, when such a policy is first chosen: the slider then shows
  // medium instead of off, and the AWS tab opens and scrolls to it, marked for
  // a moment. Moving it back to off is the user's decision, and the start respects it.
  const [guardNoticed, setGuardNoticed] = useState(false);
  useEffect(() => {
    if (noAws || escalating.length === 0) {
      setGuardNoticed(false);
      return;
    }
    if (guardNoticed) return;
    setGuardNoticed(true);
    setTab('aws');
    setGuardScope('');  // all profiles' guard, the one raised
    setAttention(true);
    setEscalation((current) => current ?? 'medium');
  }, [escalating, noAws, guardNoticed]);

  useEffect(() => {
    if (!attention || tab !== 'aws') return;
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    guardRef.current?.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'center' });
    const timer = window.setTimeout(() => setAttention(false), 2400);
    return () => window.clearTimeout(timer);
  }, [attention, tab]);

  const start = async (createWorkspace: boolean) => {
    setSubmitting(true);
    setError(null);
    try {
      if (live) {
        const result = live.remoteId ? await api.reconfigureRemote(live.remoteId, options)
          : await api.reconfigureSession(live.sessionId, options);
        live.onApplied(result);
        return;
      }
      if (scheduled) {
        const job = await api.scheduleStart(when, { ...options, create_workspace: createWorkspace, task: task.trim() || null });
        if (draftKind) discardDraft(draftKind);
        onScheduled?.(job.job, job.local);
        return;
      }
      const result = await api.startSession({ ...options, create_workspace: createWorkspace });
      if (draftKind) discardDraft(draftKind);
      if (result.remote_id) {
        onRemoteStarted?.(result.remote_id);
      } else {
        onStarted(result.session_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : scheduled ? 'Failed to schedule the session' : 'Failed to start session');
    } finally {
      setSubmitting(false);
      setConfirmCreate(null);
    }
  };

  // No profile picked: the session takes the config's profiles and their policies, which the form shows only
  // by name. They are measured (escalation read from the policies' statements) and confirmed before the start.
  const [confirmProfiles, setConfirmProfiles] = useState<{ create: boolean; found: PolicyMeasure[] | null; problem: string | null } | null>(null);
  const [checkingProfiles, setCheckingProfiles] = useState(false);
  const launch = async (createWorkspace: boolean) => {
    if (noAws || entries.length > 0 || confirmProfiles) {
      setConfirmProfiles(null);
      await start(createWorkspace);
      return;
    }
    setCheckingProfiles(true);
    try {
      setConfirmProfiles({ create: createWorkspace, found: await api.measureStart(options), problem: null });
    } catch (err) {
      setConfirmProfiles({ create: createWorkspace, found: null, problem: err instanceof Error ? err.message : String(err) });
    } finally {
      setCheckingProfiles(false);
      setConfirmCreate(null);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!options.workspace) return;
    setError(null);
    // A role name, a profile or a tag that is not one: said here, not after a refusal (or, for a setting
    // the options leave out when it is invalid, instead of a session started without it).
    const awsProblems = noAws ? [] : [...entries.map((x) => entryProblem(x)), allRoleProblem, destructiveTagProblem];
    // A git token typed and not added would start the session without it.
    const gitProblem = gitDraftProblem(gitTokenDraft);
    if (awsProblems.some(Boolean) || gitProblem) {
      if (awsProblems.some(Boolean)) {
        setProfileDetails(true);
        if (allRoleProblem) setAllOpen(true);
        setTab('aws');
      } else {
        setTab('git');
      }
      setError([...awsProblems, gitProblem].filter(Boolean).join(' '));
      return;
    }
    if (live) {  // the workspace is the running session's: nothing to look at or create
      await start(false);
      return;
    }
    if (remote && !task.trim() && !chosenTemplate?.task) {
      setError("Write the task: the agent's first instruction on the instance.");
      return;
    }
    // A remote start shows what it sends first: the same button checks, then starts once the plan is on screen.
    if (remote && !plan) {
      await checkPlan(false);
      return;
    }
    if (options.new_folder) {  // nothing to look at here: the folder is made when the work comes back
      await launch(false);
      return;
    }
    let stat;
    try {
      stat = await api.statPath(options.workspace);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Cannot check the workspace path');
      return;
    }
    if (stat.exists && !stat.is_dir) {
      setError(`${stat.path} exists and is not a directory.`);
      return;
    }
    if (!stat.exists) {
      setConfirmCreate({ path: stat.path, then: 'start' }); // a missing directory is always confirmed first
      return;
    }
    await launch(false);
  };

  const checkPlan = async (asNewFolder: boolean) => {
    setPlanning(true);
    setError(null);
    try {
      if (!asNewFolder && !options.new_folder) {
        const stat = await api.statPath(options.workspace);
        if (stat.exists && !stat.is_dir) throw new Error(`${stat.path} exists and is not a directory.`);
        if (!stat.exists) {
          setConfirmCreate({ path: stat.path, then: 'plan' });
          return;
        }
      }
      const found = await api.planRemote(asNewFolder ? { ...options, new_folder: options.workspace } : options);
      if (asNewFolder && !onNewFolder) {
        keepPlan.current = true;  // the options change below is the one this plan was made for
        setOnNewFolder(true);
      }
      setPlan(found);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to check the remote start');
    } finally {
      setPlanning(false);
      if (asNewFolder) setConfirmCreate(null);
    }
  };

  const copyCommand = () => {
    navigator.clipboard?.writeText(cliPreview).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }).catch(() => undefined);
  };

  const configProfiles = config?.profiles.join(', ') || 'default';
  const templates = Object.keys(config?.remote?.templates || {});
  const chosenTemplate = config?.remote?.templates?.[template || config?.remote?.template || ''];
  const ideLabel = (value?: string) => config?.defaults.ides?.find((i) => i.value === value)?.label || value || 'VS Code';
  const chosenIde = config?.defaults.ides?.find((i) => i.value === (ide || config?.ide));
  const chosenIdeKey = ide || config?.ide || 'vscode';
  // The ways the chosen editor can attach (Kiro: SSH only), and the one this start takes.
  const attachWays = chosenIde?.attaches || [];
  const configAttach = config?.attach || 'ssh';
  const chosenAttach = attachWays.find((w) => w.value === (attach || configAttach)) || attachWays[0];
  const configAgents = defaultAgents(config, chosenIdeKey);
  const noAgent = agents[0] === 'none';
  const chosenAgents = noAgent ? [] : agents.length ? agents : configAgents;
  // Where this session's analyses run, as the server resolves it: bedrock when the config (or this form) says so,
  // else the CLI of the agents ticked (claude or codex only a preference among them).
  const pickedEngine = fieldSettings['analysis.engine'] as AnalysisEngine | undefined;
  const analysisEngine = analysisEngineFor(config && pickedEngine
    ? { ...config, analysis: { ...config.analysis, engine: pickedEngine, engine_preference: pickedEngine } } : config, chosenAgents);
  const monitorOn = (minutes(monitorEvery) ?? config?.analysis.monitor_minutes ?? 0) > 0;
  const analysisOn = (minutes(reportAfter) ?? config?.analysis.auto_minutes ?? 0) > 0 || monitorOn;
  const enforce = fieldSettings['budget.enforce'] ? fieldSettings['budget.enforce'] === 'true' : Boolean(config?.budget?.enforce);
  const bedrock = config?.auth.mode === 'bedrock';
  const packagesOn = egressPackages ? egressPackages === 'true' : config?.egress?.packages !== false;
  const egressBuiltin = builtinEgressHosts(config?.defaults, chosenAgents, chosenIdeKey, bedrock, packagesOn);
  const builtinDenied = config?.defaults.egress_builtin?.denied || [];
  // A built-in allowed host taken back is still an egress.deny entry, but it is
  // shown once: struck in the allowed list, where ↺ gives it back.
  const shownInDeny = (h: string) => !egressBuiltin.includes(h);
  const exfiltrationLevel = exfiltration || configExfiltration;
  const cloneOn = gitClone ? gitClone === 'true' : Boolean(config?.git?.clone);
  const configBranches = config?.git?.push_branches || ['agent/*'];
  // The agent's tools: the list this session gets (null: every tool), the config's, or the one set here.
  const configTools = config?.allowed_tools ?? null;
  const sessionTools = toolList(fieldSettings.allowed_tools);
  const toolsShown = sessionTools === undefined ? configTools : sessionTools;
  const setToolList = (list: string[] | null) => setField('allowed_tools',
    JSON.stringify(list) === JSON.stringify(configTools) ? undefined : list === null ? 'null' : JSON.stringify(list));
  // Model and effort, for the agents of this session that have them (models:).
  // What runs the model: the agents chosen; remotely with none, the editor's own AI as its CLI (Kiro, Cursor:
  // remote.py remote_agent). Locally, the editor's own AI picks its model in the editor.
  const nativeClis = ['kiro', 'cursor'];
  const modelAgents = !modelsShown ? [] : chosenAgents.length === 0
    ? (remote && nativeClis.includes(chosenIdeKey) ? [chosenIdeKey] : [])
    : chosenAgents.filter((a) => (config?.defaults.model_agents || ['claude-code', 'codex']).includes(a));
  const agentLabel = (value: string) => config?.defaults.agents?.find((a) => a.value === value)?.label
    || (nativeClis.includes(value) ? `${ideLabel(value)} CLI` : value);
  // Claude Code on Bedrock runs auth.model locally; a remote session passes the model to its CLI.
  const bedrockModel = (agent: string) => agent === 'claude-code' && !remote && config?.auth.mode === 'bedrock';
  const models = modelChoices(fieldSettings.models);
  const setModel = (agent: string, key: 'model' | 'effort', value: string) => {
    const next: ModelChoices = { ...models, [agent]: { ...models[agent], [key]: value || undefined } };
    const kept = Object.fromEntries(Object.entries(next).map(([a, c]) => [a, Object.fromEntries(Object.entries(c).filter(([, v]) => v))])
      .filter(([, c]) => Object.keys(c).length > 0));
    setField('models', Object.keys(kept).length ? JSON.stringify(kept) : undefined);
  };
  const resumeKey = remote ? 'resume.remote' : 'resume.local';
  const configFolders = config?.read_only_folders ?? [];
  // "For all profiles" › Credentials: the config's (''), scoped ('none', -s role_name=none) or a role
  // (-s role_name=NAME: the config's role_name, else the template's, when none is typed).
  const roleSetting = fieldSettings.role_name;
  const allKind: '' | 'none' | 'role' = roleSetting === undefined ? (allRoleChosen ? 'role' : '') : roleSetting === 'none' ? 'none' : 'role';
  const allOnRole = allKind === 'role' || (allKind === '' && Boolean(config?.role_name));
  // Profile role (/n) for all: with picked profiles a profile after @ may assume the role named here.
  const allOwnOn = allOnRole && allOwn;
  const allSourceOn = allOwnOn && entries.length > 0 ? allSource.trim() : '';
  // The role name typed for all profiles is left out of the options when it is not one (an ARN pasted):
  // said, and the start held back, rather than a session started on scoped credentials without a word.
  const allRoleNameShown = allOnRole && !(allOwnOn && !allSourceOn) && roleSetting && roleSetting !== 'none' ? roleSetting : '';
  const allRoleProblem = allRoleNameShown && !ROLE_NAME.test(allRoleNameShown)
    ? `For all profiles: ${allRoleNameShown} is not a role name (the name alone, not its ARN: letters, digits and +=,.@_-, up to 64).`
    : !allSourceOn ? null
    : !/^[A-Za-z0-9_.@-]{1,64}$/.test(allSourceOn) ? `For all profiles: ${allSourceOn} is not a profile name.`
    : !roleSetting || roleSetting === 'none' ? `For all profiles: name the role of each profile's account that ${allSourceOn} assumes.`
    : null;
  // Likewise the tag of "Only what the agent creates", which the options leave out when it is not key=value.
  // The guards' scope bar: with two picked profiles or more, the guards shown are all profiles' ('') or one's own.
  const scopeNames = noAws ? [] : entries.map((e) => e.name).filter(isProfileName);
  // All profiles' level of a guard reaches a picked profile unless the profile, or the config's glob for it, sets
  // its own (a glob row always takes it). Once no profile takes any of them, All profiles has nothing to set.
  const takesAll = (key: keyof ProfileGuards) => scopeNames.length < 2
    || entries.some((e) => !isProfileName(e.name) || !(profileGuards[e.name]?.[key] || configGuardsFor(e.name, config)[key]));
  const allTaken = { escalation_guard: takesAll('escalation_guard'), destructive_guard: takesAll('destructive_guard'),
    exfiltration_guard: takesAll('exfiltration_guard') };
  const allScopeOff = !allTaken.escalation_guard && !allTaken.destructive_guard && !allTaken.exfiltration_guard;
  const scope = scopeNames.length > 1 && scopeNames.includes(guardScope) ? guardScope
    : scopeNames.length > 1 && allScopeOff ? scopeNames[0] : '';
  const withOwnGuards = new Set(ownGuards(profileGuards, entries).map(([name]) => name));
  // What a profile gets when it sets nothing of its own: all profiles' levels, or the config's for its glob.
  const allGuards: Required<ProfileGuards> = {
    escalation_guard: escalation ?? config?.escalation_guard.level ?? 'off',
    destructive_guard: (fieldSettings.destructive_guard || config?.destructive_guard || 'off') as Required<ProfileGuards>['destructive_guard'],
    exfiltration_guard: exfiltration || configExfiltration,
  };
  const inheritedGuards = (name: string): Required<ProfileGuards> => ({ ...allGuards, ...configGuardsFor(name, config) });
  const setOwnGuard = (name: string, key: keyof ProfileGuards, value: string | null) =>
    setProfileGuards((g) => ({ ...g, [name]: { ...g[name], [key]: value || undefined } }));
  const destructiveOwn = (fieldSettings.destructive_guard || config?.destructive_guard) === 'own'
    || scopeNames.some((name) => (profileGuards[name]?.destructive_guard || inheritedGuards(name).destructive_guard) === 'own');
  const destructiveTag = destructiveOwn ? fieldSettings.destructive_tag?.trim() || '' : '';
  const destructiveTagProblem = destructiveTag && !DESTRUCTIVE_TAG.test(destructiveTag)
    ? `Deletion guard: ${destructiveTag} is not a tag: key=value, the key not starting with aws: or cactus:.`
    : null;
  // What "For all profiles" gives each picked profile's row as its default.
  const shared: SharedChoices = { policy: allPolicy, roleKind: allKind, roleName: roleSetting && roleSetting !== 'none' ? roleSetting : '',
    own: allOwnOn, source: allSourceOn, ceiling: fieldSettings.ceiling || '', inlineFile: globalPolicyFile };
  const [allOpen, setAllOpen] = useState(false);
  // Whose ceiling applies, for the note above the guards: the role's, or yours (narrowed by a ceiling if set).
  const everyOnRole = entries.length ? entries.every((e) => onRole(e, config, allKind)) : allOnRole;
  const someOnRole = entries.length ? entries.some((e) => onRole(e, config, allKind)) : allOnRole;
  const ceilingSet = entries.length
    ? entries.some((e) => !onRole(e, config, allKind) && (e.ceiling ? e.ceiling !== 'none'
      : fieldSettings.ceiling ? fieldSettings.ceiling !== 'none' : configCeilingFor(e.name, config)))
    : Boolean(fieldSettings.ceiling ?? config?.ceiling);
  const allFields = [region.trim(), allPolicy && entries.length > 0, roleSetting !== undefined || allRoleChosen || allOwnOn, fieldSettings.ceiling,
    globalPolicyFile.trim()];
  const allChanged = allFields.filter(Boolean).length;

  // What each part changes from the config: its count, and Reset all.
  const modelsChanged = !modelsShown ? 0 : Object.values(models).reduce((n, c) => n + Object.keys(c).length, 0);
  // A remote session always runs the agent's CLI and opens no editor: Agent CLI, Extensions and the editor window
  // are a local session's only.
  const containerChanged = [!remote && extensions.length, tools.length, !remote && !launchIde,
    !remote && fieldSettings.agent_cli, fieldSettings.lock_installs,
    fieldSettings.allowed_tools !== undefined, fieldSettings.read_only_folders].filter(Boolean).length;
  const changed: Record<Tab, number> = {
    aws: (noAws ? []
      : [askAccess, escalation, fieldSettings.mcp_only, remote && fieldSettings['remote.mobile_signin'],
        fieldSettings.destructive_guard, ...allFields, ...ownGuards(profileGuards, entries)]).filter(Boolean).length,
    network: [egress, egressAllow.length, egressDeny.length, egressUndeny.length, egressPackages, !noAws && exfiltration,
      fieldSettings['egress.analysis']].filter(Boolean).length,
    git: [gitIdentity, gitHostConfig.length, gitCredentials !== null, gitTokens.length, config?.git?.ssh_key && !gitSshKey, gitSshKeyFile.trim(),
      !remote && gitClone, gitPushBranches.length, remote && fieldSettings['remote.git_history']].filter(Boolean).length,
    scans: [reportAfter, monitorEvery, tokenBudget, !noAws && awsBudget, fieldSettings['budget.enforce'], fieldSettings['analysis.level'],
      fieldSettings['analysis.notify'], fieldSettings['analysis.engine'],
      !noAws && logArchive && fieldSettings['logging_account.athena.enabled']].filter(Boolean).length,
    more: [configPath.trim(), otherSettings.length].filter(Boolean).length,
  };
  const changedTotal = Object.values(changed).reduce((a, b) => a + b, 0) + containerChanged + modelsChanged;
  const resetAll = () => {
    setRegion(''); setAskAccess(''); setExfiltration(''); setEscalation(null); setGlobalPolicyFile('');
    setProfileGuards({}); setGuardScope('');
    setExtensions([]); setTools([]); setLaunchIde(true);
    setEgress(''); setEgressAllow([]); setEgressDeny([]); setEgressUndeny([]); setEgressPackages('');
    setGitIdentity(''); setGitName(''); setGitEmail(''); setGitHostConfig([]); setGitCredentials(null); setGitTokens([]); setGitTokenDraft(EMPTY_GIT_DRAFT); setGitSshKey(true);
    setGitClone(''); setGitPushBranches([]);
    setReportAfter(''); setMonitorEvery(''); setTokenBudget(''); setAwsBudget('');
    setFieldSettings({}); setOtherSettings([]); setConfigPath(''); setAllRoleChosen(false); setAllPolicy('');
  };

  // A remote session's git keeps the start's files on its instance: its form has no git tab.
  const liveTabs = live?.remoteId ? LIVE_TABS.filter((t) => t !== 'git') : LIVE_TABS;
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const onTabKey = (e: KeyboardEvent<HTMLButtonElement>) => {
    const step = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1 : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? -1 : 0;
    if (!step) return;
    e.preventDefault();
    const tabs = live ? TABS.filter((t) => liveTabs.includes(t.id)) : TABS;
    const next = tabs[(tabs.findIndex((t) => t.id === tab) + step + tabs.length) % tabs.length].id;
    setTab(next);
    tabRefs.current[next]?.focus();
  };

  // The chips: the form's own (configuration, agents, editor, attach, template), then the page bar's -s items.
  const agentOptions = (config?.defaults.agents || [{ value: 'claude-code', label: 'Claude Code', extension: '' }])
    .map((a) => ({ value: a.value, label: `${a.label}${a.experimental ? ' (experimental)' : ''}` }));
  // Back to the default when the choice is the default again; none ticked is the editor's own AI.
  const chooseAgents = (next: string[]) => setAgents(next.join(',') === configAgents.join(',') ? [] : next.length === 0 ? ['none'] : next);
  const configTemplate = config?.remote?.template ?? '';
  // Where a remote session's instance runs (remote.region), apart from its profiles' region: '' is remote.profile's.
  const configRegion = config?.remote?.region ?? '';
  const sameValue = (a: string | string[], b: string | string[]) => JSON.stringify(a) === JSON.stringify(b);
  const chipList: Chip[] = [
    ...(orgs && orgs.orgs.length > 0 ? [{
      key: 'org', label: 'Configuration', value: org ?? '', configValue: orgs.active ?? '', changed: (org ?? '') !== (orgs.active ?? ''),
      options: [{ value: '', label: 'Main config only' }, ...orgs.orgs.filter((o) => o.valid).map((o) => ({ value: o.name, label: o.name }))],
      onChoose: (v: string | string[]) => setOrg(String(v)),
    }] : []),
    {
      key: 'agent', label: 'Agents', multi: true, value: chosenAgents, options: agentOptions, changed: agents.length > 0,
      none: `${ideLabel(chosenIdeKey)}'s own AI`, onChoose: (v) => chooseAgents(v as string[]),
    },
    {
      key: 'ide', label: 'Editor', value: chosenIdeKey, configValue: config?.ide, changed: !!ide && ide !== config?.ide,
      options: (config?.defaults.ides || []).map((i) => ({ value: i.value, label: `${i.label}${i.experimental ? ' (experimental)' : ''}` })),
      onChoose: (v) => setIde(v === config?.ide ? '' : String(v)),
    },
    ...(!remote ? [{
      key: 'attach', label: 'Attach with', value: chosenAttach?.value || 'ssh', configValue: configAttach,
      changed: !!attach && attach !== configAttach,
      options: (attachWays.length ? attachWays.map((w) => w.value) : ['ssh']).map((w) => ({ value: w, label: ATTACH_LABELS[w] ?? w })),
      fixed: attachWays.length > 1 ? undefined : `${chosenIde?.label || 'This editor'} attaches over SSH only`,
      onChoose: (v: string | string[]) => setAttach(v === configAttach ? '' : String(v)),
    }] : []),
    ...(remote && templates.length > 0 ? [{
      key: 'template', label: 'Template', value: template || configTemplate, configValue: configTemplate, changed: !!template && template !== configTemplate,
      options: [...(configTemplate ? [] : [{ value: '', label: 'None' }]), ...templates.map((name) => ({ value: name, label: name }))],
      onChoose: (v: string | string[]) => setTemplate(v === configTemplate ? '' : String(v)),
    }] : []),
    ...(remote ? [{
      key: 'region', label: 'Instance region', value: fieldSettings['remote.region'] || configRegion, configValue: configRegion,
      changed: Boolean(fieldSettings['remote.region']) && fieldSettings['remote.region'] !== configRegion,
      options: [...(config?.remote?.region ? [] : [{ value: '', label: "remote.profile's" }]),
        ...regionOptions(fieldSettings['remote.region'] || config?.remote?.region)],
      onChoose: (v: string | string[]) => setField('remote.region', v === configRegion ? undefined : String(v)),
    }] : []),
    ...(chips?.items ?? []).filter((item) => item.key !== 'region').map((item) => ({
      key: item.key, label: item.label, value: picked[item.key] ?? item.value, options: item.options, multi: item.multi,
      configValue: Array.isArray(item.value) ? undefined : item.value, changed: item.key in picked,
      onChoose: (v: string | string[]) => setPicked((p) => {
        const { [item.key]: _dropped, ...rest } = p;
        return sameValue(v, item.value) ? rest : { ...p, [item.key]: v };
      }),
    })),
  ];
  // Here or remote, when the panel is not one page's own; a new folder is a tick under the workspace.
  const whereChoices = ([['local', 'This computer'], ['remote', 'Remote instance']] as const).filter(() => !where);
  const whereNow = remote ? 'remote' : 'local';
  const startLabel = live ? 'Apply to the running session' : scheduled ? `Schedule ${remote ? 'the remote session' : 'the session'}`
    : remote ? 'Start on the remote instance' : (submitLabel || 'Start session');
  const shownTabs = live ? TABS.filter((t) => liveTabs.includes(t.id)) : TABS;

  // The agent's model and effort: remotely after the chips, locally under the scheduled session's first instruction.
  const modelFields = modelAgents.length > 0 && (
    <div role="group" aria-label="Model" style={{ ...styles.gridSelects, marginBottom: 2 }}>
      {modelAgents.flatMap((agent) => {
        // This agent's own levels; one already chosen (or the config's) stays listed even if it is not one.
        const levels = config?.defaults.agent_efforts?.[agent] ?? config?.defaults.effort_levels ?? [];
        const shownLevels = [...new Set([...levels, ...[models[agent]?.effort].filter((l): l is string => !!l)])];
        const configModel = config?.models?.[agent]?.model;
        return [
          <Opt key={`${agent}-model`} label={`${agentLabel(agent)} model`} flag="-s models=" wide={shownLevels.length === 0}>
            {(id) => <>
              <input id={id} style={{ ...s.input, ...s.mono }} value={models[agent]?.model || ''} disabled={bedrockModel(agent)}
                list={`${id}-models`} onChange={(e) => setModel(agent, 'model', e.target.value.trim())}
                placeholder={bedrockModel(agent) ? 'auth.model (Bedrock)'
                  : configModel ? `${configModel} (config default)` : 'its default; type any model'} />
              <datalist id={`${id}-models`}>
                {(config?.defaults.model_suggestions?.[agent] || []).map((m) => <option key={m} value={m} />)}
              </datalist>
            </>}
          </Opt>,
          ...(shownLevels.length > 0 ? [
            <Opt key={`${agent}-effort`} label={`${agentLabel(agent)} effort`} flag="-s models=">
              {(id) => <DefaultSelect id={id} value={models[agent]?.effort || ''}
                onChange={(v) => setModel(agent, 'effort', v)}
                configValue={config?.models?.[agent]?.effort ?? null} configLabel="Its default"
                options={shownLevels.map((l) => ({ value: l, label: l }))} />}
            </Opt>,
          ] : []),
        ];
      })}
    </div>
  );

  return (
    <form onSubmit={submit} style={where ? styles.panelForm : styles.form}
      onChangeCapture={() => setTouched(true)} onClickCapture={(e) => {
        if ((e.target as HTMLElement).closest('button, input, select, label')) setTouched(true);
      }}>
      {!where && (
        <div style={styles.header}>
          <h3 style={{ ...s.h3, margin: 0, fontSize: 17 }}>Start a session</h3>
          <a href="#/docs/cli#starting-a-session" style={{ fontSize: 12.5, fontWeight: 550, color: colors.primary, textDecoration: 'none' }}>Guide →</a>
        </div>
      )}

      <div style={styles.essentials}>
        {live && !live.remoteId && (
          <div style={{ ...styles.note, ...styles.liveNote }}>
            Applied at once, the container left running: the profiles and their credentials, session policies,
            ceiling and region, the escalation, exfiltration and deletion guards, the allowlist&apos;s hosts, and
            git&apos;s identity, tokens, SSH key and settings. New credentials replace the session&apos;s; copies of
            the earlier ones keep their permissions until they expire (30 minutes at most). Claude Code is told what
            changed at its next step. The agent, the editor, the network mode, clone mode and the analyses stay as
            they started: they change with <b>Modify options and start</b>, after a stop.
          </div>
        )}
        {live?.remoteId && (
          <div style={{ ...styles.note, ...styles.liveNote }}>
            Applied at once on the instance, over its SSH: the profiles and their credentials (a new profile&apos;s
            are made here and sent), session policies, ceiling and region, the guards and the allowlist&apos;s hosts.
            Copies of the earlier credentials keep their permissions until they expire (30 minutes at most). Git keeps
            the start&apos;s settings there; everything else changes only with a new start.
          </div>
        )}
        {whereChoices.length > 1 && (
          <div role="radiogroup" aria-label="Where it runs" className="segmented" style={{ ...s.segmented, marginBottom: 12 }}>
            {whereChoices.map(([value, title]) => {
              const on = whereNow === value;
              const disabled = value !== 'local' && !config?.remote?.profile;
              return (
                <button key={value} type="button" role="radio" aria-checked={on} disabled={disabled}
                  title={disabled ? 'Remote instances need remote.profile, in Remote › Configure' : undefined}
                  onClick={() => { setRemote(value !== 'local'); setOnNewFolder(false); setPlan(null); }}
                  style={{ ...s.segment, ...(on ? s.segmentOn : {}) }}>{title}</button>
              );
            })}
          </div>
        )}

        {live ? (
          <Field label="Workspace">
            {(id) => <code id={id} style={{ ...s.mono, wordBreak: 'break-all' }}>{workspace}</code>}
          </Field>
        ) : <Field label="Workspace" hint={remote && onNewFolder ? 'A new folder: made here when the work comes back.' : undefined}>
          {(id) => <>
            <PathInput id={id} value={workspace} onChange={setWorkspace} mode="dir" placeholder="/home/me/project" title="Choose the workspace" list="recent-workspaces" />
            <datalist id="recent-workspaces">
              {recent.map((w) => <option key={w} value={w} />)}
            </datalist>
            {recent.length > 0 && (
              <div style={styles.recent}>
                {recent.slice(0, 5).map((w) => (
                  <button key={w} type="button" title={w} onClick={() => setWorkspace(w)}
                    style={{ ...styles.recentChip, ...(w === workspace.trim() ? styles.recentChipOn : {}) }}>
                    {w.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || w}
                  </button>
                ))}
              </div>
            )}
          </>}
        </Field>}

        {!live && <div style={{ ...styles.timing, ...(later ? styles.scheduleOn : {}) }} role="group" aria-label="When it runs">
          <div style={styles.timingLine}>
            <label style={styles.timingItem}>
              <svg aria-hidden width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M21 12a9 9 0 1 1-2.64-6.36" /><path d="M21 4v5h-5" />
              </svg>
              <span>At the usage limit</span>
              <DefaultSelect value={fieldSettings[resumeKey] || ''} onChange={(v) => setField(resumeKey, v)}
                style={{ ...s.input, width: 'auto', minWidth: 200, padding: '6px 10px', fontSize: 13 }} title={`-s ${resumeKey}=`}
                configValue={String(remote ? config?.resume?.remote ?? true : config?.resume?.local ?? false)}
                options={[{ value: 'false', label: 'Ask me' }, { value: 'true', label: 'Resume at the reset' }]} />
            </label>
            {onScheduled && (
              <label style={{ ...styles.timingItem, marginLeft: 'auto', cursor: 'pointer' }} title="Start it later, up to 8 days ahead">
                <input type="checkbox" checked={later} onChange={(e) => setLater(e.target.checked)} />
                <svg aria-hidden width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" />
                </svg>
                <span>Schedule</span>
              </label>
            )}
          </div>
          {scheduled && <>
            <WhenField value={when} onChange={setWhen} label="Schedule" />
            {!remote && (
              <Field label="First instruction">
                {(id) => <textarea id={id} rows={2} style={{ ...s.input, minHeight: 52, resize: 'vertical' }} value={task}
                  placeholder="Optional: given to the agent once the session runs" onChange={(e) => setTask(e.target.value)} />}
              </Field>
            )}
            {!remote && modelFields}
          </>}
        </div>}

        {!live && <div style={s.field}>
          <div style={styles.chipLine}>
            <div style={{ flex: '1 1 300px', minWidth: 0 }}><ChipRow chips={chipList} label="This session" /></div>
            <button type="button" aria-expanded={containerOpen} aria-controls={containerId} onClick={() => setContainerOpen((o) => !o)}
              className="chip" style={{ ...styles.moreButton, ...(containerOpen ? styles.moreButtonOn : {}) }}>
              Container
              {containerChanged > 0 && <span style={styles.tabCount} aria-label={`${containerChanged} changed`}>{containerChanged}</span>}
              <span aria-hidden style={{ fontSize: 9, color: colors.faint }}>{containerOpen ? '▴' : '▾'}</span>
            </button>
          </div>
          {!remote && chosenAttach?.value === 'dev-container' && (
            <div style={{ ...styles.warning, marginTop: 8, marginBottom: 0 }}>
              <span aria-hidden>⚠️</span>
              <span>Dev Containers forwards this computer's {forwardsText(chosenAttach.forwards)} into the container.</span>
            </div>
          )}
          {containerOpen && (
            <div id={containerId} role="region" aria-label="Container" style={styles.fold}>
              <div style={styles.grid2}>
                {!remote && <Field label="Extensions (-w ext=)">
                  {(id) => <BuiltInList
                    id={id}
                    fixed={[...new Set([...builtinExtensions(config?.defaults, chosenAgents, chosenIdeKey), ...addedOnly(config?.extensions || [])])]}
                    fixedTitle="Installed in every session (built in, or from the config)"
                    removable={(config?.defaults.removable_extensions || []).filter((x) => !leftOut(config?.extensions || []).includes(x))}
                    leftOutElsewhere={leftOut(config?.extensions || [])}
                    list={extensions}
                    onChange={setExtensions}
                    placeholder="publisher.name"
                    pattern={EXTENSION_ID}
                    hint="publisher.name"
                  />}
                </Field>}
                <Field label="Tools in the image (-w tool=)">
                  {(id) => <BuiltInList
                    id={id}
                    fixed={[...(config?.defaults.builtin_tools || ['aws-cli', 'terraform', 'git']), ...addedOnly(config?.tools || [])]}
                    fixedTitle="In every image (built in, or from the config)"
                    removable={(config?.defaults.removable_tools || []).filter((x) => !leftOut(config?.tools || []).includes(x))}
                    leftOutElsewhere={leftOut(config?.tools || [])}
                    list={tools}
                    onChange={setTools}
                    placeholder="Ubuntu package, e.g. jq"
                    pattern={PACKAGE_NAME}
                    hint="an Ubuntu package name"
                  />}
                </Field>
              </div>
              <div style={styles.gridSelects}>
                {!remote && (
                  <Opt label="Agent CLI" flag="-s agent_cli="
                    hint={chosenAgents.length === 0 ? 'No agent of Cactus: no CLI to add.' : undefined}>
                    {(id) => <DefaultSelect id={id} value={fieldSettings.agent_cli || ''} onChange={(v) => setField('agent_cli', v)}
                      configValue={String(config?.agent_cli ?? false)} options={ON_OFF} />}
                  </Opt>
                )}
                <Opt label="Lock installs" flag="-s lock_installs=">
                  {(id) => <DefaultSelect id={id} value={fieldSettings.lock_installs || ''} onChange={(v) => setField('lock_installs', v)}
                    configValue={String(config?.lock_installs ?? false)} options={ON_OFF} />}
                </Opt>
                <Opt label="Limit agent tools" flag="-s allowed_tools=">
                  {(id) => <DefaultSelect id={id} value={sessionTools === undefined ? '' : sessionTools === null ? 'all' : 'list'}
                    onChange={(v) => setToolList(v === '' ? configTools : v === 'all' ? null : (configTools ?? STARTER_TOOLS))}
                    configValue={configTools === null ? 'all' : 'list'}
                    options={[{ value: 'all', label: 'Every tool' }, { value: 'list', label: 'Only these' }]} />}
                </Opt>
                {!remote && (
                  <Field label="Editor window">
                    <label style={{ ...s.row, gap: 8, cursor: 'pointer', minHeight: 36, fontSize: 13 }}>
                      <input type="checkbox" checked={!launchIde} onChange={(e) => setLaunchIde(!e.target.checked)} />
                      <span>Do not open the editor (<code style={{ ...s.mono, whiteSpace: 'nowrap' }}>--ide none</code>)</span>
                    </label>
                  </Field>
                )}
              </div>
              <Field label="Read-only folders (-s read_only_folders=)"
                hint={remote
                  ? 'Other repositories or docs the agent may read, at /read-only/<name>: a copy goes with the folder (its .gitignore applied, what looks like a secret left out) and never comes back.'
                  : 'Other repositories or docs the agent may read, at /read-only/<name>; never your home or its ~/.aws, ~/.ssh.'}>
                {(id) => <ListEditor id={id} fixed={configFolders} fixedTitle="From the config"
                  value={(toolList(fieldSettings.read_only_folders) ?? []).filter((f) => !configFolders.includes(f))}
                  // `-s` replaces the config's list: the config's go first, then this session's.
                  onChange={(v) => setField('read_only_folders', v.length ? JSON.stringify([...configFolders, ...v]) : undefined)}
                  placeholder="/home/me/work/shared-lib" pattern={FOLDER_PATH} hint="a folder path" split={false} />}
              </Field>
              {toolsShown !== null && (
                <Field label="Allowed tools">
                  {(id) => <ListEditor id={id} fixed={mcpOnlyOn ? [AWS_MCP_TOOLS] : []} fixedTitle="Always included with mcp_only"
                    value={toolsShown.filter((t) => !mcpOnlyOn || t !== AWS_MCP_TOOLS)} onChange={(v) => setToolList(v)}
                    placeholder="Read, Bash, mcp__github__*" emptyLabel="none: every tool call is refused" pattern={TOOL_NAME} hint="a tool name or glob" />}
                </Field>
              )}
            </div>
          )}
        </div>}

        {remote && modelFields}

        <Field label="AWS profiles"
          hint={noAws ? (config?.auth.mode === 'bedrock' ? "~/.aws holds only the agent's own Bedrock profile." : undefined)
            : entries.length === 0 ? `None picked: the config's (${configProfiles}).` : undefined}>
          <div style={{ ...s.row, flexWrap: 'wrap', gap: 16, marginBottom: noAws ? 0 : 8 }}>
            {!live && <label style={{ ...s.row, gap: 6, cursor: 'pointer', fontSize: 13 }}>
              <input type="checkbox" checked={noAws} onChange={(e) => setNoAws(e.target.checked)} />
              <span>No AWS access</span>
            </label>}
            {!noAws && entries.length > 0 && (
              <label style={{ ...s.row, gap: 6, cursor: 'pointer', fontSize: 13 }}>
                <input type="checkbox" checked={profileDetails} onChange={(e) => setProfileDetails(e.target.checked)} />
                <span>Credentials, ceiling and inline policy per profile</span>
              </label>
            )}
          </div>
          {!noAws && (
            <ProfilePicker hostProfiles={hostProfiles} entries={entries} onChange={setEntries} config={config} showAdvanced={profileDetails}
              shared={shared} measures={measures} measuring={measuring} />
          )}
          {!noAws && savedHere.length > 0 && (
            <div role="note" style={{ ...styles.warning, marginTop: 8, marginBottom: 0 }}>
              <span aria-hidden>⚠️</span>
              <span>
                Saved for this workspace with <b>Always</b>, and given to {live ? 'this session' : 'the session'} on top of its policy,
                a narrower one too: {savedHere.map((g) => `${g.profile} (${g.statements.length} statement${g.statements.length > 1 ? 's' : ''})`).join(', ')}.{' '}
                <a href="#/permissions/workspace" style={{ color: colors.primary }}>Review or remove them</a>.
              </span>
            </div>
          )}
        </Field>

        {remote && (
          <Field label="Task" hint={chosenTemplate?.task ? "Empty: the template's task." : undefined}>
            {(id) => (
              <textarea id={id} rows={2} style={{ ...s.input, minHeight: 56, resize: 'vertical' }} value={task}
                placeholder={chosenTemplate?.task || 'Fix the failing tests in api/, then sum up what you changed in NOTES.md'}
                onChange={(e) => setTask(e.target.value)} />
            )}
          </Field>
        )}
        {remote && !plan && (
          <div style={{ ...styles.note, marginBottom: 14 }}>
            Nothing leaves this computer before you see what is sent: the button below checks first, then starts.
          </div>
        )}
        {remote && plan && (
          <div ref={planRef} style={{ ...styles.note, marginTop: -6, marginBottom: 14 }}>
            {plan.lines.map((line) => <div key={line}>{line}</div>)}
            <div style={{ marginTop: 6 }}>
              {onNewFolder ? 'The folder:' : plan.git ? 'The folder as it is now, uncommitted changes included, through a shadow repository (your repository is not touched):'
                : 'Not a git repository: cactus keeps a shadow repository for it, and the folder gets no .git:'}
            </div>
            {plan.folder.map((line) => <div key={line}>• {line}</div>)}
          </div>
        )}
      </div>

      <section aria-labelledby="launch-options-title" style={styles.launch}>
        <div style={styles.launchHeader}>
          <h4 id="launch-options-title" style={{ ...s.h4, margin: 0, fontSize: 14 }}>Options</h4>
          <span style={changedTotal ? styles.countOn : styles.countOff}>{changedTotal ? `${changedTotal} changed` : 'All from the config'}</span>
          {changedTotal > 0 && !live && <Button kind="link" small onClick={resetAll}>Reset all</Button>}
        </div>
        <div role="tablist" aria-label="Options" className="launch-tabs" style={styles.tabList}>
          {shownTabs.map((t) => {
            const on = t.id === tab;
            return (
              <button key={t.id} ref={(el) => { tabRefs.current[t.id] = el; }} type="button" role="tab" id={`launch-tab-${t.id}`}
                aria-selected={on} aria-controls="launch-panel" tabIndex={on ? 0 : -1}
                onClick={() => setTab(t.id)} onKeyDown={onTabKey} className="launch-tab"
                style={{ ...styles.tab, ...(on ? styles.tabOn : {}) }}>
                {t.label}
                {changed[t.id] > 0 && <span style={styles.tabCount} aria-label={`${changed[t.id]} changed`}>{changed[t.id]}</span>}
              </button>
            );
          })}
        </div>

        <div role="tabpanel" id="launch-panel" aria-labelledby={`launch-tab-${tab}`} style={styles.panel}>
          {tab === 'aws' && noAws && (
            <div style={{ ...styles.note, marginBottom: 12 }}>
              No AWS access: the session gets no profile, so its region, requests, guards and ceiling do not apply.
            </div>
          )}
          {tab === 'aws' && !noAws && <>
            <div style={{ ...styles.note, marginBottom: 12 }}>
              {everyOnRole
                ? 'The agent works as the cactus role: its own policy is the ceiling, the session policy and the guards narrow it.'
                : `The agent gets your own permissions, scoped down${someOnRole ? ' (or works as a cactus role)' : ''}: ${ceilingSet ? 'the ceiling' : 'what you can do'} is the most it gets, the session policy and the guards narrow it.`}
            </div>
            {scopeNames.length > 1 && (
              <>
                <div role="radiogroup" aria-label="Whose guards are shown" style={styles.scopeBar}>
                  <span style={styles.scopeLabel}>Guards for</span>
                  {['', ...scopeNames].map((name) => {
                    const on = name === scope;
                    const off = !name && allScopeOff;
                    return (
                      <button key={name || '(all)'} type="button" role="radio" aria-checked={on} onClick={() => setGuardScope(name)}
                        disabled={off} style={{ ...styles.scopeChip, ...(on ? styles.scopeChipOn : {}), ...(off ? styles.scopeChipOff : {}) }}
                        title={off ? 'Every picked profile has all its guards of its own: none takes all profiles\' levels'
                          : !name ? 'The levels of every profile without its own'
                          : withOwnGuards.has(name) ? `${name} has guards of its own`
                            : `${name} has all profiles' levels: change one to give it its own`}>
                        {name || 'All profiles'}
                        {name && withOwnGuards.has(name) && <span aria-label="(its own guards)" style={styles.scopeDot} />}
                      </button>
                    );
                  })}
                </div>
                {!scope && (withOwnGuards.size > 0 || !allTaken.escalation_guard || !allTaken.destructive_guard || !allTaken.exfiltration_guard) && (
                  <div style={{ ...s.hint, margin: '-6px 0 10px' }}>
                    {withOwnGuards.size > 0 && <>Every profile&apos;s but {[...withOwnGuards].join(', ')}, which {withOwnGuards.size > 1 ? 'have' : 'has'} guards of its own. </>}
                    {(!allTaken.escalation_guard || !allTaken.destructive_guard || !allTaken.exfiltration_guard)
                      && 'A guard every picked profile sets for itself is greyed out here: it would apply to none.'}
                  </div>
                )}
                {allScopeOff && (
                  <div style={{ ...s.hint, margin: '-6px 0 10px' }}>
                    Every picked profile has all its guards of its own: <b>All profiles</b> has none left to set.
                  </div>
                )}
              </>
            )}
            {scope && (() => {
              const inherited = inheritedGuards(scope);
              const own = profileGuards[scope] || {};
              const tag = (key: keyof ProfileGuards) => (configGuardsFor(scope, config)[key] ? 'config default' : 'level of all profiles');
              return (
                <div ref={guardRef} style={styles.target}>
                  <Field label={`Escalation guard of ${scope}`}>
                    <EscalationSlider value={own.escalation_guard ?? null} onChange={(v) => setOwnGuard(scope, 'escalation_guard', v)}
                      levels={config?.defaults.escalation_levels || SESSION_LEVELS}
                      defaultLevel={inherited.escalation_guard} defaultTag={tag('escalation_guard')} />
                  </Field>
                  <div style={styles.gridSelects}>
                    <Opt label="Deletion guard" flag="-s profile_guards=">
                      {(id) => <DefaultSelect id={id} value={own.destructive_guard || ''} defaultTag={tag('destructive_guard')}
                        onChange={(v) => setOwnGuard(scope, 'destructive_guard', v)}
                        configValue={inherited.destructive_guard} options={DESTRUCTIVE_OPTIONS} />}
                    </Opt>
                    <Opt label="Exfiltration guard" flag="-s profile_guards=" hint={exfiltrationHint(own.exfiltration_guard || inherited.exfiltration_guard)}>
                      {(id) => <DefaultSelect id={id} value={own.exfiltration_guard || ''} defaultTag={tag('exfiltration_guard')}
                        onChange={(v) => setOwnGuard(scope, 'exfiltration_guard', v)} configValue={inherited.exfiltration_guard}
                        options={(config?.defaults.exfiltration_levels || ['off', 'org', 'account']).map((l) => ({ value: l, label: EXFILTRATION_LABELS[l] ?? l }))} />}
                    </Opt>
                  </div>
                  <div style={{ ...s.hint, marginBottom: 8 }}>
                    Only for {scope}. Its other options, and the guards of the profiles with none of their own, are under <b>All profiles</b>.{' '}
                    {withOwnGuards.has(scope) && (
                      <Button kind="link" small onClick={() => setProfileGuards(({ [scope]: _dropped, ...rest }) => rest)}>
                        Give it all profiles&apos; levels again
                      </Button>
                    )}
                  </div>
                </div>
              );
            })()}
            {!scope && <>
            <div ref={guardRef} className={attention ? 'attention' : undefined} style={styles.target}>
            <Field label="Escalation guard (-g)">
              {escalating.length > 0 && !noAws && (
                <div style={styles.warning}>
                  <span aria-hidden style={{ fontSize: 15 }}>⚠️</span>
                  <span>
                    <b>{escalating.join(', ')}</b> {escalating.length > 1 ? 'have' : 'has'} a policy that can rewrite IAM
                    (roles, policies, <span style={s.mono}>iam:PassRole</span>):{' '}
                    {guardHolds
                      ? <>the guard is at <b>{guardAtStart}</b>. Its denies apply to an unrestricted session too: only they stop it.</>
                      : <>the guard is <b>{guardAtStart}</b>, as you chose, so nothing stops the session from giving itself
                        more permissions (within yours). Medium or high stops it.</>}
                  </span>
                </div>
              )}
              <EscalationSlider
                value={escalation}
                onChange={setEscalation}
                levels={config?.defaults.escalation_levels || SESSION_LEVELS}
                defaultLevel={config?.escalation_guard.level || 'off'}
                disabled={!allTaken.escalation_guard}
              />
            </Field>
            </div>
            <div style={styles.gridSelects}>
              {!live && <Opt label="Permission requests" flag="-a">
                {(id) => (
                  <DefaultSelect id={id} value={askAccess} onChange={(v) => setAskAccess(v as '' | 'true' | 'false')}
                    configValue={config ? String(config.ask_access) : 'true'} options={ON_OFF} />
                )}
              </Opt>}
              {!live && <Opt label="AWS through MCP only" flag="-s mcp_only=">
                {(id) => <DefaultSelect id={id} value={mcpOnlyAvailable ? fieldSettings.mcp_only || '' : ''}
                  onChange={(v) => setField('mcp_only', v)} disabled={!mcpOnlyAvailable}
                  configValue={String(config?.mcp_only ?? false)} options={ON_OFF} />}
              </Opt>}
              <Opt label="Deletion guard" flag="-s destructive_guard=">
                {(id) => <DefaultSelect id={id} value={fieldSettings.destructive_guard || ''}
                  onChange={(v) => setField('destructive_guard', v)} disabled={!allTaken.destructive_guard}
                  configValue={config?.destructive_guard ?? 'off'}
                  options={DESTRUCTIVE_OPTIONS} />}
              </Opt>
              {destructiveOwn && (
                <Opt label="Tag at creation (EC2, ELB, EFS, VPC Lattice)" flag="-s destructive_tag=">
                  {(id) => <>
                    <input id={id} style={{ ...s.input, ...s.mono }}
                      placeholder={`${config?.destructive_tag || 'workspace=workspace-<workspace>'} (config default)`}
                      value={fieldSettings.destructive_tag ?? ''} onChange={(e) => setField('destructive_tag', e.target.value || undefined)}
                      aria-invalid={Boolean(destructiveTagProblem)} />
                    {destructiveTagProblem && <div style={{ ...s.hint, color: colors.danger }}>{destructiveTagProblem}</div>}
                  </>}
                </Opt>
              )}
              {remote && (
                <Opt label="Renew from the phone" flag="-s remote.mobile_signin="
                  hint="A sign-in on the phone renews the credentials; needs the companion paired (Mobile).">
                  {(id) => <DefaultSelect id={id} value={fieldSettings['remote.mobile_signin'] || ''}
                    onChange={(v) => setField('remote.mobile_signin', v)}
                    configValue={String(config?.remote?.mobile_signin ?? false)} options={ON_OFF} />}
                </Opt>
              )}
            </div>
            <div role="group" aria-labelledby="all-profiles-title" style={styles.allProfiles}>
              <button type="button" id="all-profiles-title" aria-expanded={allOpen} onClick={() => setAllOpen((o) => !o)} style={styles.foldButton}>
                <span aria-hidden style={{ fontSize: 9, color: colors.faint }}>{allOpen ? '▾' : '▸'}</span>
                For all profiles{entries.length === 0 ? ` (the config's: ${configProfiles})` : ` (${entries.length} picked)`}
                {allChanged > 0 && <span style={styles.tabCount} aria-label={`${allChanged} changed`}>{allChanged}</span>}
              </button>
              {allOpen && <>
                <div style={{ ...s.hint, margin: '2px 0 10px' }}>
                  These apply to every profile of the session. What a profile's own row under <b>AWS profiles</b> chooses
                  takes precedence for that profile (as <code style={s.mono}>-p PROFILE:ROLE</code>, <code style={s.mono}>--policy-file PROFILE=PATH</code> do
                  on the command line), and a profile the file's <code style={s.mono}>roles:</code> names keeps its role.
                </div>
                <div style={styles.gridSelects}>
                  <Opt label="Region" flag="--region" hint="Where the credentials are issued and the agent's default region.">
                    {(id) => <input id={id} style={s.input} placeholder={config?.region ? `${config.region} (config default)` : "each profile's"}
                      value={region} onChange={(e) => setRegion(e.target.value)} />}
                  </Opt>
                  <Opt label="Session policy" flag="-p PROFILE=">
                    {(id) => <DefaultSelect id={id} value={entries.length ? allPolicy : ''} onChange={setAllPolicy} disabled={entries.length === 0}
                      title={entries.length ? 'Each picked profile without a session policy of its own gets this one'
                        : "Pick profiles above: the config's profiles keep the config's policies"}
                      configLabel="each profile's from the config"
                      options={(config?.defaults.common_policies || []).map((p) => ({ value: p.value, label: policyLabel(p, allOnRole), group: p.group }))} />}
                  </Opt>
                  <Opt label="Credentials" flag="-s role_name=">
                    {(id) => <>
                      <DefaultSelect id={id} value={allKind === 'role' && !roleSetting && config?.role_name ? '' : allKind}
                        configValue={config?.role_name ? 'role' : 'none'}
                        options={[{ value: 'none', label: 'Scoped (your credentials)' },
                          { value: 'role', label: config?.role_name ? `Role ${config.role_name}` : 'Role' }]}
                        onChange={(v) => {
                          setAllRoleChosen(v === 'role');
                          if (v === 'none') setAllOwn(false);
                          setField('role_name', v === 'none' ? 'none' : undefined);
                        }} />
                      {allOnRole && <>
                        <input style={{ ...s.input, ...s.mono, marginTop: 6 }} aria-label="Role name for every profile"
                          aria-invalid={Boolean(allRoleProblem)} disabled={allOwnOn && !allSourceOn}
                          title={allOwnOn && !allSourceOn ? 'The role_arn each profile itself switches to: no name here' : undefined}
                          value={allOwnOn && !allSourceOn ? '' : roleSetting && roleSetting !== 'none' ? roleSetting : ''}
                          placeholder={allOwnOn ? (allSourceOn ? 'OrganizationAccountAccessRole' : 'role_arn')
                            : config?.role_name ? `${config.role_name} (config default)` : `${DEFAULT_ROLE_NAME} (template default)`}
                          onChange={(e) => { setAllRoleChosen(true); setField('role_name', e.target.value.trim() || undefined); }} />
                        <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 6 }}>
                          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 12.5, whiteSpace: 'nowrap' }}
                            title="Not a cactus role: the role_arn each profile itself switches to (-n), or, with a profile after @, the role named above assumed from that profile">
                            <input type="checkbox" checked={allOwnOn} onChange={(e) => { setAllOwn(e.target.checked); setAllRoleChosen(true); }} />
                            Profile role <span style={styles.flag}>/n</span>
                          </label>
                          {allOwnOn && (
                            <input style={{ ...s.input, ...s.mono, flex: '1 1 90px', width: 'auto', minWidth: 60 }}
                              aria-label="Profile that assumes the role for every profile" value={entries.length ? allSource : ''}
                              disabled={entries.length === 0}
                              placeholder="@ profile"
                              title={entries.length ? 'Optional: the profile that assumes the role named above in each picked profile\'s account (/n@PROFILE)'
                                : 'Pick profiles above: with the config\'s profiles each one switches to its own role_arn (-n)'}
                              onChange={(e) => setAllSource(e.target.value)} />
                          )}
                        </div>
                        {allRoleProblem && <div style={{ ...s.hint, color: colors.danger }}>{allRoleProblem}</div>}
                      </>}
                    </>}
                  </Opt>
                  <Opt label="Ceiling" flag="-s ceiling=">
                    {(id) => <CeilingSelect id={id} value={fieldSettings.ceiling ?? ''} onRole={allOnRole}
                      onChange={(v) => setField('ceiling', v || undefined)}
                      policies={config?.defaults.common_policies || []} saved={savedPolicies}
                      configValue={typeof config?.ceiling === 'object' && config.ceiling ? null : config?.ceiling || 'none'}
                      configLabel={typeof config?.ceiling === 'object' && config.ceiling ? 'per profile' : undefined} />}
                  </Opt>
                  <Opt label="Inline policy" flag="--policy-file">
                    {(id) => <InlinePolicyInput id={id} value={globalPolicyFile} onChange={setGlobalPolicyFile} title="Inline policy for every profile" />}
                  </Opt>
                </div>
              </>}
            </div>
            </>}
          </>}

          {tab === 'network' && live && !allowlistOn && (
            <div style={{ ...styles.note, marginBottom: 12 }}>
              This session&apos;s network is open: there is no allowlist to change. The network itself (open or
              allowlist) changes only at a start.
            </div>
          )}
          {tab === 'network' && <>
            <div style={styles.gridSelects}>
              {/* The container's network is set when it starts: not offered on a running session. */}
              {!live && <Opt label="Network" flag="--egress">
                {(id) => (
                  <DefaultSelect id={id} value={egress} onChange={(v) => setEgress(v as EgressMode | '')} configValue={config?.egress?.mode || 'open'}
                    options={[{ value: 'open', label: 'Open' }, { value: 'allowlist', label: 'Allowlist' }]} />
                )}
              </Opt>}
              {allowlistOn && (
                <Opt label="Package registries" flag="--egress packages=">
                  {(id) => (
                    <DefaultSelect id={id} value={egressPackages} onChange={(v) => setEgressPackages(v as '' | 'true' | 'false')}
                      configValue={config?.egress?.packages === false ? 'false' : 'true'} options={ON_OFF} />
                  )}
                </Opt>
              )}
              <Opt label="Exfiltration guard" flag="--egress exfiltration="
                hint={noAws ? 'A deny on the AWS profiles: none without AWS.'
                  : !allTaken.exfiltration_guard ? 'Every picked profile has its own (AWS › Guards for): this level would apply to none.'
                  : exfiltrationHint(exfiltrationLevel)}>
                {(id) => (
                  <DefaultSelect id={id} value={noAws ? '' : exfiltration} disabled={noAws || !allTaken.exfiltration_guard}
                    onChange={(v) => setExfiltration(v as '' | ExfiltrationGuard)}
                    configValue={configExfiltration}
                    options={(config?.defaults.exfiltration_levels || ['off', 'org', 'account']).map((l) => ({ value: l, label: EXFILTRATION_LABELS[l] ?? l }))} />
                )}
              </Opt>
              {!live && <Opt label="Confine the analysis sandbox" flag="--egress analysis=">
                {(id) => <DefaultSelect id={id} value={fieldSettings['egress.analysis'] || ''} onChange={(v) => setField('egress.analysis', v)}
                  configValue={String(config?.egress?.analysis ?? false)} options={ON_OFF} />}
              </Opt>}
            </div>
            {allowlistOn && (
              <div style={styles.grid2}>
                <Field label="Allowed hosts (--egress allow=)">
                  {(id) => <ListEditor
                    id={id}
                    fixed={[...new Set([...egressBuiltin, ...(config?.egress?.allow || [])])]}
                    takeBack={egressBuiltin}
                    struck={(h) => deniedBy(h, [...(config?.egress?.deny || []), ...egressDeny])}
                    onTakeBack={(h) => setEgressDeny((d) => (d.includes(h) ? d : [...d, h]))}
                    restorable={(h) => !deniedBy(h, config?.egress?.deny || [])}
                    onRestore={(h) => setEgressDeny((d) => d.filter((x) => !deniedBy(h, [x])))}
                    fixedTitle="Reachable in this session: built in for the agents and the editor chosen, or from the config"
                    foldAfter={8}
                    value={egressAllow}
                    onChange={setEgressAllow}
                    placeholder="registry.example.com or *.example.com"
                    pattern={EGRESS_HOST}
                    hint="a host name or *.domain"
                  />}
                </Field>
                <Field label="Denied hosts (--egress deny=)">
                  {(id) => <ListEditor
                    id={id}
                    fixed={[...new Set([...builtinDenied, ...(config?.egress?.deny || []).filter(shownInDeny)])]}
                    fixedTitle="Built in (instances, load balancers, API Gateway, AppSync endpoints), or from the config"
                    foldAfter={8}
                    takeBack={builtinDenied}
                    takeBackTitle={LIFT_TITLE}
                    struck={(d) => [...(config?.egress?.undeny || []), ...egressUndeny].includes(d)}
                    struckTitle={LIFTED_TITLE}
                    onTakeBack={(d) => setEgressUndeny((u) => (u.includes(d) ? u : [...u, d]))}
                    restorable={(d) => !(config?.egress?.undeny || []).includes(d)}
                    onRestore={(d) => setEgressUndeny((u) => u.filter((x) => x !== d))}
                    value={egressDeny.filter(shownInDeny)}
                    onChange={(v) => setEgressDeny([...new Set([...egressDeny.filter((h) => !shownInDeny(h)), ...v])])}
                    placeholder="marketplace.visualstudio.com"
                    pattern={EGRESS_HOST}
                    hint="a host name or *.domain"
                  />}
                </Field>
              </div>
            )}
          </>}

          {tab === 'git' && <>
            <div style={styles.gridSelects}>
              {/* The container's folder is set when it starts: not offered on a running session. */}
              {/* A remote session gets the folder's files, or with git_history its branch too; no clone mode there. */}
              {!live && remote && <Opt label="Git history" flag="-s remote.git_history="
                hint={(fieldSettings['remote.git_history'] || String(Boolean(config?.remote?.git_history))) === 'true'
                  ? "The folder's current branch goes with its history; the agent's commits come back onto it."
                  : 'Files only, uncommitted changes included: the work comes back uncommitted.'}>
                {(id) => <DefaultSelect id={id} value={fieldSettings['remote.git_history'] || ''}
                  onChange={(v) => setField('remote.git_history', v)} configValue={String(Boolean(config?.remote?.git_history))}
                  options={[{ value: 'false', label: 'Files only' }, { value: 'true', label: "The branch's history too" }]} />}
              </Opt>}
              {!live && !remote && <Opt label="Where the agent works" flag="--git clone=">
                {(id) => <DefaultSelect id={id} value={gitClone} onChange={(v) => setGitClone(v as '' | 'true' | 'false')}
                  configValue={String(Boolean(config?.git?.clone))}
                  options={[{ value: 'false', label: 'In the workspace' }, { value: 'true', label: 'On a copy (clone mode)' }]} />}
              </Opt>}
              <Opt label="Identity" flag="--git identity=">
                {(id) => <DefaultSelect id={id} value={gitIdentity} onChange={(v) => setGitIdentity(v as '' | 'host' | 'none' | 'set')}
                  configValue={config?.git?.identity === 'set' ? null : config?.git?.identity || 'host'} configLabel={configIdentity}
                  options={[{ value: 'host', label: 'host' }, { value: 'none', label: 'none' }, { value: 'set', label: 'set: name and email' }]} />}
              </Opt>
              {gitIdentity === 'set' && <>
                <Opt label="Git user name">
                  {(id) => <input id={id} style={s.input} placeholder="Name" value={gitName} onChange={(e) => setGitName(e.target.value)} />}
                </Opt>
                <Opt label="Git user email">
                  {(id) => <input id={id} style={{ ...s.input, ...s.mono }} placeholder="name@example.com" value={gitEmail} onChange={(e) => setGitEmail(e.target.value)} />}
                </Opt>
              </>}
            </div>
            <div style={styles.grid2}>
              {cloneOn && (
                <Field label="Branches it may have pushed back (--git push_branches=)"
                  hint={gitPushBranches.length ? `Replace the config's (${configBranches.join(', ')}).` : undefined}>
                  {(id) => <ListEditor id={id} fixed={gitPushBranches.length ? [] : configBranches} fixedTitle="From the config: what applies unless you add branches here"
                    value={gitPushBranches} onChange={setGitPushBranches} placeholder="fix/*" pattern={BRANCH_GLOB} hint="a branch name or glob" />}
                </Field>
              )}
              <Field label="Config carried over (--git host_config=)">
                {(id) => <ListEditor
                  id={id}
                  fixed={config?.git?.host_config || []}
                  fixedTitle="From the config"
                  value={gitHostConfig}
                  onChange={setGitHostConfig}
                  placeholder="pull.rebase"
                  pattern={GIT_CONFIG_KEY}
                  hint="a git config key, section.name"
                />}
              </Field>
            </div>
            <Field label="Access (--git token=, ssh_key=)">
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 18px', fontSize: 13 }}>
                {tokenHosts.length === 0 && !config?.git?.ssh_key && <span style={s.muted}>None in the config.</span>}
                {tokenHosts.map((host) => (
                  <label key={host} style={{ ...s.row, gap: 6, cursor: 'pointer' }}>
                    <input type="checkbox" checked={chosenHosts.includes(host)} onChange={() => toggleToken(host)} />
                    <span>HTTPS token for <code style={s.mono}>{host}</code></span>
                  </label>
                ))}
                {config?.git?.ssh_key && !gitSshKeyFile && (
                  <label style={{ ...s.row, gap: 6, cursor: 'pointer' }} title="Whatever runs in the container can read it">
                    <input type="checkbox" checked={gitSshKey} onChange={(e) => setGitSshKey(e.target.checked)} />
                    <span>SSH key <code style={s.mono}>{config.git.ssh_key}</code></span>
                  </label>
                )}
              </div>
            </Field>
            <Field label="SSH key for this session (--git ssh_key=PATH)"
              hint="A private key on this computer for SSH remotes (git@host:...), in place of the config's. Anything in the container can read it: use a deploy or access key, never your personal key.">
              {(id) => <PathInput id={id} value={gitSshKeyFile} onChange={setGitSshKeyFile} mode="file"
                placeholder="~/.ssh/deploy_key (not the .pub)" title="Choose the private key" />}
            </Field>
            <Field label="Tokens for this session (git.credentials)" hint="The container can read them: use fine-grained tokens.">
              <GitCredentialsEditor value={gitTokens} onChange={setGitTokens} draft={gitTokenDraft} onDraft={setGitTokenDraft} />
            </Field>
          </>}

          {tab === 'scans' && <>
            <div style={{ ...styles.note, marginBottom: 12 }}>
              Kept for the whole session once it starts: live checks, request checks and the budget run with these
              until it stops, and the session records them. A report can still be made at any time, during the
              session or long after it, from <b>Analysis</b> or <code style={s.mono}>cactus scan</code>: it uses
              the level and model chosen here unless you pick others there.
            </div>
            <div style={styles.gridSelects}>
              <Opt label="Scan after, minutes" flag="--scan after=" hint="Also turns on the checks of permission requests.">

                {(id) => <input id={id} style={s.input} type="number" min={0} step={1} placeholder={`config: ${config?.analysis.auto_minutes || 'off'}`} value={reportAfter} onChange={(e) => setReportAfter(e.target.value)} />}
              </Opt>
              <Opt label="Live checks every, minutes" flag="--scan every=">
                {(id) => <input id={id} style={s.input} type="number" min={0} step={1} placeholder={`config: ${config?.analysis.monitor_minutes || 'off'}`} value={monitorEvery} onChange={(e) => setMonitorEvery(e.target.value)} />}
              </Opt>
              <Opt label="Level" flag="--scan level=">
                {(id) => <DefaultSelect id={id} value={fieldSettings['analysis.level'] || ''} onChange={(v) => setField('analysis.level', v)}
                  configValue={config?.analysis.level || 'critical'}
                  options={(config?.defaults.analysis_levels || ['critical', 'medium', 'low']).map((l) => ({ value: l, label: l }))} />}
              </Opt>
              <Opt label="Notify on danger" flag="--scan notify=">
                {(id) => <DefaultSelect id={id} value={fieldSettings['analysis.notify'] || ''} onChange={(v) => setField('analysis.notify', v)}
                  configValue={String(config?.analysis.notify ?? true)} options={ON_OFF} />}
              </Opt>
              <Opt label="CloudTrail events" flag="-s logging_account.athena.enabled="
                hint={noAws ? 'No AWS access: no CloudTrail events.' : logArchive ? `Athena reads the log archive with ${logArchive}.`
                  : 'Athena needs a log archive in this configuration: Analysis › Configure.'}>
                {(id) => <DefaultSelect id={id} value={logArchive && !noAws ? fieldSettings['logging_account.athena.enabled'] || '' : ''}
                  onChange={(v) => setField('logging_account.athena.enabled', v)} disabled={!logArchive || noAws}
                  configValue={String(Boolean(logArchive && config?.logging_account.athena.enabled))}
                  options={CLOUDTRAIL_SOURCES} />}
              </Opt>
              <Opt label="Model" flag="-s analysis.engine=" wide
                hint={chosenAgents.length === 0
                  ? `Analyses run on Claude, Codex or Nova only: ${ideLabel(chosenIdeKey)}'s own AI has no login on your computer for them.`
                  : undefined}>
                {(id) => <DefaultSelect id={id} value={fieldSettings['analysis.engine'] || ''} onChange={(v) => setField('analysis.engine', v)}
                  // Unset in the config, the engine the agents imply is still one of the options: listed once, as the default.
                  configValue={config?.analysis.engine_set ? config.analysis.engine_preference ?? config.analysis.engine
                    : config ? analysisEngineFor(config, chosenAgents) : null}
                  configLabel={ENGINE_LABELS[analysisEngineFor(config, chosenAgents)]}
                  options={(config?.defaults.analysis_engines || ['claude', 'codex', 'bedrock']).map((m) => ({ value: m, label: ENGINE_LABELS[m] }))} />}
              </Opt>
            </div>
            <div style={{ ...styles.note, marginTop: -4, marginBottom: 14 }}>
              {analysisOn ? 'They send' : 'When on, they send'} the session's chat and AWS activity to{' '}
              {analysisEngine === 'bedrock' ? 'Amazon Nova on Bedrock' : analysisEngine === 'codex' ? 'Codex, on its shared login' : 'Claude, on its shared login'}.
              {chosenAgents.length === 0 && analysisEngine === 'claude' && <> That needs a Claude login from an earlier session, or <code style={s.mono}>~/.cactus/analyzer-token</code>.</>}
              {chosenAgents.length === 0 && analysisEngine === 'codex' && <> That needs a Codex login from an earlier session.</>}
            </div>
            <div style={styles.gridSelects}>
              <Opt label="Token budget" flag="-b tokens="
                hint={chosenAgents.length === 0 ? `${ideLabel(chosenIdeKey)}'s own AI is not counted: nothing to budget.` : undefined}>
                {(id) => <input id={id} style={s.input} type="number" min={0} step={1000} placeholder={`config: ${config?.budget?.agent_tokens ?? 'none'}`} value={tokenBudget} onChange={(e) => setTokenBudget(e.target.value)} />}
              </Opt>
              <Opt label="AWS budget, USD" flag="-b aws=" hint={noAws ? 'No AWS access: nothing to spend.' : monitorOn ? undefined : 'Needs live checks.'}>
                {(id) => <input id={id} style={s.input} type="number" min={0} step={1} disabled={!monitorOn || noAws} placeholder={`config: ${config?.budget?.aws_usd ?? 'none'}`} value={noAws ? '' : awsBudget} onChange={(e) => setAwsBudget(e.target.value)} />}
              </Opt>
              <Opt label="Over budget" flag="-b enforce=" hint={enforce ? 'Stops the session, revokes AWS.' : undefined}>
                {(id) => <DefaultSelect id={id} value={fieldSettings['budget.enforce'] || ''} onChange={(v) => setField('budget.enforce', v)}
                  configValue={String(config?.budget?.enforce ?? false)}
                  options={[{ value: 'false', label: 'Alert' }, { value: 'true', label: 'Stop or revoke' }]} />}
              </Opt>
            </div>
            {monitorOn && !noAws && (minutes(awsBudget) ?? config?.budget?.aws_usd ?? 0) > 0 && (
              <div style={{ ...styles.note, marginBottom: 12 }}>AWS budget: {AWS_ESTIMATE_WARNING}</div>
            )}
          </>}

          {tab === 'more' && <>
            <div style={styles.grid2}>
              <Field label="Config file (-c)">
                {(id) => <PathInput id={id} value={configPath} onChange={setConfigPath} mode="file" placeholder={config?.config_path || '~/.cactus/cactus.yaml'} title="Choose the config file" />}
              </Field>
            </div>
            <Field label="Other config keys (-s KEY=VALUE)" hint="Any key of the config file, VALUE in YAML; KEY+=VALUE adds to a list.">
              {(id) => <ListEditor id={id} fixed={[]} value={otherSettings} onChange={setOtherSettings} split={false}
                placeholder="analysis.engine=bedrock" pattern={SETTING_ITEM} hint="KEY=VALUE or KEY+=VALUE" />}
            </Field>
          </>}
        </div>
      </section>

      {error && (
        <div role="alert" style={{ ...s.error, margin: '12px 22px 0' }}>
          {error}
          {FIXES.filter((f) => f.match.test(error)).map((f) => (
            <div key={f.key} style={{ ...s.row, flexWrap: 'wrap', gap: 8, marginTop: 8 }}>
              <Button small onClick={() => { setField(f.key, f.value); setError(null); }}>{f.label}</Button>
              <span style={{ fontSize: 12 }}>for this session only (<code style={s.mono}>-s {f.key}={f.value}</code>); the rest stays as you set it.</span>
            </div>
          ))}
        </div>
      )}

      <div style={styles.footer}>
        <details style={{ flex: '1 1 220px', minWidth: 0, ...(live ? { visibility: 'hidden' } : {}) }}>
          <summary style={styles.commandToggle}>Command</summary>
          <div style={{ ...s.row, alignItems: 'flex-start', marginTop: 6 }}>
            <pre style={styles.command}>{cliPreview}</pre>
            <Button small onClick={copyCommand} title="Copy the command">{copied ? 'Copied' : 'Copy'}</Button>
          </div>
        </details>
        <div style={{ ...s.row, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
          {onCancel && <Button onClick={onCancel} disabled={submitting}>Cancel</Button>}
          <Button kind="primary" type="submit" disabled={submitting || planning || checkingProfiles || !options.workspace || (scheduled && !when)}
            title={!options.workspace ? 'Choose the workspace first' : remote && !plan ? 'Shows what is sent; nothing leaves yet' : undefined}
            style={{ minHeight: 40, padding: '6px 22px' }}>
            {submitting ? (live ? 'Applying…' : scheduled ? 'Scheduling…' : 'Starting…') : planning || checkingProfiles ? 'Checking…' : remote && !plan ? 'Check what is sent' : startLabel}
          </Button>
        </div>
      </div>

      {confirmCreate && (
        <Modal title={confirmCreate.then === 'plan' ? 'Start on a new folder?' : 'Create the workspace directory?'}
          onClose={() => setConfirmCreate(null)} width={520}>
          <p style={{ fontSize: 14, marginBottom: 8 }}>
            <code style={{ ...s.mono, wordBreak: 'break-all' }}>{confirmCreate.path}</code> does not exist.
          </p>
          <p style={{ ...s.muted, marginBottom: 16 }}>
            {confirmCreate.then === 'plan' ? "Nothing of this computer's is sent: the folder is made here when the work comes back."
              : scheduled ? 'It will be created now, and the session starts on it at its time.'
                : 'It will be created, and the session starts on it.'}
          </p>
          <div style={{ ...s.row, justifyContent: 'flex-end' }}>
            <Button onClick={() => setConfirmCreate(null)} disabled={submitting || planning}>Cancel</Button>
            {confirmCreate.then === 'plan' ? (
              <Button kind="primary" onClick={() => checkPlan(true)} disabled={planning}>{planning ? 'Checking…' : 'New folder, check'}</Button>
            ) : (
              <Button kind="primary" onClick={() => launch(true)} disabled={submitting || checkingProfiles}>
                {submitting ? (scheduled ? 'Scheduling…' : 'Starting…') : scheduled ? 'Create and schedule' : 'Create and start'}
              </Button>
            )}
          </div>
        </Modal>
      )}
      {confirmProfiles && (() => {
        const found = confirmProfiles.found || [];
        // A profile with a level of its own in the config keeps it, as in the form's warning.
        const escalates = found.filter((m) => m.escalates.length > 0 && !configGuardsFor(m.profile, config).escalation_guard);
        const max = config?.defaults.inline_policy_max_chars || 2048;
        return (
          <Modal title="Start with the config's profiles?" onClose={() => setConfirmProfiles(null)} width={600}>
            <p style={{ fontSize: 14, marginBottom: 10 }}>
              No profile is picked: the session gets the configuration&apos;s, with their policies.
            </p>
            {found.map((m) => (
              <div key={m.profile} style={{ marginBottom: 10 }}>
                <div style={{ fontSize: 13.5 }}>
                  <b>{m.profile}</b>: {configPolicyFor(m.profile, config)}{m.role ? ' (on a role)' : ''}
                </div>
                <SizeMeter found={[m]} max={max} />
              </div>
            ))}
            {confirmProfiles.problem && (
              <div style={{ ...s.hint, color: colors.danger, marginBottom: 10 }}>
                The profiles could not be measured: {confirmProfiles.problem}. The start checks them again.
              </div>
            )}
            {escalates.length > 0 && (
              <div role="note" style={styles.warning}>
                <span aria-hidden>⚠️</span>
                <span>
                  {escalates.map((m) => `${m.profile} (${m.escalates.join(', ')})`).join('; ')}: {escalates.length > 1 ? 'their policies' : 'its policy'} can
                  rewrite IAM.{' '}
                  {escalation
                    ? <>The escalation guard stays at <b>{escalation}</b>, as you chose.</>
                    : guardAtStart === configGuardLevel
                      ? <>The escalation guard is at <b>{guardAtStart}</b>, as the configuration sets.</>
                      : <>The escalation guard is raised to <b>medium</b> on {escalates.length > 1 ? 'them' : 'it'} at start.</>}
                </span>
              </div>
            )}
            <div style={{ ...s.row, justifyContent: 'flex-end', marginTop: 12 }}>
              <Button onClick={() => setConfirmProfiles(null)} disabled={submitting}>Cancel</Button>
              <Button kind="primary" onClick={() => launch(confirmProfiles.create)}
                disabled={submitting || found.some((m) => m.error !== null)}
                title={found.some((m) => m.error !== null) ? 'A profile would not start as it is: see above' : undefined}>
                {submitting ? (scheduled ? 'Scheduling…' : 'Starting…') : scheduled ? 'Schedule' : 'Start'}
              </Button>
            </div>
          </Modal>
        );
      })()}
    </form>
  );
}

const styles: Record<string, CSSProperties> = {
  form: {
    backgroundColor: colors.surface,
    border: `1px solid ${colors.border}`,
    borderRadius: 14,
    marginBottom: 12,
    boxShadow: colors.shadow,
  },
  // In a side panel: the panel is the card.
  panelForm: { margin: '0 -22px' },
  header: { display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', padding: '18px 22px 6px' },
  essentials: { padding: '4px 22px 0' },
  // When it runs: the usage limit and Schedule on one line, the time below once Schedule is ticked.
  timing: { border: `1px solid ${colors.border}`, borderRadius: 10, padding: '10px 14px', marginBottom: 14, display: 'flex', flexDirection: 'column', gap: 10 },
  timingLine: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 16px' },
  timingItem: { display: 'flex', alignItems: 'center', gap: 8, fontSize: 14, fontWeight: 650, color: colors.text },
  scheduleOn: { borderColor: colors.primary, backgroundColor: colors.primaryBg },
  recent: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, marginTop: 8, fontSize: 12 },
  recentChip: {
    border: `1px solid ${colors.border}`, backgroundColor: colors.bg, color: colors.muted, borderRadius: 999,
    padding: '2px 10px', fontSize: 11.5, fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', cursor: 'pointer',
  },
  recentChipOn: { border: `1px solid ${colors.primaryRing}`, color: colors.primary, backgroundColor: colors.primaryBg },
  // The chips' line, with the container's fold at its end.
  chipLine: { display: 'flex', flexWrap: 'wrap', alignItems: 'stretch', gap: 6 },
  moreButton: {
    display: 'inline-flex', alignItems: 'center', gap: 6, minHeight: 42, padding: '5px 12px', borderRadius: 10,
    border: `1px solid ${colors.border}`, backgroundColor: colors.bg, color: colors.text, fontFamily: 'inherit',
    fontSize: 13, fontWeight: 600, cursor: 'pointer', whiteSpace: 'nowrap',
  },
  moreButtonOn: { border: `1px solid ${colors.primary}`, backgroundColor: colors.primaryBg },
  fold: { marginTop: 8, padding: '12px 14px 0', borderRadius: 10, border: `1px solid ${colors.border}`, backgroundColor: colors.bg },
  launch: { borderTop: `1px solid ${colors.border}` },
  launchHeader: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 10, padding: '12px 22px 8px' },
  countOn: { fontSize: 12, fontWeight: 650, padding: '1px 9px', borderRadius: 999, backgroundColor: colors.primaryBg, color: colors.primary },
  countOff: { fontSize: 12, color: colors.faint },
  tabList: {
    display: 'flex', gap: 2, overflowX: 'auto', padding: '0 18px', borderBottom: `1px solid ${colors.border}`,
  },
  tab: {
    display: 'inline-flex', alignItems: 'center', gap: 6, minHeight: 38, padding: '6px 10px', marginBottom: -1,
    border: 'none', borderBottom: '2px solid transparent', backgroundColor: 'transparent', color: colors.muted,
    fontFamily: 'inherit', fontSize: 13, fontWeight: 600, whiteSpace: 'nowrap', cursor: 'pointer',
  },
  tabOn: { color: colors.text, borderBottom: `2px solid ${colors.primary}` },
  tabCount: {
    minWidth: 18, height: 18, padding: '0 5px', borderRadius: 999, backgroundColor: colors.primary, color: colors.onPrimary,
    fontSize: 10.5, fontWeight: 700, display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
  },
  panel: { padding: '14px 22px 2px' },
  // A field the form scrolls to: its mark (.attention) needs a box of its own.
  target: { borderRadius: 10, margin: '0 -8px', padding: '0 8px' },
  // The guards' scope: a segmented row of All profiles and each picked profile.
  scopeBar: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, marginBottom: 12 },
  scopeLabel: { fontSize: 12.5, fontWeight: 600, color: colors.muted, marginRight: 2 },
  scopeChip: {
    display: 'inline-flex', alignItems: 'center', gap: 6, minHeight: 30, padding: '3px 11px', borderRadius: 999,
    border: `1px solid ${colors.border}`, backgroundColor: colors.bg, color: colors.text, fontFamily: 'inherit',
    fontSize: 12.5, fontWeight: 600, cursor: 'pointer', whiteSpace: 'nowrap',
  },
  scopeChipOn: { border: `1px solid ${colors.primary}`, backgroundColor: colors.primaryBg, color: colors.primary },
  scopeChipOff: { opacity: 0.45, cursor: 'not-allowed' },
  scopeDot: { width: 7, height: 7, borderRadius: '50%', backgroundColor: colors.primary, display: 'inline-block' },
  footer: {
    position: 'sticky', bottom: 0, zIndex: 3, display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 16px',
    padding: '12px 22px', backgroundColor: colors.surfaceRaised, borderTop: `1px solid ${colors.borderStrong}`,
    borderRadius: '0 0 14px 14px',
  },
  commandToggle: { cursor: 'pointer', fontSize: 12.5, fontWeight: 600, color: colors.muted, width: 'fit-content' },
  command: {
    ...s.pre, flex: 1, margin: 0, maxHeight: 96, overflow: 'auto', color: colors.muted, whiteSpace: 'pre-wrap', wordBreak: 'break-word',
  },
  // Lists side by side; selects and short inputs in narrow columns, as many as fit.
  grid2: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '0 16px' },
  gridSelects: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(200px, 1fr))', gap: '0 12px', alignItems: 'start' },
  optLabel: { ...s.label, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' },
  flag: { fontWeight: 500, color: colors.faint, fontSize: 12 },
  warning: {
    display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 13, lineHeight: 1.5, padding: '8px 10px', marginBottom: 10,
    borderRadius: 6, border: `1px solid ${LEVEL_COLORS.medium}`, backgroundColor: 'rgba(249, 115, 22, 0.08)',
  },
  note: { fontSize: 12, color: colors.muted, lineHeight: 1.5 },
  subhead: { fontSize: 12.5, fontWeight: 700, color: colors.muted, margin: '4px 0 8px', paddingTop: 10, borderTop: `1px solid ${colors.border}` },
  liveNote: { marginBottom: 12, padding: '8px 10px', borderRadius: 8, border: `1px solid ${colors.border}`, backgroundColor: colors.bg },
  // "For all profiles": last in the tab, folded.
  allProfiles: { marginTop: 6, paddingTop: 8, borderTop: `1px solid ${colors.border}` },
  foldButton: {
    display: 'inline-flex', alignItems: 'center', gap: 7, background: 'none', border: 'none', padding: '4px 0', cursor: 'pointer',
    fontSize: 12.5, fontWeight: 700, color: colors.muted, fontFamily: 'inherit',
  },
};

/**
 * A field of the options' grids: its label on one line (the flag it stands
 * for after it, faint, cut short when the column is narrow, whole in its
 * title), so the controls of a row line up. `wide` takes two columns.
 */
function Opt({ label, flag, hint, wide, children }: {
  label: string;
  flag?: string;
  hint?: string;
  wide?: boolean;
  children: (id: string) => ReactNode;
}) {
  const id = useId();
  return (
    <div style={{ ...s.field, minWidth: 0, ...(wide ? { gridColumn: 'span 2' } : {}) }}>
      <label htmlFor={id} title={flag ? `${label} (${flag})` : label} style={styles.optLabel}>
        {label}{flag && <>{' '}<span style={styles.flag}>({flag})</span></>}
      </label>
      {children(id)}
      {hint && <div style={s.hint}>{hint}</div>}
    </div>
  );
}

/** What a Dev Containers extension forwards, in words. */
function forwardsText(forwards: string[]): string {
  const words: Record<string, string> = { 'ssh-agent': 'SSH agent', git: 'git credentials', docker: 'Docker credentials' };
  const named = forwards.map((f) => words[f] || f);
  return named.length > 1 ? `${named.slice(0, -1).join(', ')} and ${named[named.length - 1]}` : named[0] || 'SSH agent';
}
