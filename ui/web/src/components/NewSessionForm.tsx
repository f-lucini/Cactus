/**
 * Start a session with the options `cactus start` takes:
 *
 *   workspace, -p PROFILE[:ROLE][=POLICY][/n[@SOURCE]] (repeatable, -p none), -r ROLE, -n, -a, -g,
 *   -b tokens=,aws=,enforce=, -w tool=,ext=, -s KEY=VALUE, -c, -y (create the directory), --agent, --ide, --attach,
 *   --egress MODE,allow=,deny=,undeny=,packages=,analysis=, --git token=,identity=,ssh_key=,host_config=,
 *   clone=,push_branches=, --scan after=,every=,level=,notify=, --policy-file [PROFILE=]PATH, --region, --no-ide.
 *
 * The form builds the same strings the CLI takes, so the backend applies the
 * CLI's own parsing and the equivalent command at the bottom is exact. A
 * workspace that does not exist is created only after a confirmation dialog.
 *
 * What most starts change comes first: the workspace, one line of chips for
 * what the page's bar holds (the agents, the editor, how it attaches, the
 * remote instance: ChipRow), which the panel opens with and can change for
 * this session, and the AWS profiles. Every other option is in a tab of
 * "Options", each tab counting what differs from the config. A policy that
 * can rewrite IAM raises the escalation guard and scrolls to it, so the
 * user sees it was raised.
 *
 * With `schedule` (Schedule › New) the session starts at a time instead,
 * from this computer's schedule (src/schedule.py), with a first instruction
 * for a local one too.
 *
 * The network and git settings are keys of the config file: they are sent
 * as fields, which the backend turns into the `--set KEY=VALUE` items they
 * stand for (so the file's own checks apply), and the command shows them as
 * the --egress and --git items that do the same. A few other keys a session
 * may change (SETTING_FIELDS) have a field too and are sent as `-s` items;
 * any other key goes in the More tab's list.
 * A token is a file on this machine: the form sends its path, never the token.
 */

import { useEffect, useMemo, useRef, useState, type CSSProperties, type FormEvent, type KeyboardEvent } from 'react';
import * as api from '../api';
import type { AwsProfile, ConfigResponse, EgressMode, EscalationLevel, GitCredential, OrgList, RemotePlan, StartSessionOptions } from '../types';
import type { ScheduleJob } from '../types';
import { Button, DefaultSelect, Field, Modal, colors, s } from '../ui';
import { ChipRow, type Chip } from './ChipRow';
import { WhenField } from './WhenPicker';
import { ATTACH_LABELS, chipSettings, type StartChips } from '../bars';
import { PathInput } from './PathPicker';
import { CUSTOM, ProfilePicker, parsePermission, type ProfileEntry } from './ProfilePicker';
import { EscalationSlider, LEVEL_COLORS } from './EscalationSlider';
import { BuiltInList, ListEditor } from './ListEditor';
import { GitCredentialsEditor } from './GitCredentialsEditor';
import { InlinePolicyInput } from './PolicyJsonModal';
import { agentList, cliCommand } from '../cli';
import { addedOnly, analysisEngineFor, AWS_ESTIMATE_WARNING, builtinEgressHosts, builtinExtensions, defaultAgents, deniedBy, leftOut, LIFT_TITLE, LIFTED_TITLE } from '../defaults';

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

// Keys of the config a session may change that have a field here, sent as `-s KEY=VALUE`.
const SETTING_FIELDS = ['budget.enforce', 'egress.analysis', 'analysis.level', 'analysis.notify', 'agent_cli', 'lock_installs'] as const;
type SettingField = typeof SETTING_FIELDS[number];
type SettingValues = Partial<Record<SettingField, string>>;

/** A start's `-s` items: the values of the keys with a field here (the last one wins, as in the CLI), and the others. */
function splitSettings(items: string[]): { fields: SettingValues; other: string[] } {
  const fields: SettingValues = {};
  const other: string[] = [];
  for (const item of items) {
    const m = /^\s*([a-z_.]+)\s*=(.*)$/s.exec(item);
    const key = m?.[1] as SettingField | undefined;
    if (m && key && (SETTING_FIELDS as readonly string[]).includes(key)) fields[key] = m[2].trim();
    else other.push(item);
  }
  return { fields, other };
}

/** A minutes field: empty is "from config". */
const minutes = (v: string): number | null => (v.trim() === '' ? null : Number(v));

type Tab = 'aws' | 'container' | 'network' | 'git' | 'scans' | 'more';
const TABS: { id: Tab; label: string }[] = [
  { id: 'aws', label: 'AWS' },
  { id: 'container', label: 'Container' },
  { id: 'network', label: 'Network' },
  { id: 'git', label: 'Git' },
  { id: 'scans', label: 'Scans and budget' },
  { id: 'more', label: 'More' },
];

const ON_OFF = [{ value: 'true', label: 'On' }, { value: 'false', label: 'Off' }];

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
  /** Start it at a time (Schedule › New): the job, once it is set. */
  schedule?: boolean;
  onScheduled?: (job: ScheduleJob, local?: string) => void;
}

export function NewSessionForm({ onStarted, onRemoteStarted, initialOptions, onCancel, submitLabel, where, chips, schedule, onScheduled }: NewSessionFormProps) {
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
  const [roleName, setRoleName] = useState('');
  const [noRole, setNoRole] = useState(initialOptions?.no_role === true);
  // --direct (discouraged): every profile's own credentials, with no role and no session policy.
  const [direct, setDirect] = useState(initialOptions?.direct === true);
  const [region, setRegion] = useState(initialOptions?.region || '');
  // '': the config's (sent as null, so the command says nothing about it).
  const [askAccess, setAskAccess] = useState<'' | 'true' | 'false'>(initialOptions?.ask_access == null ? '' : initialOptions.ask_access ? 'true' : 'false');
  const [escalation, setEscalation] = useState<EscalationLevel | null>(initialOptions?.escalation_guard || null);
  const [exfiltration, setExfiltration] = useState<'' | 'true' | 'false'>(initialOptions?.exfiltration_guard == null ? '' : initialOptions.exfiltration_guard ? 'true' : 'false');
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
  const [newFolder, setNewFolder] = useState(initialOptions?.new_folder || '');
  const [onNewFolder, setOnNewFolder] = useState(!!initialOptions?.new_folder);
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
  const [gitSshKey, setGitSshKey] = useState(initialOptions?.git_ssh_key !== false);
  const [gitClone, setGitClone] = useState<'' | 'true' | 'false'>(initialOptions?.git_clone == null ? '' : initialOptions.git_clone ? 'true' : 'false');
  const [gitPushBranches, setGitPushBranches] = useState<string[]>(initialOptions?.git_push_branches || []);
  const [fieldSettings, setFieldSettings] = useState<SettingValues>(initialSettings.fields);
  const [otherSettings, setOtherSettings] = useState<string[]>(initialSettings.other);
  const [globalPolicyFile, setGlobalPolicyFile] = useState('');
  const [configPath, setConfigPath] = useState(initialOptions?.config_path || '');
  const [profileDetails, setProfileDetails] = useState(false);
  const [tab, setTab] = useState<Tab>('aws');
  // The chips' choices (the page bar's, then this panel's): `-s` items.
  const [picked, setPicked] = useState<Record<string, string | string[]>>(chips?.picked ?? {});
  // Schedule › New: when it starts.
  const [when, setWhen] = useState('+1h');
  // A field the form points the user at (the escalation guard it raised): scrolled to and marked for a moment.
  const [attention, setAttention] = useState<'guard' | 'exfil' | null>(null);
  const guardRef = useRef<HTMLDivElement>(null);
  const exfilRef = useRef<HTMLDivElement>(null);

  // A missing workspace, confirmed before it is created: then the session starts, or the remote start is checked.
  const [confirmCreate, setConfirmCreate] = useState<{ path: string; then: 'start' | 'plan' } | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const setField = (key: SettingField, value: string) => setFieldSettings((f) => ({ ...f, [key]: value || undefined }));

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
      const roles = initialOptions.roles || [];
      const policyFiles = initialOptions.policy_files || [];

      for (const perm of initialOptions.permissions) {
        const { profile, role: named, policy, ownRole, source } = parsePermission(perm);
        // Check if this profile already exists
        const existing = newEntries.find((e) => e.name === profile);
        if (existing) {
          // Append policy to existing entry's custom
          if (policy && existing.policy === CUSTOM) {
            existing.custom = existing.custom ? `${existing.custom}, ${policy}` : policy;
          }
          existing.role = existing.role || named;
          existing.ownRole = existing.ownRole || ownRole;
          existing.source = existing.source || source;
        } else {
          // The inline file for this profile (its role is in -p PROFILE:ROLE)
          const role = named;
          const fileEntry = policyFiles.find((f) => f.startsWith(`${profile}=`));
          const inlineFile = fileEntry ? fileEntry.split('=', 2)[1] : '';

          newEntries.push({
            name: profile,
            pattern: false,
            policy: policy ? CUSTOM : '',
            custom: policy || '',
            inlineFile,
            role,
            ownRole,
            source,
          });
        }
      }

      // The role of every profile (-r)
      const globalRole = roles[0];
      if (globalRole) {
        setRoleName(globalRole);
      }

      // Handle global policy file (without profile=)
      const globalFile = policyFiles.find((f) => !f.includes('='));
      if (globalFile) {
        setGlobalPolicyFile(globalFile);
      }

      setEntries(newEntries);
      // A profile started with its own role or inline policy shows them.
      if (newEntries.some((e) => e.role || e.ownRole || e.inlineFile)) setProfileDetails(true);
    }
  }, [initialOptions]);

  const tokenHosts = useMemo(() => Array.from(new Set((config?.git?.credentials || []).map((c) => c.host))), [config]);

  const options = useMemo<StartSessionOptions>(() => {
    const permissions: string[] = [];
    const policyFiles: string[] = [];
    const roles: string[] = [];
    // Direct: the profiles alone, as --direct refuses a role or a policy next to it.
    const directOn = direct || Boolean(config?.direct?.includes('*'));
    for (const e of entries) {
      if (directOn) { permissions.push(e.name); continue; }
      const policies = e.policy === '' ? [] : e.policy === CUSTOM ? e.custom.split(',').map((x) => x.trim()).filter(Boolean) : [e.policy];
      const head = e.role.trim() ? `${e.name}:${e.role.trim()}` : e.name;
      // -n already gives every profile its own role: /n only to name a role or a source.
      const tail = e.ownRole && (!noRole || e.role.trim() || e.source) ? `/n${e.source ? `@${e.source}` : ''}` : '';
      if (policies.length === 0) permissions.push(`${head}${tail}`);
      for (const p of policies) permissions.push(`${head}=${p}${tail}`);
      if (e.inlineFile.trim()) policyFiles.push(`${e.name}=${e.inlineFile.trim()}`);
    }
    if (globalPolicyFile.trim() && !directOn) policyFiles.push(globalPolicyFile.trim());
    if (roleName.trim() && !noRole && !directOn) roles.unshift(roleName.trim());
    // The allowlist's hosts mean nothing to an open session: not sent then.
    const allowlist = (egress || config?.egress?.mode) === 'allowlist';
    return {
      // A new folder: where it comes back (remote.folders), named; the server makes nothing there until then.
      workspace: remote && onNewFolder ? `${(config?.remote?.folders || '~/cactus-remote').replace(/\/+$/, '')}/${newFolder.trim()}` : workspace.trim(),
      template: remote ? template || null : null,
      new_folder: remote && onNewFolder ? newFolder.trim() || null : null,
      permissions: noAws ? [] : permissions,
      no_aws: noAws,
      policy_files: noAws ? [] : policyFiles,
      roles,
      no_role: noRole && !noAws && !directOn ? true : null,
      direct: direct && !noAws ? true : null,
      region: region.trim() || null,
      ask_access: askAccess === '' ? null : askAccess === 'true',
      escalation_guard: escalation,
      exfiltration_guard: exfiltration === '' ? null : exfiltration === 'true',
      egress: egress || null,
      agent: agents.length === 0 ? null : agents.length === 1 ? agents[0] : agents,
      ide: ide || null,
      attach: (attach || null) as StartSessionOptions['attach'],
      extensions,
      tools,
      report_after: minutes(reportAfter),
      monitor_every: minutes(monitorEvery),
      token_budget: minutes(tokenBudget),
      aws_budget: minutes(awsBudget),
      launch_ide: remote ? false : launchIde,
      remote: remote || null,
      task: remote ? task.trim() || null : null,
      create_workspace: false,
      config_path: configPath.trim() || null,
      // '' asks for the main config alone; null would mean "the one in use".
      org: org ?? null,
      settings: [...(chips ? chipSettings(chips, picked) : []), ...otherSettings,
        ...SETTING_FIELDS.filter((k) => fieldSettings[k]).map((k) => `${k}=${fieldSettings[k]}`)],
      egress_allow: allowlist ? egressAllow : [],
      egress_deny: allowlist ? egressDeny : [],
      egress_undeny: allowlist ? egressUndeny : [],
      egress_packages: allowlist && egressPackages ? egressPackages === 'true' : null,
      git_identity: gitIdentity === '' ? null : gitIdentity === 'set' ? { name: gitName.trim(), email: gitEmail.trim() } : gitIdentity,
      git_host_config: gitHostConfig,
      // Only hosts the loaded config still has a token for: one kept from a
      // previous org or a recorded session has no checkbox to untick it, and
      // the server would refuse the start.
      git_credentials: config && gitCredentials ? gitCredentials.filter((h) => tokenHosts.includes(h)) : gitCredentials,
      git_tokens: gitTokens,
      git_ssh_key: config?.git?.ssh_key && !gitSshKey ? false : null,
      git_clone: gitClone === '' ? null : gitClone === 'true',
      git_push_branches: gitPushBranches,
    };
  }, [entries, noAws, noRole, direct, workspace, roleName, region, askAccess, escalation, exfiltration, egress, agents, ide, attach, extensions, tools, reportAfter, monitorEvery,
      tokenBudget, awsBudget, launchIde, remote, task, newFolder, onNewFolder, template, egressAllow, egressDeny, egressUndeny, egressPackages, gitIdentity, gitName, gitEmail, gitHostConfig, gitCredentials, gitTokens, gitSshKey,
      gitClone, gitPushBranches, fieldSettings, otherSettings, globalPolicyFile, configPath, org, config, tokenHosts, chips, picked]);

  // "Main config only" needs saying (--org '') only when Settings selects an organization; else it is the default.
  const cliPreview = useMemo(() => cliCommand({ ...options, org: options.org === '' && !orgs?.active ? null : options.org,
    new_folder: remote && onNewFolder ? (newFolder.trim() || '<folder>') : null },
    Boolean(confirmCreate)), [options, confirmCreate, orgs, remote, onNewFolder, newFolder]);
  // A plan is about one start: any change to it asks for a new one.
  useEffect(() => { setPlan(null); }, [options]);

  const chosenHosts = gitCredentials ?? tokenHosts;
  const toggleToken = (host: string) => {
    const next = chosenHosts.includes(host) ? chosenHosts.filter((h) => h !== host) : [...chosenHosts, host];
    // Every token ticked again is "the config's", so a later token in the config is included too.
    setGitCredentials(tokenHosts.every((h) => next.includes(h)) ? null : next);
  };
  const configIdentity = config?.git?.identity === 'set' ? `${config.git.name} <${config.git.email}>` : config?.git?.identity || 'host';

  // Profiles whose session policy lets them rewrite IAM (AdministratorAccess
  // and the like). At start, cactus checks the role too and raises the guard to
  // medium; the form says so first, so the choice is made before the container
  // runs, and a level set here is kept as it is.
  const escalating = useMemo(() => {
    const broad = new Set((config?.defaults.common_policies || []).filter((p) => p.escalates).map((p) => p.value));
    return entries
      .filter((e) => (e.policy === CUSTOM ? e.custom.split(/[\s,]+/).some((ref) => broad.has(ref)) : broad.has(e.policy)))
      .map((e) => e.name);
  }, [entries, config]);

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
    setAttention('guard');
    setEscalation((current) => current ?? 'medium');
  }, [escalating, noAws, guardNoticed]);

  useEffect(() => {
    if (!attention || tab !== 'aws') return;
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    (attention === 'guard' ? guardRef : exfilRef).current?.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'center' });
    const timer = window.setTimeout(() => setAttention(null), 2400);
    return () => window.clearTimeout(timer);
  }, [attention, tab]);

  const start = async (createWorkspace: boolean) => {
    setSubmitting(true);
    setError(null);
    try {
      if (schedule) {
        const scheduled = await api.scheduleStart(when, { ...options, create_workspace: createWorkspace, task: task.trim() || null });
        onScheduled?.(scheduled.job, scheduled.local);
        return;
      }
      const result = await api.startSession({ ...options, create_workspace: createWorkspace });
      if (result.remote_id) {
        onRemoteStarted?.(result.remote_id);
      } else {
        onStarted(result.session_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : schedule ? 'Failed to schedule the session' : 'Failed to start session');
    } finally {
      setSubmitting(false);
      setConfirmCreate(null);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!options.workspace) return;
    setError(null);
    if (options.new_folder) {  // nothing to look at here: the folder is made when the work comes back
      await start(false);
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
    await start(false);
  };

  const checkPlan = async (createWorkspace: boolean) => {
    setPlanning(true);
    setError(null);
    try {
      if (!createWorkspace && !options.new_folder) {
        const stat = await api.statPath(options.workspace);
        if (stat.exists && !stat.is_dir) throw new Error(`${stat.path} exists and is not a directory.`);
        if (!stat.exists) {
          setConfirmCreate({ path: stat.path, then: 'plan' });
          return;
        }
      }
      setPlan(await api.planRemote({ ...options, create_workspace: createWorkspace }));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to check the remote start');
    } finally {
      setPlanning(false);
      if (createWorkspace) setConfirmCreate(null);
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
  // Where this session's analyses run, as the server resolves it: bedrock when the config says so,
  // else the CLI of the agents ticked (the config's claude or codex only a preference among them).
  const analysisEngine = analysisEngineFor(config, chosenAgents);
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
  const allowlistOn = (egress || config?.egress?.mode) === 'allowlist';
  const exfiltrationOn = exfiltration ? exfiltration === 'true' : Boolean(config?.exfiltration_guard);
  const cloneOn = gitClone ? gitClone === 'true' : Boolean(config?.git?.clone);
  const configBranches = config?.git?.push_branches || ['agent/*'];

  // --direct, chosen here or by the config for every profile (`direct: true`).
  const directByConfig = Boolean(config?.direct?.includes('*'));
  const directAll = direct || directByConfig;

  // What each tab changes from the config: its count, and Reset all.
  const changed: Record<Tab, number> = {
    aws: [roleName.trim(), noRole, direct, region.trim(), askAccess, exfiltration, escalation, globalPolicyFile.trim()].filter(Boolean).length,
    container: [extensions.length, tools.length, !launchIde, fieldSettings.agent_cli, fieldSettings.lock_installs].filter(Boolean).length,
    network: [egress, egressAllow.length, egressDeny.length, egressUndeny.length, egressPackages, fieldSettings['egress.analysis']].filter(Boolean).length,
    git: [gitIdentity, gitHostConfig.length, gitCredentials !== null, gitTokens.length, config?.git?.ssh_key && !gitSshKey, gitClone, gitPushBranches.length].filter(Boolean).length,
    scans: [reportAfter, monitorEvery, tokenBudget, awsBudget, fieldSettings['budget.enforce'], fieldSettings['analysis.level'], fieldSettings['analysis.notify']].filter(Boolean).length,
    more: [configPath.trim(), otherSettings.length].filter(Boolean).length,
  };
  const changedTotal = Object.values(changed).reduce((a, b) => a + b, 0);
  const resetAll = () => {
    setRoleName(''); setNoRole(false); setDirect(false); setRegion(''); setAskAccess(''); setExfiltration(''); setEscalation(null); setGlobalPolicyFile('');
    setExtensions([]); setTools([]); setLaunchIde(true);
    setEgress(''); setEgressAllow([]); setEgressDeny([]); setEgressUndeny([]); setEgressPackages('');
    setGitIdentity(''); setGitName(''); setGitEmail(''); setGitHostConfig([]); setGitCredentials(null); setGitTokens([]); setGitSshKey(true);
    setGitClone(''); setGitPushBranches([]);
    setReportAfter(''); setMonitorEvery(''); setTokenBudget(''); setAwsBudget('');
    setFieldSettings({}); setOtherSettings([]); setConfigPath('');
  };

  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const onTabKey = (e: KeyboardEvent<HTMLButtonElement>) => {
    const step = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1 : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? -1 : 0;
    if (!step) return;
    e.preventDefault();
    const next = TABS[(TABS.findIndex((t) => t.id === tab) + step + TABS.length) % TABS.length].id;
    setTab(next);
    tabRefs.current[next]?.focus();
  };

  // The chips: the form's own (configuration, agents, editor, attach, template), then the page bar's -s items.
  const agentOptions = (config?.defaults.agents || [{ value: 'claude-code', label: 'Claude Code', extension: '' }])
    .map((a) => ({ value: a.value, label: `${a.label}${a.experimental ? ' (experimental)' : ''}` }));
  // Back to the default when the choice is the default again; none ticked is the editor's own AI.
  const chooseAgents = (next: string[]) => setAgents(next.join(',') === configAgents.join(',') ? [] : next.length === 0 ? ['none'] : next);
  const configTemplate = config?.remote?.template ?? '';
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
    ...(chips?.items ?? []).map((item) => ({
      key: item.key, label: item.label, value: picked[item.key] ?? item.value, options: item.options, multi: item.multi,
      configValue: Array.isArray(item.value) ? undefined : item.value, changed: item.key in picked,
      onChoose: (v: string | string[]) => setPicked((p) => {
        const { [item.key]: _dropped, ...rest } = p;
        return sameValue(v, item.value) ? rest : { ...p, [item.key]: v };
      }),
    })),
  ];
  const whereChoices = ([
    ['local', 'This computer'],
    ['remote', where === 'remote' ? 'Your folder' : 'Remote, your folder'],
    ['new', where === 'remote' ? 'A new folder' : 'Remote, a new folder'],
  ] as const).filter(([value]) => (where === 'remote' ? value !== 'local' : where !== 'local'));
  const whereNow = !remote ? 'local' : onNewFolder ? 'new' : 'remote';
  const startLabel = schedule ? `Schedule ${remote ? 'the remote session' : 'the session'}`
    : remote ? 'Start on the remote instance' : (submitLabel || 'Start session');

  return (
    <form onSubmit={submit} style={where ? styles.panelForm : styles.form}>
      {!where && (
        <div style={styles.header}>
          <h3 style={{ ...s.h3, margin: 0, fontSize: 17 }}>Start a session</h3>
          <a href="#/docs/cli#starting-a-session" style={{ fontSize: 12.5, fontWeight: 550, color: colors.primary, textDecoration: 'none' }}>Guide →</a>
        </div>
      )}

      <div style={styles.essentials}>
        {whereChoices.length > 1 && (
          <div role="radiogroup" aria-label="Where it runs" className="segmented" style={s.segmented}>
            {whereChoices.map(([value, title]) => {
              const on = whereNow === value;
              const disabled = value !== 'local' && !config?.remote?.profile;
              return (
                <button key={value} type="button" role="radio" aria-checked={on} disabled={disabled}
                  title={disabled ? 'Remote instances need remote.profile, in Remote › Configure' : undefined}
                  onClick={() => { setRemote(value !== 'local'); setOnNewFolder(value === 'new'); setPlan(null); }}
                  style={{ ...s.segment, ...(on ? s.segmentOn : {}) }}>{title}</button>
              );
            })}
          </div>
        )}

        {remote && onNewFolder ? (
          <Field label="New folder" hint={`Made under ${config?.remote?.folders || '~/cactus-remote'} when you bring the work back.`}>
            {(id) => <input id={id} style={{ ...s.input, ...s.mono }} value={newFolder} placeholder={`${template || configTemplate || 'session'}-fix`}
              onChange={(e) => setNewFolder(e.target.value.replace(/[^A-Za-z0-9._-]/g, ''))} />}
          </Field>
        ) : (
          <Field label="Workspace">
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
          </Field>
        )}

        <div style={s.field}>
          <ChipRow chips={chipList} label="This session" />
          {!remote && chosenAttach?.value === 'dev-container' && (
            <div style={{ ...styles.warning, marginTop: 8 }}>
              <span aria-hidden>⚠️</span>
              <span>Dev Containers forwards this computer's {forwardsText(chosenAttach.forwards)} into the container.</span>
            </div>
          )}
        </div>

        <Field label="AWS profiles"
          hint={noAws ? (config?.auth.mode === 'bedrock' ? "No AWS credentials: ~/.aws holds only the agent's own Bedrock profile." : 'No AWS credentials in this session.')
            : entries.length === 0 ? `None picked: the config's (${configProfiles}).` : undefined}>
          <div style={{ ...s.row, flexWrap: 'wrap', gap: 16, marginBottom: noAws ? 0 : 8 }}>
            <label style={{ ...s.row, gap: 6, cursor: 'pointer', fontSize: 13 }}>
              <input type="checkbox" checked={noAws} onChange={(e) => setNoAws(e.target.checked)} />
              <span>No AWS access</span>
            </label>
            {!noAws && entries.length > 0 && (
              <label style={{ ...s.row, gap: 6, cursor: 'pointer', fontSize: 13 }}>
                <input type="checkbox" checked={profileDetails} onChange={(e) => setProfileDetails(e.target.checked)} />
                <span>Role and inline policy per profile</span>
              </label>
            )}
          </div>
          {!noAws && (
            <ProfilePicker hostProfiles={hostProfiles} entries={entries} onChange={setEntries} config={config} showAdvanced={profileDetails} />
          )}
        </Field>

        {(remote || schedule) && (
          <Field label={remote ? 'Task' : 'First instruction'}
            hint={remote ? (chosenTemplate?.task ? "Empty: the template's task." : undefined)
              : "Optional: the agent's CLI gets it in the container once the session runs. Empty: the session only starts."}>
            {(id) => (
              <textarea id={id} style={{ ...s.input, minHeight: 72, resize: 'vertical' }} value={task}
                placeholder={chosenTemplate?.task || 'Fix the failing tests in api/, then sum up what you changed in NOTES.md'}
                onChange={(e) => setTask(e.target.value)} />
            )}
          </Field>
        )}
        {schedule && (
          <Field label="Starts">
            <WhenField value={when} onChange={setWhen} label="Starts" />
          </Field>
        )}
        {remote && (
          <div style={{ marginBottom: 14 }}>
            <Button kind="outline" small disabled={planning || !options.workspace || (onNewFolder && !newFolder.trim())} onClick={() => checkPlan(false)}>
              {planning ? 'Checking…' : plan ? 'Check again' : 'Check what is sent'}
            </Button>
            {plan && (
              <div style={{ ...styles.note, marginTop: 8 }}>
                {plan.lines.map((line) => <div key={line}>{line}</div>)}
                <div style={{ marginTop: 6 }}>
                  {onNewFolder ? 'The folder:' : plan.git ? 'The folder as it is now, uncommitted changes included, through a shadow repository (your repository is not touched):'
                    : 'Not a git repository: cactus keeps a shadow repository for it, and the folder gets no .git:'}
                </div>
                {plan.folder.map((line) => <div key={line}>• {line}</div>)}
              </div>
            )}
          </div>
        )}
      </div>

      <section aria-labelledby="launch-options-title" style={styles.launch}>
        <div style={styles.launchHeader}>
          <h4 id="launch-options-title" style={{ ...s.h4, margin: 0, fontSize: 14 }}>Options</h4>
          <span style={changedTotal ? styles.countOn : styles.countOff}>{changedTotal ? `${changedTotal} changed` : 'All from the config'}</span>
          {changedTotal > 0 && <Button kind="link" small onClick={resetAll}>Reset all</Button>}
        </div>
        <div role="tablist" aria-label="Options" className="launch-tabs" style={styles.tabList}>
          {TABS.map((t) => {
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
          {tab === 'aws' && <>
            <div style={styles.grid3}>
              <Field label="IAM role, every profile (-r)">
                {(id) => (
                  <>
                    <input id={id} style={s.input} placeholder={directAll ? "each profile's own credentials" : noRole ? "each profile's own role" : config?.role_name || 'CactusAgentRole'} value={roleName} disabled={noRole || directAll} onChange={(e) => setRoleName(e.target.value)} />
                    <label style={{ ...s.row, gap: 6, marginTop: 6, cursor: 'pointer' }} title="Every profile assumes the role it switches to (role_arn, from its source_profile) with the session policy, without the cactus role: no ceiling but those roles' own permissions. Not for SSO profiles.">
                      <input type="checkbox" checked={noRole && !directAll} disabled={directAll} onChange={(e) => setNoRole(e.target.checked)} />
                      <span>Each profile's own role (<code style={s.mono}>-n</code>)</span>
                    </label>
                    <label style={{ ...s.row, gap: 6, marginTop: 6, cursor: 'pointer' }} title="Discouraged: each profile's own credentials, as they are: no session policy, no permission requests, no revocation.">
                      <input type="checkbox" checked={directAll} disabled={directByConfig} onChange={(e) => setDirect(e.target.checked)} />
                      <span>Each profile's own credentials (<code style={{ ...s.mono, whiteSpace: 'nowrap' }}>--direct</code>){directByConfig ? ' (config default)' : ''}</span>
                    </label>
                    {directAll && !noAws && (
                      <div style={{ ...styles.warning, marginTop: 6 }}>
                        <span aria-hidden style={{ fontSize: 15 }}>⚠️</span>
                        <span>Discouraged: no session policy, no permission requests, no revocation.</span>
                      </div>
                    )}
                  </>
                )}
              </Field>
              <Field label="Region (--region)">
                {(id) => <input id={id} style={s.input} placeholder={config?.region || 'from profile'} value={region} onChange={(e) => setRegion(e.target.value)} />}
              </Field>
              <Field label="Permission requests (-a)" hint="cactus-perm in the container, and the session's instructions to the agent.">
                {(id) => (
                  <DefaultSelect id={id} value={askAccess} onChange={(v) => setAskAccess(v as '' | 'true' | 'false')}
                    configValue={config ? String(config.ask_access) : 'true'} options={ON_OFF} />
                )}
              </Field>
              <div ref={exfilRef} className={attention === 'exfil' ? 'attention' : undefined} style={styles.target}>
              <Field label="Exfiltration guard (-x)">
                {(id) => (
                  <>
                    <DefaultSelect id={id} value={exfiltration} onChange={(v) => setExfiltration(v as '' | 'true' | 'false')}
                      configValue={config ? String(config.exfiltration_guard) : 'false'} options={ON_OFF} />
                    {exfiltrationOn && config && (
                      <div style={styles.chars}>{config.defaults.exfiltration_cost} of {config.defaults.inline_policy_max_chars} inline characters</div>
                    )}
                  </>
                )}
              </Field>
              </div>
            </div>
            <div ref={guardRef} className={attention === 'guard' ? 'attention' : undefined} style={styles.target}>
            <Field label="Escalation guard (-g)">
              {escalating.length > 0 && !noAws && (
                <div style={styles.warning}>
                  <span aria-hidden style={{ fontSize: 15 }}>⚠️</span>
                  <span>
                    <b>{escalating.join(', ')}</b> {escalating.length > 1 ? 'have' : 'has'} a policy that can rewrite IAM
                    (roles, policies, <span style={s.mono}>iam:PassRole</span>), so the guard is set to{' '}
                    <b>medium</b> for this session. Move it back to <b>off</b> to start without it.
                  </span>
                </div>
              )}
              <EscalationSlider
                value={escalation}
                onChange={setEscalation}
                levels={config?.defaults.escalation_levels || SESSION_LEVELS}
                defaultLevel={config?.escalation_guard.level || 'off'}
                costs={config?.defaults.escalation_costs}
                extraChars={exfiltrationOn ? config?.defaults.exfiltration_cost : undefined}
                maxChars={config?.defaults.inline_policy_max_chars}
              />
            </Field>
            </div>
            <Field label="Inline policy file for every profile (--policy-file PATH)">
              {(id) => <InlinePolicyInput id={id} value={globalPolicyFile} onChange={setGlobalPolicyFile} title="Inline policy for every profile" />}
            </Field>
          </>}

          {tab === 'container' && <>
            <div style={styles.grid2}>
              <Field label="Extensions (-w ext=)" hint="Added to the built-in ones and the config's; ✕ on Live Preview leaves it out.">
                {(id) => <BuiltInList
                  id={id}
                  fixed={[...new Set([...builtinExtensions(config?.defaults, chosenAgents, chosenIdeKey), ...addedOnly(config?.extensions || [])])]}
                  fixedTitle="Installed in every session (built in, or from the config)"
                  removable={(config?.defaults.removable_extensions || []).filter((x) => !leftOut(config?.extensions || []).includes(x))}
                  leftOutElsewhere={leftOut(config?.extensions || [])}
                  list={extensions}
                  onChange={setExtensions}
                  placeholder="publisher.name, e.g. ms-python.python"
                  pattern={EXTENSION_ID}
                  hint="publisher.name"
                />}
              </Field>
              <Field label="Tools in the image (-w tool=)" hint="Ubuntu packages; a new set builds a new image once. ✕ on aws-cli or terraform leaves it out.">
                {(id) => <BuiltInList
                  id={id}
                  fixed={[...(config?.defaults.builtin_tools || ['aws-cli', 'terraform', 'git']), ...addedOnly(config?.tools || [])]}
                  fixedTitle="In every image (built in, or from the config)"
                  removable={(config?.defaults.removable_tools || []).filter((x) => !leftOut(config?.tools || []).includes(x))}
                  leftOutElsewhere={leftOut(config?.tools || [])}
                  list={tools}
                  onChange={setTools}
                  placeholder="package name, e.g. jq ripgrep"
                  pattern={PACKAGE_NAME}
                  hint="an Ubuntu package name"
                />}
              </Field>
            </div>
            <div style={styles.grid2}>
              <Field label="Agent CLI in the terminal (-s agent_cli=)" hint="Also installs claude or codex as a command in the container; the extensions do not need it.">
                {(id) => <DefaultSelect id={id} value={fieldSettings.agent_cli || ''} onChange={(v) => setField('agent_cli', v)}
                  configValue={String(config?.agent_cli ?? false)} options={ON_OFF} />}
              </Field>
              <Field label="Editor window">
                <label style={{ ...s.row, gap: 8, cursor: 'pointer', minHeight: 38 }}>
                  <input type="checkbox" checked={!launchIde} onChange={(e) => setLaunchIde(!e.target.checked)} />
                  <span>Do not open the editor (<code style={s.mono}>--no-ide</code>)</span>
                </label>
              </Field>
              <Field label="Lock installs (-s lock_installs=)">
                {(id) => <DefaultSelect id={id} value={fieldSettings.lock_installs || ''} onChange={(v) => setField('lock_installs', v)}
                  configValue={String(config?.lock_installs ?? false)} options={ON_OFF} />}
              </Field>
            </div>
          </>}

          {tab === 'network' && <>
            <div style={styles.grid3}>
              <Field label="Network (--egress)" hint={allowlistOn ? 'HTTPS only, to the hosts below.' : 'Open: nothing is refused.'}>
                {(id) => (
                  <DefaultSelect id={id} value={egress} onChange={(v) => setEgress(v as EgressMode | '')} configValue={config?.egress?.mode || 'open'}
                    options={[{ value: 'open', label: 'Open' }, { value: 'allowlist', label: 'Allowlist' }]} />
                )}
              </Field>
              {allowlistOn && (
                <Field label="Package registries (--egress packages=)" hint="PyPI, npm and the Terraform registry.">
                  {(id) => (
                    <DefaultSelect id={id} value={egressPackages} onChange={(v) => setEgressPackages(v as '' | 'true' | 'false')}
                      configValue={config?.egress?.packages === false ? 'false' : 'true'} options={ON_OFF} />
                  )}
                </Field>
              )}
              <Field label="Confine the analysis sandbox (--egress analysis=)" hint="The scans' sandbox reaches only the model's API (always so with auth: bedrock).">
                {(id) => <DefaultSelect id={id} value={fieldSettings['egress.analysis'] || ''} onChange={(v) => setField('egress.analysis', v)}
                  configValue={String(config?.egress?.analysis ?? false)} options={ON_OFF} />}
              </Field>
            </div>
            {allowlistOn && (
              <div style={{ ...s.hint, marginTop: 0, marginBottom: 12 }}>
                Copies inside AWS bypass the allowlist:{' '}
                <button type="button" onClick={() => { setTab('aws'); setAttention('exfil'); }} style={styles.inlineLink}>
                  Exfiltration guard {exfiltrationOn ? 'on' : 'off'}
                </button>
              </div>
            )}
            {allowlistOn && (
              <div style={styles.grid2}>
                <Field label="Allowed hosts (--egress allow=)" hint="Added to what this session reaches anyway. Hover a built-in host and click ✕ to deny it.">
                  {(id) => <ListEditor
                    id={id}
                    fixed={[...new Set([...egressBuiltin, ...(config?.egress?.allow || [])])]}
                    takeBack={egressBuiltin}
                    struck={(h) => deniedBy(h, [...(config?.egress?.deny || []), ...egressDeny])}
                    onTakeBack={(h) => setEgressDeny((d) => (d.includes(h) ? d : [...d, h]))}
                    restorable={(h) => !deniedBy(h, config?.egress?.deny || [])}
                    onRestore={(h) => setEgressDeny((d) => d.filter((x) => !deniedBy(h, [x])))}
                    fixedTitle="Reachable in this session: built in for the agents and the editor chosen, or from the config"
                    value={egressAllow}
                    onChange={setEgressAllow}
                    placeholder="registry.example.com or *.example.com"
                    pattern={EGRESS_HOST}
                    hint="a host name or *.domain"
                  />}
                </Field>
                <Field label="Denied hosts (--egress deny=)" hint="Checked first: wins over allow. The built-in entries refuse only endpoints anyone can own; ✕ lifts one (undeny=).">
                  {(id) => <ListEditor
                    id={id}
                    fixed={[...new Set([...builtinDenied, ...(config?.egress?.deny || []).filter(shownInDeny)])]}
                    fixedTitle="Built in (instances, load balancers, API Gateway, AppSync endpoints), or from the config"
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
            <Field label="Where the agent works (--git clone=)">
              <div style={styles.grid2Tight}>
                {([['false', 'In the workspace', 'The container edits your folder itself.'],
                   ['true', 'On a copy (clone mode)', 'A copy of the repository; its branches come back only when you approve their diff.']] as const).map(([value, title, text]) => {
                  const on = String(cloneOn) === value;
                  const isDefault = String(Boolean(config?.git?.clone)) === value;
                  return (
                    <label key={value} style={{ ...styles.choice, ...styles.choiceTall, ...(on ? styles.choiceOn : {}) }}>
                      <input type="radio" name="git-clone" checked={on} onChange={() => setGitClone(isDefault ? '' : value)} style={{ marginTop: 3, accentColor: 'var(--c-primary)' }} />
                      <span style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                        <span style={{ fontWeight: 600 }}>{title}{isDefault && <span style={styles.defaultTag}>config default</span>}</span>
                        <span style={{ fontSize: 12.5, color: colors.muted, lineHeight: 1.45 }}>{text}</span>
                      </span>
                    </label>
                  );
                })}
              </div>
            </Field>
            {cloneOn && (
              <div style={styles.inset}>
                <Field label="Branches it may have pushed back (--git push_branches=)"
                  hint={`Globs; a branch is created or fast-forwarded, never the one checked out. Given here, they replace the config's (${configBranches.join(', ')}). Uncommitted changes and untracked files stay behind.`}>
                  {(id) => <ListEditor id={id} fixed={gitPushBranches.length ? [] : configBranches} fixedTitle="From the config: what applies unless you add branches here"
                    value={gitPushBranches} onChange={setGitPushBranches} placeholder="fix/*" pattern={BRANCH_GLOB} hint="a branch name or glob" />}
                </Field>
              </div>
            )}
            <div style={styles.grid2}>
              <Field label="Identity (--git identity=)" hint="host: user.name and user.email from your git config.">
                {(id) => <>
                  <DefaultSelect id={id} value={gitIdentity} onChange={(v) => setGitIdentity(v as '' | 'host' | 'none' | 'set')}
                    configValue={config?.git?.identity === 'set' ? null : config?.git?.identity || 'host'} configLabel={configIdentity}
                    options={[{ value: 'host', label: 'host' }, { value: 'none', label: 'none' }, { value: 'set', label: 'set: name and email' }]} />
                  {gitIdentity === 'set' && (
                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginTop: 6 }}>
                      <input style={s.input} aria-label="Git user name" placeholder="Name" value={gitName} onChange={(e) => setGitName(e.target.value)} />
                      <input style={{ ...s.input, ...s.mono }} aria-label="Git user email" placeholder="name@example.com" value={gitEmail} onChange={(e) => setGitEmail(e.target.value)} />
                    </div>
                  )}
                </>}
              </Field>
              <Field label="Config carried over (--git host_config=)" hint="Added to the config's. Keys that run a command or hand out credentials are refused.">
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
            <Field label="Access (--git token=, ssh_key=)" hint="Tick which of the config's this session gets (Guardrails › Git keeps them for every session).">
              {tokenHosts.length === 0 && !config?.git?.ssh_key && <span style={s.muted}>None in the config: pushes and private clones need a token (below, or in Guardrails › Git).</span>}
              {tokenHosts.map((host) => (
                <label key={host} style={{ ...s.row, gap: 8, cursor: 'pointer' }}>
                  <input type="checkbox" checked={chosenHosts.includes(host)} onChange={() => toggleToken(host)} />
                  <span>HTTPS token for <code style={s.mono}>{host}</code></span>
                </label>
              ))}
              {config?.git?.ssh_key && (
                <label style={{ ...s.row, gap: 8, cursor: 'pointer' }}>
                  <input type="checkbox" checked={gitSshKey} onChange={(e) => setGitSshKey(e.target.checked)} />
                  <span>SSH key <code style={s.mono}>{config.git.ssh_key}</code> (whatever runs in the container can read it)</span>
                </label>
              )}
            </Field>
            <Field label="Tokens for this session (git.credentials)" hint="Host, the file on this machine that holds the token (mode 0600), and the owner/repo globs it is for (empty: every repository). The container can read it: use a fine-grained token.">
              <GitCredentialsEditor value={gitTokens} onChange={setGitTokens} />
            </Field>
          </>}

          {tab === 'scans' && <>
            <div style={styles.grid2}>
              <Field label="Scan after the session, minutes (--scan after=)" hint="0: off. Also turns on the checks and the AI review of permission requests.">
                {(id) => <input id={id} style={s.input} type="number" min={0} step={1} placeholder={`from config: ${config?.analysis.auto_minutes || 'off'}`} value={reportAfter} onChange={(e) => setReportAfter(e.target.value)} />}
              </Field>
              <Field label="Live monitoring every, minutes (--scan every=)" hint="0: off, or 5-240. Alerts only on anomalies.">
                {(id) => <input id={id} style={s.input} type="number" min={0} step={1} placeholder={`from config: ${config?.analysis.monitor_minutes || 'off'}`} value={monitorEvery} onChange={(e) => setMonitorEvery(e.target.value)} />}
              </Field>
              <Field label="Level (--scan level=)" hint="low also reads read events: slower, costlier.">
                {(id) => <DefaultSelect id={id} value={fieldSettings['analysis.level'] || ''} onChange={(v) => setField('analysis.level', v)}
                  configValue={config?.analysis.level || 'critical'}
                  options={(config?.defaults.analysis_levels || ['critical', 'medium', 'low']).map((l) => ({ value: l, label: l }))} />}
              </Field>
              <Field label="Notify on danger (--scan notify=)" hint="A notification when a finding is dangerous.">
                {(id) => <DefaultSelect id={id} value={fieldSettings['analysis.notify'] || ''} onChange={(v) => setField('analysis.notify', v)}
                  configValue={String(config?.analysis.notify ?? true)} options={ON_OFF} />}
              </Field>
            </div>
            <div style={{ ...styles.note, marginBottom: 14 }}>
              {analysisOn ? 'They send' : 'When on, they send'} the session's chat and AWS activity to{' '}
              {analysisEngine === 'bedrock' ? 'Amazon Nova on Bedrock' : analysisEngine === 'codex' ? 'Codex, on its shared login' : 'Claude, on its shared login'}
              {' '}(<code style={s.mono}>analysis.engine: {analysisEngine}</code>
              {chosenAgents.length === 0 && analysisEngine !== 'bedrock' && ', since the session has no agent of its own'}).
              {chosenAgents.length === 0 && analysisEngine === 'claude' && <> That needs a Claude login from an earlier session, or <code style={s.mono}>~/.cactus/analyzer-token</code>.</>}
              {chosenAgents.length === 0 && analysisEngine === 'codex' && <> That needs a Codex login from an earlier session.</>}
            </div>
            <div style={styles.grid3}>
              <Field label="Token budget (-b tokens=)" hint="The agents' tokens for this session; 0: none.">
                {(id) => <input id={id} style={s.input} type="number" min={0} step={1000} placeholder={`from config: ${config?.budget?.agent_tokens ?? 'none'}`} value={tokenBudget} onChange={(e) => setTokenBudget(e.target.value)} />}
              </Field>
              <Field label="AWS budget, USD (-b aws=)" hint={monitorOn
                ? 'An approximate estimate by live monitoring; 0: none.'
                : 'Estimated by live monitoring, which is off for this session: not checked.'}>
                {(id) => <input id={id} style={s.input} type="number" min={0} step={1} disabled={!monitorOn} placeholder={`from config: ${config?.budget?.aws_usd ?? 'none'}`} value={awsBudget} onChange={(e) => setAwsBudget(e.target.value)} />}
              </Field>
              <Field label="Over budget (-b enforce=)" hint={enforce ? 'The session stops (tokens), its AWS credentials are revoked (AWS).' : 'You are alerted and decide.'}>
                {(id) => <DefaultSelect id={id} value={fieldSettings['budget.enforce'] || ''} onChange={(v) => setField('budget.enforce', v)}
                  configValue={String(config?.budget?.enforce ?? false)}
                  options={[{ value: 'false', label: 'Alert' }, { value: 'true', label: 'Stop or revoke' }]} />}
              </Field>
            </div>
            {monitorOn && (minutes(awsBudget) ?? config?.budget?.aws_usd ?? 0) > 0 && (
              <div style={{ ...styles.note, marginBottom: 12 }}>AWS budget: {AWS_ESTIMATE_WARNING}</div>
            )}
          </>}

          {tab === 'more' && <>
            <Field label="Config file (-c)" hint={`Default: ${config?.config_path || '~/.cactus/cactus.yaml'}`}>
              {(id) => <PathInput id={id} value={configPath} onChange={setConfigPath} mode="file" placeholder="(default)" title="Choose the config file" />}
            </Field>
            <Field label="Other config keys (-s KEY=VALUE)" hint="Any key of the config file for this session only, VALUE in YAML; KEY+=VALUE adds to a list. Checked like the file is.">
              {(id) => <ListEditor id={id} fixed={[]} value={otherSettings} onChange={setOtherSettings} split={false}
                placeholder="analysis.engine=bedrock" pattern={SETTING_ITEM} hint="KEY=VALUE or KEY+=VALUE" />}
            </Field>
          </>}
        </div>
      </section>

      {error && <div style={{ ...s.error, margin: '12px 22px 0' }}>{error}</div>}

      <div style={styles.footer}>
        <details style={{ flex: '1 1 220px', minWidth: 0 }}>
          <summary style={styles.commandToggle}>Command</summary>
          <div style={{ ...s.row, alignItems: 'flex-start', marginTop: 6 }}>
            <pre style={styles.command}>{cliPreview}</pre>
            <Button small onClick={copyCommand} title="Copy the command">{copied ? 'Copied' : 'Copy'}</Button>
          </div>
        </details>
        <div style={{ ...s.row, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
          {onCancel && <Button onClick={onCancel} disabled={submitting}>Cancel</Button>}
          <Button kind="primary" type="submit" disabled={submitting || !options.workspace || (schedule && !when)
            || (remote && ((!task.trim() && !chosenTemplate?.task) || !plan)) || (remote && onNewFolder && !newFolder.trim())}
            title={remote && !plan ? 'Check what is sent first' : undefined} style={{ minHeight: 40, padding: '6px 22px' }}>
            {submitting ? (schedule ? 'Scheduling…' : 'Starting…') : startLabel}
          </Button>
        </div>
      </div>

      {confirmCreate && (
        <Modal title="Create the workspace directory?" onClose={() => setConfirmCreate(null)} width={520}>
          <p style={{ fontSize: 14, marginBottom: 8 }}>
            <code style={{ ...s.mono, wordBreak: 'break-all' }}>{confirmCreate.path}</code> does not exist.
          </p>
          <p style={{ ...s.muted, marginBottom: 16 }}>
            {confirmCreate.then === 'plan' ? 'It will be created, empty, and the remote start checked on it.'
              : schedule ? 'It will be created now, and the session starts on it at its time.'
                : 'It will be created, and the session starts on it.'}
          </p>
          <div style={{ ...s.row, justifyContent: 'flex-end' }}>
            <Button onClick={() => setConfirmCreate(null)} disabled={submitting || planning}>Cancel</Button>
            {confirmCreate.then === 'plan' ? (
              <Button kind="primary" onClick={() => checkPlan(true)} disabled={planning}>{planning ? 'Checking…' : 'Create and check'}</Button>
            ) : (
              <Button kind="primary" onClick={() => start(true)} disabled={submitting}>
                {submitting ? (schedule ? 'Scheduling…' : 'Starting…') : schedule ? 'Create and schedule' : 'Create and start'}
              </Button>
            )}
          </div>
        </Modal>
      )}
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
  recent: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, marginTop: 8, fontSize: 12 },
  recentChip: {
    border: `1px solid ${colors.border}`, backgroundColor: colors.bg, color: colors.muted, borderRadius: 999,
    padding: '2px 10px', fontSize: 11.5, fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', cursor: 'pointer',
  },
  recentChipOn: { border: `1px solid ${colors.primaryRing}`, color: colors.primary, backgroundColor: colors.primaryBg },
  choice: {
    display: 'flex', gap: 10, alignItems: 'flex-start', padding: '9px 12px', borderRadius: 10, cursor: 'pointer',
    border: `1px solid ${colors.borderStrong}`, backgroundColor: colors.bg, minHeight: 44,
  },
  choiceTall: { padding: '12px 14px' },
  // Whole `border` values: React drops a longhand set next to the shorthand when it changes.
  choiceOn: { border: `1px solid ${colors.primary}`, backgroundColor: colors.primaryBg },
  defaultTag: { marginLeft: 8, fontSize: 11, fontWeight: 600, color: colors.faint },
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
  panel: { padding: '16px 22px 4px' },
  // A field the form scrolls to: its mark (.attention) needs a box of its own.
  target: { borderRadius: 10, margin: '0 -8px', padding: '0 8px' },
  inset: { padding: '12px 14px 0', marginBottom: 14, borderRadius: 10, border: `1px solid ${colors.border}`, backgroundColor: colors.bg },
  footer: {
    position: 'sticky', bottom: 0, zIndex: 3, display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 16px',
    padding: '12px 22px', backgroundColor: colors.surfaceRaised, borderTop: `1px solid ${colors.borderStrong}`,
    borderRadius: '0 0 14px 14px',
  },
  commandToggle: { cursor: 'pointer', fontSize: 12.5, fontWeight: 600, color: colors.muted, width: 'fit-content' },
  command: {
    ...s.pre, flex: 1, margin: 0, maxHeight: 96, overflow: 'auto', color: colors.muted, whiteSpace: 'pre-wrap', wordBreak: 'break-word',
  },
  grid2: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '0 16px' },
  grid2Tight: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 10 },
  grid3: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '0 16px' },
  chars: { fontSize: 12, color: colors.faint, marginTop: 4 },
  warning: {
    display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 13, lineHeight: 1.5, padding: '8px 10px', marginBottom: 10,
    borderRadius: 6, border: `1px solid ${LEVEL_COLORS.medium}`, backgroundColor: 'rgba(249, 115, 22, 0.08)',
  },
  note: { fontSize: 12, color: colors.muted, lineHeight: 1.5 },
  inlineLink: {
    border: 'none', background: 'none', padding: 0, color: colors.primary, fontFamily: 'inherit', fontSize: 'inherit',
    fontWeight: 600, cursor: 'pointer', textDecoration: 'underline', textUnderlineOffset: 2,
  },
};

/** What a Dev Containers extension forwards, in words. */
function forwardsText(forwards: string[]): string {
  const words: Record<string, string> = { 'ssh-agent': 'SSH agent', git: 'git credentials', docker: 'Docker credentials' };
  const named = forwards.map((f) => words[f] || f);
  return named.length > 1 ? `${named.slice(0, -1).join(', ')} and ${named[named.length - 1]}` : named[0] || 'SSH agent';
}
