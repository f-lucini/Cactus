/**
 * Start a session with the options `cactus start` takes:
 *
 *   workspace, -p PROFILE[:ROLE][=POLICY][/n[@SOURCE]] (repeatable, -p none), -r ROLE, -n, -a, -g,
 *   -b tokens=,aws=, -w tool=,ext=, -s KEY=VALUE, -c, -y (create the directory), --agent, --ide,
 *   --egress MODE,allow=,deny=,undeny=,packages=, --git token=,identity=,ssh_key=,host_config=,
 *   --scan after=,every=, --policy-file [PROFILE=]PATH, --region, --no-ide.
 *
 * The form builds the same strings the CLI takes, so the backend applies the
 * CLI's own parsing and the "equivalent command" under Advanced is exact. A
 * workspace that does not exist is created only after a confirmation dialog.
 *
 * The network and git settings are keys of the config file: they are sent
 * as fields, which the backend turns into the `--set KEY=VALUE` items they
 * stand for (so the file's own checks apply), and the command shows them as
 * the --egress and --git items that do the same.
 * A token is a file on this machine: the form sends its path, never the token.
 */

import { useEffect, useMemo, useState, type CSSProperties, type FormEvent, type ReactNode } from 'react';
import * as api from '../api';
import type { AwsProfile, ConfigResponse, EgressMode, EscalationLevel, GitCredential, OrgList, RemotePlan, StartSessionOptions } from '../types';
import { Button, DefaultSelect, Field, Modal, colors, s } from '../ui';
import { PathInput } from './PathPicker';
import { CUSTOM, ProfilePicker, parsePermission, type ProfileEntry } from './ProfilePicker';
import { EscalationSlider, LEVEL_COLORS } from './EscalationSlider';
import { BuiltInList, ListEditor } from './ListEditor';
import { GitCredentialsEditor } from './GitCredentialsEditor';
import { InlinePolicyInput } from './PolicyJsonModal';
import { agentList, cliCommand } from '../cli';
import { addedOnly, analysisEngineFor, AWS_ESTIMATE_WARNING, builtinEgressHosts, builtinExtensions, defaultAgents, deniedBy, editorHasOwnAi, leftOut, LIFT_TITLE, LIFTED_TITLE } from '../defaults';

const EXTENSION_ID = /^[A-Za-z0-9][A-Za-z0-9-]{0,63}\.[A-Za-z0-9][A-Za-z0-9-]{0,63}$/;
const PACKAGE_NAME = /^[a-z0-9][a-z0-9+.-]{1,63}$/;
const SESSION_LEVELS: EscalationLevel[] = ['off', 'low', 'medium', 'high'];
// The shapes the config file takes (the backend checks them with its own parser).
const EGRESS_HOST = /^(\*\.)?[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)+$/i;
const GIT_CONFIG_KEY = /^[A-Za-z][A-Za-z0-9-]*(\.[^\s\\"[\]]{1,128})?\.[A-Za-z][A-Za-z0-9-]*$/;

/** A minutes field: empty is "from config". */
const minutes = (v: string): number | null => (v.trim() === '' ? null : Number(v));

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
}

export function NewSessionForm({ onStarted, onRemoteStarted, initialOptions, onCancel, submitLabel }: NewSessionFormProps) {
  const [config, setConfig] = useState<ConfigResponse | null>(null);
  const [orgs, setOrgs] = useState<OrgList | null>(null);
  // The organization whose settings apply ('' = the main config alone); starts
  // as the one selected in Settings, like `cactus start` without --org.
  const [org, setOrg] = useState<string | null>(initialOptions?.org ?? null);
  const [hostProfiles, setHostProfiles] = useState<AwsProfile[]>([]);
  const [recent, setRecent] = useState<string[]>([]);

  const [workspace, setWorkspace] = useState(initialOptions?.workspace || '');
  const [entries, setEntries] = useState<ProfileEntry[]>([]);
  const [noAws, setNoAws] = useState(initialOptions?.no_aws === true);
  const [roleName, setRoleName] = useState('');
  const [noRole, setNoRole] = useState(initialOptions?.no_role === true);
  const [region, setRegion] = useState(initialOptions?.region || '');
  // Initialize from initialOptions if provided, otherwise will be set from config once loaded
  const [askAccess, setAskAccess] = useState<'true' | 'false'>(
    initialOptions?.ask_access === false ? 'false' : 'true'
  );
  const [escalation, setEscalation] = useState<EscalationLevel | null>(initialOptions?.escalation_guard || null);
  const [egress, setEgress] = useState<EgressMode | ''>(initialOptions?.egress || '');
  // [] = the default agents (the config's, else those of the editor); ['none'] = none, the editor's
  // own AI only; otherwise the ones ticked, the first being the primary one.
  const [agents, setAgents] = useState<string[]>(agentList(initialOptions?.agent));
  const [ide, setIde] = useState(initialOptions?.ide || '');
  const [extensions, setExtensions] = useState<string[]>(initialOptions?.extensions || []);
  const [tools, setTools] = useState<string[]>(initialOptions?.tools || []);
  const [reportAfter, setReportAfter] = useState(initialOptions?.report_after != null ? String(initialOptions.report_after) : '');
  const [monitorEvery, setMonitorEvery] = useState(initialOptions?.monitor_every != null ? String(initialOptions.monitor_every) : '');
  const [tokenBudget, setTokenBudget] = useState(initialOptions?.token_budget != null ? String(initialOptions.token_budget) : '');
  const [awsBudget, setAwsBudget] = useState(initialOptions?.aws_budget != null ? String(initialOptions.aws_budget) : '');
  const [launchIde, setLaunchIde] = useState(initialOptions?.launch_ide !== false);
  // Where it runs: here, with the editor, or on an EC2 instance (remote:) working on `task`.
  const [remote, setRemote] = useState(initialOptions?.remote === true);
  const [task, setTask] = useState(initialOptions?.task || '');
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
  const [globalPolicyFile, setGlobalPolicyFile] = useState('');
  const [configPath, setConfigPath] = useState(initialOptions?.config_path || '');
  const [showAdvanced, setShowAdvanced] = useState(false);

  const [confirmCreate, setConfirmCreate] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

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
    api.getConfig(org || null).then((cfg) => {
      setConfig(cfg);
      if (initialOptions?.ask_access === undefined) {
        setAskAccess(cfg.ask_access ? 'true' : 'false');
      }
    }).catch(() => setConfig(null));
  }, [org, initialOptions?.ask_access]);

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
    }
  }, [initialOptions]);

  const tokenHosts = useMemo(() => Array.from(new Set((config?.git?.credentials || []).map((c) => c.host))), [config]);

  const options = useMemo<StartSessionOptions>(() => {
    const permissions: string[] = [];
    const policyFiles: string[] = [];
    const roles: string[] = [];
    for (const e of entries) {
      const policies = e.policy === '' ? [] : e.policy === CUSTOM ? e.custom.split(',').map((x) => x.trim()).filter(Boolean) : [e.policy];
      const head = e.role.trim() ? `${e.name}:${e.role.trim()}` : e.name;
      // -n already gives every profile its own role: /n only to name a role or a source.
      const tail = e.ownRole && (!noRole || e.role.trim() || e.source) ? `/n${e.source ? `@${e.source}` : ''}` : '';
      if (policies.length === 0) permissions.push(`${head}${tail}`);
      for (const p of policies) permissions.push(`${head}=${p}${tail}`);
      if (e.inlineFile.trim()) policyFiles.push(`${e.name}=${e.inlineFile.trim()}`);
    }
    if (globalPolicyFile.trim()) policyFiles.push(globalPolicyFile.trim());
    if (roleName.trim() && !noRole) roles.unshift(roleName.trim());
    // The allowlist's hosts mean nothing to an open session: not sent then.
    const allowlist = (egress || config?.egress?.mode) === 'allowlist';
    return {
      workspace: workspace.trim(),
      permissions: noAws ? [] : permissions,
      no_aws: noAws,
      policy_files: noAws ? [] : policyFiles,
      roles,
      no_role: noRole && !noAws ? true : null,
      region: region.trim() || null,
      ask_access: askAccess === 'true',
      escalation_guard: escalation,
      egress: egress || null,
      agent: agents.length === 0 ? null : agents.length === 1 ? agents[0] : agents,
      ide: ide || null,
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
      // '' asks for the main config alone; null would mean "the one selected in Settings".
      org: org ?? null,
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
    };
  }, [entries, noAws, noRole, workspace, roleName, region, askAccess, escalation, egress, agents, ide, extensions, tools, reportAfter, monitorEvery,
      tokenBudget, awsBudget, launchIde, remote, task, egressAllow, egressDeny, egressUndeny, egressPackages, gitIdentity, gitName, gitEmail, gitHostConfig, gitCredentials, gitTokens, gitSshKey,
      globalPolicyFile, configPath, org, config, tokenHosts]);

  const cliPreview = useMemo(() => cliCommand(options, Boolean(confirmCreate)), [options, confirmCreate]);
  // A plan is about one start: any change to it asks for a new one.
  useEffect(() => { setPlan(null); }, [options]);

  const chosenHosts = gitCredentials ?? tokenHosts;
  const toggleToken = (host: string) => {
    const next = chosenHosts.includes(host) ? chosenHosts.filter((h) => h !== host) : [...chosenHosts, host];
    // Every token ticked again is "the config's", so a later token in Settings is included too.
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
  // medium instead of off, and Advanced opens on it. Moving it back to off is
  // the user's decision, and the start respects it.
  const [guardNoticed, setGuardNoticed] = useState(false);
  useEffect(() => {
    if (noAws || escalating.length === 0) {
      setGuardNoticed(false);
      return;
    }
    if (guardNoticed) return;
    setGuardNoticed(true);
    setShowAdvanced(true);
    setEscalation((current) => current ?? 'medium');
  }, [escalating, noAws, guardNoticed]);

  const start = async (createWorkspace: boolean) => {
    setSubmitting(true);
    setError(null);
    try {
      const result = await api.startSession({ ...options, create_workspace: createWorkspace });
      if (result.remote_id) {
        onRemoteStarted?.(result.remote_id);
      } else {
        onStarted(result.session_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to start session');
    } finally {
      setSubmitting(false);
      setConfirmCreate(null);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!options.workspace) return;
    setError(null);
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
      setConfirmCreate(stat.path); // a missing directory is always confirmed first
      return;
    }
    await start(false);
  };

  const configProfiles = config?.profiles.join(', ') || 'default';
  const agentLabel = (value?: string) => config?.defaults.agents?.find((a) => a.value === value)?.label || value || 'Claude Code';
  const ideLabel = (value?: string) => config?.defaults.ides?.find((i) => i.value === value)?.label || value || 'VS Code';
  const chosenIde = config?.defaults.ides?.find((i) => i.value === (ide || config?.ide));
  const chosenIdeKey = ide || config?.ide || 'vscode';
  const configAgents = defaultAgents(config, chosenIdeKey);
  const noAgent = agents[0] === 'none';
  const chosenAgents = noAgent ? [] : agents.length ? agents : configAgents;
  const toggleAgent = (value: string, on: boolean) =>
    setAgents((current) => {
      const base = current[0] === 'none' ? [] : current.length ? current : configAgents;
      const next = on ? [...base.filter((a) => a !== value), value] : base.filter((a) => a !== value);
      // Back to the default when the choice is the default again; none ticked is the editor's own AI.
      if (next.join(',') === configAgents.join(',')) return [];
      return next.length === 0 ? ['none'] : next;
    });
  const ownAi = editorHasOwnAi(config?.defaults, chosenIdeKey);
  // Where this session's analyses run, as the server resolves it: bedrock when the config says so,
  // else the CLI of the agents ticked (the config's claude or codex only a preference among them).
  const analysisEngine = analysisEngineFor(config, chosenAgents);
  const monitorOn = (minutes(monitorEvery) ?? config?.analysis.monitor_minutes ?? 0) > 0;
  const analysisOn = (minutes(reportAfter) ?? config?.analysis.auto_minutes ?? 0) > 0 || monitorOn;
  const enforce = Boolean(config?.budget?.enforce);
  const bedrock = config?.auth.mode === 'bedrock';
  const packagesOn = egressPackages ? egressPackages === 'true' : config?.egress?.packages !== false;
  const egressBuiltin = builtinEgressHosts(config?.defaults, chosenAgents, chosenIdeKey, bedrock, packagesOn);
  const builtinDenied = config?.defaults.egress_builtin?.denied || [];
  // A built-in allowed host taken back is still an egress.deny entry, but it is
  // shown once: struck in the allowed list, where ↺ gives it back.
  const shownInDeny = (h: string) => !egressBuiltin.includes(h);
  const allowlistOn = (egress || config?.egress?.mode) === 'allowlist';

  return (
    <form onSubmit={submit} style={s.card}>
      <div style={{ ...s.row, justifyContent: 'space-between', alignItems: 'baseline' }}>
        <h3 style={s.h3}>Start a session</h3>
        <a href="#/docs/cli#starting-a-session" style={{ fontSize: 12, color: colors.primary }}>Guide →</a>
      </div>

      <Field label="Workspace directory" hint="The project folder opened in the container. A directory that does not exist yet is created after you confirm.">
        {(id) => <>
          <PathInput id={id} value={workspace} onChange={setWorkspace} mode="dir" placeholder="/home/me/project" title="Choose the workspace" list="recent-workspaces" />
          <datalist id="recent-workspaces">
            {recent.map((w) => (
              <option key={w} value={w} />
            ))}
          </datalist>
        </>}
      </Field>

      {orgs && orgs.orgs.length > 0 && (
        <Field label="Configuration (--org)" hint="The organization's settings are laid over the main config (profiles, role, logging account…). Change which one is preselected in Settings.">
          {(id) => (
            <select id={id} style={s.input} value={org ?? ''} onChange={(e) => setOrg(e.target.value)}>
              <option value="">Main config only</option>
              {orgs.orgs.map((o) => (
                <option key={o.name} value={o.name} disabled={!o.valid}>
                  {o.name}{o.name === orgs.active ? ' (selected in Settings)' : ''}{o.valid ? '' : ' · invalid'}
                </option>
              ))}
            </select>
          )}
        </Field>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
        <Field
          label="Coding agents (--agent)"
          hint={`${agents.length ? 'Ticked for this session' : `Default (${configAgents.length ? configAgents.map(agentLabel).join(' and ')
              : `none: ${ideLabel(chosenIdeKey)}'s own AI`})`}: `
            + "each agent's extension runs in the container, with the session's rules as its managed instructions. "
            + (ownAi ? `${ideLabel(chosenIdeKey)} brings its own AI: with no agent ticked it gets the rules and the journal's hooks natively, and nothing is installed.`
              : 'Tick both to have them side by side.')}
        >
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 16, paddingTop: 4 }}>
            {(config?.defaults.agents || [{ value: 'claude-code', label: 'Claude Code', extension: '' }]).map((a) => (
              <label key={a.value} style={{ ...s.row, gap: 6, cursor: 'pointer' }}>
                <input type="checkbox" checked={chosenAgents.includes(a.value)} onChange={(e) => toggleAgent(a.value, e.target.checked)} />
                <span>{a.label}</span>
                {a.experimental && <span style={styles.experimental}>experimental</span>}
              </label>
            ))}
          </div>
        </Field>
        <Field
          label="Editor (--ide)"
          hint={chosenIde?.attach === 'ssh'
            ? `${chosenIde.label} attaches over SSH: it needs ${chosenIde.extension} and the ${chosenIde.command || chosenIde.value} command on this machine, and the Dev Containers CLI.`
            : `${chosenIde?.label || 'The editor'} attaches with its Dev Containers extension; the ${chosenIde?.command || 'code'} command must be on this machine's PATH.`}
        >
          {(id) => (
            <DefaultSelect id={id} value={ide} onChange={setIde} configValue={config?.ide || 'vscode'}
              options={(config?.defaults.ides || []).map((i) => ({ value: i.value, label: `${i.label}${i.experimental ? ' (experimental)' : ''}` }))} />
          )}
        </Field>
      </div>

      <Field
        label="AWS profiles and session policies (-p)"
        hint={
          noAws
            ? config?.auth.mode === 'bedrock'
              ? `No AWS credentials for the session: no role is assumed. ~/.aws holds only the agent's own profile (auth.agent_profile${config.auth.agent_profile ? `, ${config.auth.agent_profile}` : ''}), so it keeps reaching its model on Bedrock.`
              : 'No AWS credentials in this session: no role is assumed and ~/.aws is not mounted. The sandbox, the git review and the workspace still work.'
            : entries.length === 0
            ? `Nothing selected: the profiles from the config apply (${configProfiles}), each with its configured policy.`
            : 'Each selected profile becomes a container profile with the policy chosen here; the role stays the ceiling.'
        }
      >
        <label style={{ ...s.row, gap: 8, marginBottom: 8, cursor: 'pointer' }}>
          <input type="checkbox" checked={noAws} onChange={(e) => setNoAws(e.target.checked)} />
          <span>No AWS access (<code style={s.mono}>-p none</code>)</span>
        </label>
        {!noAws && (
          <ProfilePicker hostProfiles={hostProfiles} entries={entries} onChange={setEntries} config={config} showAdvanced={showAdvanced} />
        )}
      </Field>

      <Field label="Where it runs" hint={config?.remote?.profile
        ? 'A remote instance keeps working while this computer is off: you follow it from your mobile device, and bring its work back with Bring back.'
        : 'Remote instances need remote.profile, in Settings (Remote sessions).'}>
        {() => (
          <div>
            <label style={{ ...s.row, gap: 8, marginBottom: 4, cursor: 'pointer' }}>
              <input type="radio" name="where" checked={!remote} onChange={() => { setRemote(false); setPlan(null); }} />
              <span>This computer, in the editor</span>
            </label>
            <label style={{ ...s.row, gap: 8, cursor: config?.remote?.profile ? 'pointer' : 'not-allowed', opacity: config?.remote?.profile ? 1 : 0.55 }}>
              <input type="radio" name="where" checked={remote} disabled={!config?.remote?.profile}
                onChange={() => { setRemote(true); setPlan(null); }} />
              <span>A remote instance{config?.remote?.profile ? <> (profile <code style={s.mono}>{config.remote.profile}</code>)</> : ''}</span>
            </label>
          </div>
        )}
      </Field>
      {remote && (
        <Field label="Task (--task)" hint="The agent's first instruction. It works on it with no editor; its replies come to your mobile device, where you give it the next one.">
          {(id) => (
            <textarea id={id} style={{ ...s.input, minHeight: 90, resize: 'vertical' }} value={task}
              placeholder="Fix the failing tests in api/, then sum up what you changed in NOTES.md" onChange={(e) => setTask(e.target.value)} />
          )}
        </Field>
      )}
      {remote && (
        <div style={{ marginBottom: 12 }}>
          <Button kind="outline" small disabled={planning || !options.workspace} onClick={async () => {
            setPlanning(true);
            setError(null);
            try {
              setPlan(await api.planRemote(options));
            } catch (err) {
              setError(err instanceof Error ? err.message : 'Failed to check the remote start');
            } finally {
              setPlanning(false);
            }
          }}>{planning ? 'Checking…' : 'Check what is sent'}</Button>
          {plan && (
            <div style={{ ...styles.note, marginTop: 8 }}>
              {plan.lines.map((line) => <div key={line}>{line}</div>)}
              <div style={{ marginTop: 6 }}>
                {plan.git ? 'The folder as it is now, uncommitted changes included, through a shadow repository (your repository is not touched):'
                  : 'Not a git repository: cactus keeps a shadow repository for it, and the folder gets no .git:'}
              </div>
              {plan.folder.map((line) => <div key={line}>• {line}</div>)}
            </div>
          )}
        </div>
      )}

      <Button kind="link" onClick={() => setShowAdvanced((v) => !v)} style={{ paddingLeft: 0 }}>
        {showAdvanced ? '▾' : '▸'} Advanced
      </Button>
      {showAdvanced && (
        <div style={{ marginTop: 8, paddingLeft: 12, borderLeft: `2px solid ${colors.border}` }}>
          <Group title="AWS">
            <div style={styles.grid3}>
              <Field label="IAM role, every profile (-r)">
                {(id) => (
                  <>
                    <input id={id} style={s.input} placeholder={noRole ? "each profile's own role" : config?.role_name || 'CactusAgentRole'} value={roleName} disabled={noRole} onChange={(e) => setRoleName(e.target.value)} />
                    <label style={{ ...s.row, gap: 6, marginTop: 4, cursor: 'pointer' }} title="Every profile assumes the role it switches to (role_arn, from its source_profile) with the session policy, without the cactus role: no ceiling but those roles' own permissions. Not for SSO profiles.">
                      <input type="checkbox" checked={noRole} onChange={(e) => setNoRole(e.target.checked)} />
                      <span>Each profile's own role (<code style={s.mono}>-n</code>)</span>
                    </label>
                  </>
                )}
              </Field>
              <Field label="Region (--region)">
                {(id) => <input id={id} style={s.input} placeholder={config?.region || 'from profile'} value={region} onChange={(e) => setRegion(e.target.value)} />}
              </Field>
              <Field label="Permission requests (-a)">
                {(id) => (
                  <select id={id} style={s.input} value={askAccess} onChange={(e) => setAskAccess(e.target.value as 'true' | 'false')}>
                    <option value="true">On: cactus-perm and the session's instructions</option>
                    <option value="false">Off</option>
                  </select>
                )}
              </Field>
            </div>
            <Field label="Escalation guard (-g)">
              {escalating.length > 0 && !noAws && (
                <div style={styles.guardWarning}>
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
                maxChars={config?.defaults.inline_policy_max_chars}
              />
            </Field>
            <Field label="Inline policy file for every profile (--policy-file PATH)">
              {(id) => <InlinePolicyInput id={id} value={globalPolicyFile} onChange={setGlobalPolicyFile} title="Inline policy for every profile" />}
            </Field>
          </Group>

          <Group title="Container">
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
            <label style={{ ...s.row, gap: 8, marginBottom: 12, cursor: 'pointer' }}>
              <input type="checkbox" checked={!launchIde} onChange={(e) => setLaunchIde(!e.target.checked)} />
              <span>Do not open the editor (<code style={s.mono}>--no-ide</code>)</span>
            </label>
          </Group>

          <Group title="Network">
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
                      configValue={config?.egress?.packages === false ? 'false' : 'true'}
                      options={[{ value: 'true', label: 'On' }, { value: 'false', label: 'Off' }]} />
                  )}
                </Field>
              )}
            </div>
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
          </Group>

          <Group title="Git">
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
            <Field label="Access (--git token=, ssh_key=)" hint="Tick which of the config's this session gets (Settings keeps them for every session).">
              {tokenHosts.length === 0 && !config?.git?.ssh_key && <span style={s.muted}>None in the config: pushes and private clones need a token (below, or in Settings).</span>}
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
          </Group>

          <Group title="Scans and budget">
            <div style={styles.grid2}>
              <Field label="Scan after the session, minutes (--scan after=)" hint="0: off. Also turns on the checks and the AI review of permission requests.">
                {(id) => <input id={id} style={s.input} type="number" min={0} step={1} placeholder={`from config: ${config?.analysis.auto_minutes || 'off'}`} value={reportAfter} onChange={(e) => setReportAfter(e.target.value)} />}
              </Field>
              <Field label="Live monitoring every, minutes (--scan every=)" hint="0: off, or 5-240. Alerts only on anomalies.">
                {(id) => <input id={id} style={s.input} type="number" min={0} step={1} placeholder={`from config: ${config?.analysis.monitor_minutes || 'off'}`} value={monitorEvery} onChange={(e) => setMonitorEvery(e.target.value)} />}
              </Field>
            </div>
            <div style={{ ...styles.note, marginBottom: 12 }}>
              {analysisOn ? 'They send' : 'When on, they send'} the session's chat and AWS activity to{' '}
              {analysisEngine === 'bedrock' ? 'Amazon Nova on Bedrock' : analysisEngine === 'codex' ? 'Codex, on its shared login' : 'Claude, on its shared login'}
              {' '}(<code style={s.mono}>analysis.engine: {analysisEngine}</code>
              {chosenAgents.length === 0 && analysisEngine !== 'bedrock' && ', since the session has no agent of its own'}).
              {chosenAgents.length === 0 && analysisEngine === 'claude' && <> That needs a Claude login from an earlier session, or <code style={s.mono}>~/.cactus/analyzer-token</code>.</>}
              {chosenAgents.length === 0 && analysisEngine === 'codex' && <> That needs a Codex login from an earlier session.</>}
            </div>
            <div style={styles.grid2}>
              <Field label="Token budget (-b tokens=)" hint={`The agents' tokens for this session; 0: none. ${enforce ? 'Over it the session stops (budget.enforce).' : 'Over it you are alerted.'}`}>
                {(id) => <input id={id} style={s.input} type="number" min={0} step={1000} placeholder={`from config: ${config?.budget?.agent_tokens ?? 'none'}`} value={tokenBudget} onChange={(e) => setTokenBudget(e.target.value)} />}
              </Field>
              <Field label="AWS budget, USD (-b aws=)" hint={monitorOn
                ? `An approximate estimate by live monitoring; 0: none. ${enforce ? 'Over it the AWS credentials are revoked (budget.enforce).' : 'Over it you are alerted.'}`
                : 'Estimated by live monitoring, which is off for this session: not checked.'}>
                {(id) => <input id={id} style={s.input} type="number" min={0} step={1} disabled={!monitorOn} placeholder={`from config: ${config?.budget?.aws_usd ?? 'none'}`} value={awsBudget} onChange={(e) => setAwsBudget(e.target.value)} />}
              </Field>
            </div>
            {monitorOn && (minutes(awsBudget) ?? config?.budget?.aws_usd ?? 0) > 0 && (
              <div style={{ ...styles.note, marginBottom: 12 }}>AWS budget: {AWS_ESTIMATE_WARNING}</div>
            )}
          </Group>

          <Group title="Command">
            <Field label="Config file (-c)" hint={`Default: ${config?.config_path || '~/.cactus/cactus.yaml'}`}>
              {(id) => <PathInput id={id} value={configPath} onChange={setConfigPath} mode="file" placeholder="(default)" title="Choose the config file" />}
            </Field>
            <Field label="Equivalent command">
              <pre style={s.pre}>{cliPreview}</pre>
            </Field>
          </Group>
        </div>
      )}

      {error && <div style={{ ...s.error, marginTop: 12 }}>{error}</div>}

      <div style={{ ...s.row, justifyContent: 'flex-end', marginTop: 12 }}>
        {onCancel && <Button onClick={onCancel} disabled={submitting}>Cancel</Button>}
        <Button kind="primary" type="submit" disabled={submitting || !options.workspace || (remote && (!task.trim() || !plan))}
          title={remote && !plan ? 'Check what is sent first' : undefined}>
          {submitting ? 'Starting…' : remote ? 'Start on the remote instance' : (submitLabel || 'Start session')}
        </Button>
      </div>

      {confirmCreate && (
        <Modal title="Create the workspace directory?" onClose={() => setConfirmCreate(null)} width={520}>
          <p style={{ fontSize: 14, marginBottom: 8 }}>
            <code style={{ ...s.mono, wordBreak: 'break-all' }}>{confirmCreate}</code> does not exist.
          </p>
          <p style={{ ...s.muted, marginBottom: 16 }}>
            It will be created, and the session starts on it.
          </p>
          <div style={{ ...s.row, justifyContent: 'flex-end' }}>
            <Button onClick={() => setConfirmCreate(null)} disabled={submitting}>Cancel</Button>
            <Button kind="primary" onClick={() => start(true)} disabled={submitting}>{submitting ? 'Starting…' : 'Create and start'}</Button>
          </div>
        </Modal>
      )}
    </form>
  );
}

/** A group of the advanced options, under a small heading. */
function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div style={{ marginBottom: 4 }}>
      <div style={{ fontSize: 13, fontWeight: 600, margin: '4px 0 8px', paddingBottom: 4, borderBottom: `1px solid ${colors.border}` }}>{title}</div>
      {children}
    </div>
  );
}

const styles: Record<string, CSSProperties> = {
  grid2: { display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 },
  grid3: { display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12 },
  guardWarning: {
    display: 'flex',
    gap: 8,
    alignItems: 'flex-start',
    fontSize: 13,
    lineHeight: 1.5,
    padding: '8px 10px',
    marginBottom: 10,
    borderRadius: 6,
    border: `1px solid ${LEVEL_COLORS.medium}`,
    backgroundColor: 'rgba(249, 115, 22, 0.08)',
  },
  experimental: {
    fontSize: 11,
    padding: '0 6px',
    borderRadius: 8,
    color: colors.onWarning,
    backgroundColor: colors.warning,
  },
  note: { fontSize: 12, color: colors.muted, lineHeight: 1.5 },
};
