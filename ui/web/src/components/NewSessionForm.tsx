/**
 * Start a session with the options `cactus start` takes:
 *
 *   workspace, -p PROFILE[=POLICY] (repeatable), --policy-file [PROFILE=]PATH,
 *   --role [PROFILE=]ROLE, --region, --ask-access, --escalation-guard,
 *   --extension, --tool, --yes (create the directory), --config.
 *
 * The form builds the same strings the CLI takes, so the backend applies the
 * CLI's own parsing and the "equivalent command" under Advanced is exact. A
 * workspace that does not exist is created only after a confirmation dialog.
 */

import { useEffect, useMemo, useState, type CSSProperties, type FormEvent } from 'react';
import * as api from '../api';
import type { AwsProfile, ConfigResponse, EgressMode, EscalationLevel, OrgList, StartSessionOptions } from '../types';
import { Button, Field, Modal, colors, s } from '../ui';
import { PathInput } from './PathPicker';
import { CUSTOM, ProfilePicker, type ProfileEntry } from './ProfilePicker';
import { EscalationSlider, LEVEL_COLORS } from './EscalationSlider';
import { ListEditor } from './ListEditor';
import { InlinePolicyInput } from './PolicyJsonModal';
import { cliCommand } from '../cli';

const EXTENSION_ID = /^[A-Za-z0-9][A-Za-z0-9-]{0,63}\.[A-Za-z0-9][A-Za-z0-9-]{0,63}$/;
const PACKAGE_NAME = /^[a-z0-9][a-z0-9+.-]{1,63}$/;
const SESSION_LEVELS: EscalationLevel[] = ['off', 'low', 'medium', 'high'];

interface NewSessionFormProps {
  onStarted: (sessionId: string) => void;
  /** Pre-fill the form from previous session options. */
  initialOptions?: Partial<StartSessionOptions>;
  /** Show a cancel button. */
  onCancel?: () => void;
  /** Custom label for the submit button. */
  submitLabel?: string;
}

export function NewSessionForm({ onStarted, initialOptions, onCancel, submitLabel }: NewSessionFormProps) {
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
  const [region, setRegion] = useState(initialOptions?.region || '');
  // Initialize from initialOptions if provided, otherwise will be set from config once loaded
  const [askAccess, setAskAccess] = useState<'true' | 'false'>(
    initialOptions?.ask_access === false ? 'false' : 'true'
  );
  const [escalation, setEscalation] = useState<EscalationLevel | null>(initialOptions?.escalation_guard || null);
  const [egress, setEgress] = useState<EgressMode | ''>(initialOptions?.egress || '');
  const [extensions, setExtensions] = useState<string[]>(initialOptions?.extensions || []);
  const [tools, setTools] = useState<string[]>(initialOptions?.tools || []);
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
        const [profile, policy] = perm.includes('=') ? perm.split('=', 2) : [perm, ''];
        // Check if this profile already exists
        const existing = newEntries.find((e) => e.name === profile);
        if (existing) {
          // Append policy to existing entry's custom
          if (policy && existing.policy === CUSTOM) {
            existing.custom = existing.custom ? `${existing.custom}, ${policy}` : policy;
          }
        } else {
          // Find role and inline file for this profile
          const roleEntry = roles.find((r) => r.startsWith(`${profile}=`));
          const role = roleEntry ? roleEntry.split('=', 2)[1] : '';
          const fileEntry = policyFiles.find((f) => f.startsWith(`${profile}=`));
          const inlineFile = fileEntry ? fileEntry.split('=', 2)[1] : '';
          
          newEntries.push({
            name: profile,
            pattern: false,
            policy: policy ? CUSTOM : '',
            custom: policy || '',
            inlineFile,
            role,
          });
        }
      }
      
      // Handle global role (without profile=)
      const globalRole = roles.find((r) => !r.includes('='));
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

  const options = useMemo<StartSessionOptions>(() => {
    const permissions: string[] = [];
    const policyFiles: string[] = [];
    const roles: string[] = [];
    for (const e of entries) {
      const policies = e.policy === '' ? [] : e.policy === CUSTOM ? e.custom.split(',').map((x) => x.trim()).filter(Boolean) : [e.policy];
      if (policies.length === 0) permissions.push(e.name);
      for (const p of policies) permissions.push(`${e.name}=${p}`);
      if (e.inlineFile.trim()) policyFiles.push(`${e.name}=${e.inlineFile.trim()}`);
      if (e.role.trim()) roles.push(`${e.name}=${e.role.trim()}`);
    }
    if (globalPolicyFile.trim()) policyFiles.push(globalPolicyFile.trim());
    if (roleName.trim()) roles.unshift(roleName.trim());
    return {
      workspace: workspace.trim(),
      permissions: noAws ? [] : permissions,
      no_aws: noAws,
      policy_files: noAws ? [] : policyFiles,
      roles,
      region: region.trim() || null,
      ask_access: askAccess === 'true',
      escalation_guard: escalation,
      egress: egress || null,
      extensions,
      tools,
      create_workspace: false,
      config_path: configPath.trim() || null,
      // '' asks for the main config alone; null would mean "the one selected in Settings".
      org: org ?? null,
    };
  }, [entries, noAws, workspace, roleName, region, askAccess, escalation, egress, extensions, tools, globalPolicyFile, configPath, org]);

  const cliPreview = useMemo(() => cliCommand(options, Boolean(confirmCreate)), [options, confirmCreate]);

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
      onStarted(result.session_id);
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

  return (
    <form onSubmit={submit} style={s.card}>
      <div style={{ ...s.row, justifyContent: 'space-between', alignItems: 'baseline' }}>
        <h3 style={s.h3}>Start a session</h3>
        <a href="#/docs/cli#starting-a-session" style={{ fontSize: 12, color: colors.primary }}>Guide →</a>
      </div>

      <Field label="Workspace directory" hint="The project folder opened in the container. A directory that does not exist yet is created after you confirm.">
        <PathInput value={workspace} onChange={setWorkspace} mode="dir" placeholder="/home/me/project" title="Choose the workspace" list="recent-workspaces" />
        <datalist id="recent-workspaces">
          {recent.map((w) => (
            <option key={w} value={w} />
          ))}
        </datalist>
      </Field>

      {orgs && orgs.orgs.length > 0 && (
        <Field label="Configuration (--org)" hint="The organization's settings are laid over the main config (profiles, role, logging account…). Change which one is preselected in Settings.">
          <select style={s.input} value={org ?? ''} onChange={(e) => setOrg(e.target.value)}>
            <option value="">Main config only</option>
            {orgs.orgs.map((o) => (
              <option key={o.name} value={o.name} disabled={!o.valid}>
                {o.name}{o.name === orgs.active ? ' (selected in Settings)' : ''}{o.valid ? '' : ' · invalid'}
              </option>
            ))}
          </select>
        </Field>
      )}

      <Field
        label="AWS profiles and session policies (-p)"
        hint={
          noAws
            ? 'No AWS credentials in this session: no role is assumed and ~/.aws is not mounted. The sandbox, the git review and the workspace still work.'
            : entries.length === 0
            ? `Nothing selected: the profiles from the config apply (${configProfiles}), each with its configured policy.`
            : 'Each selected profile becomes a container profile with the policy chosen here; the role stays the ceiling.'
        }
      >
        <label style={{ ...s.row, gap: 8, marginBottom: 8, cursor: 'pointer' }}>
          <input type="checkbox" checked={noAws} onChange={(e) => setNoAws(e.target.checked)} />
          <span>No AWS access (<code style={s.mono}>--no-aws</code>, same as <code style={s.mono}>-p none</code>)</span>
        </label>
        {!noAws && (
          <ProfilePicker hostProfiles={hostProfiles} entries={entries} onChange={setEntries} config={config} showAdvanced={showAdvanced} />
        )}
      </Field>

      <Button kind="link" onClick={() => setShowAdvanced((v) => !v)} style={{ paddingLeft: 0 }}>
        {showAdvanced ? '▾' : '▸'} Advanced
      </Button>
      {showAdvanced && (
        <div style={{ marginTop: 8, paddingLeft: 12, borderLeft: `2px solid ${colors.border}` }}>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr 1fr', gap: 12 }}>
            <Field label="IAM role, every profile (--role)">
              <input style={s.input} placeholder={config?.role_name || 'CactusAgentRole'} value={roleName} onChange={(e) => setRoleName(e.target.value)} />
            </Field>
            <Field label="Region (--region)">
              <input style={s.input} placeholder={config?.region || 'from profile'} value={region} onChange={(e) => setRegion(e.target.value)} />
            </Field>
            <Field label="Permission requests (--ask-access)">
              <select style={s.input} value={askAccess} onChange={(e) => setAskAccess(e.target.value as 'true' | 'false')}>
                <option value="true">On: managed CLAUDE.md + cactus-perm</option>
                <option value="false">Off</option>
              </select>
            </Field>
            <Field label="Network (--egress)">
              <select style={s.input} value={egress} onChange={(e) => setEgress(e.target.value as EgressMode | '')}>
                <option value="">From config ({config?.egress?.mode || 'open'})</option>
                <option value="open">Open</option>
                <option value="allowlist">Allowlist: AWS, model, VS Code, registries</option>
              </select>
            </Field>
          </div>

          <Field label="Escalation guard for this session's policy (--escalation-guard)">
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

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <Field label="VS Code extensions in the container (--extension)" hint="The config's extensions are always installed; add more for this session.">
              <ListEditor
                fixed={[...(config?.defaults.builtin_extensions || ['anthropic.claude-code', 'ms-vscode.live-server']), ...(config?.extensions || [])]}
                fixedTitle="Installed in every session (built in, or from the config)"
                value={extensions}
                onChange={setExtensions}
                placeholder="publisher.name, e.g. ms-python.python"
                pattern={EXTENSION_ID}
                hint="publisher.name"
              />
            </Field>
            <Field label="Tools in the image (--tool)" hint="Ubuntu packages baked into the tools image; a new set builds a new image once.">
              <ListEditor
                fixed={[...(config?.defaults.builtin_tools || ['aws-cli', 'terraform', 'git']), ...(config?.tools || [])]}
                fixedTitle="In every image (built in, or from the config)"
                value={tools}
                onChange={setTools}
                placeholder="package name, e.g. jq ripgrep"
                pattern={PACKAGE_NAME}
                hint="an Ubuntu package name"
              />
            </Field>
          </div>

          <Field label="Inline policy file for every profile (--policy-file PATH)">
            <InlinePolicyInput value={globalPolicyFile} onChange={setGlobalPolicyFile} title="Inline policy for every profile" />
          </Field>
          <Field label="Config file (--config)" hint={`Default: ${config?.config_path || '~/.cactus/cactus.yaml'}`}>
            <PathInput value={configPath} onChange={setConfigPath} mode="file" placeholder="(default)" title="Choose the config file" />
          </Field>

          <Field label="Equivalent command">
            <pre style={s.pre}>{cliPreview}</pre>
          </Field>
        </div>
      )}

      {error && <div style={{ ...s.error, marginTop: 12 }}>{error}</div>}

      <div style={{ ...s.row, justifyContent: 'flex-end', marginTop: 12 }}>
        {onCancel && <Button onClick={onCancel} disabled={submitting}>Cancel</Button>}
        <Button kind="primary" type="submit" disabled={submitting || !options.workspace}>
          {submitting ? 'Starting…' : (submitLabel || 'Start session')}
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

const styles: Record<string, CSSProperties> = {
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
};
