/**
 * Settings page: read and edit the configuration files.
 *
 * The selector at the top picks the file: the main config (~/.cactus/cactus.yaml)
 * or an organization's file, laid over it (its sections are merged key by key,
 * so it only says what differs: typically profiles, role and logging account).
 * It also creates a new organization file, deletes one, and marks the one that
 * sessions use when none is named (~/.cactus/active-org, which the CLI reads).
 *
 * The form edits the selected file's own mapping; a field the file does not set
 * shows the value that applies (from the main config for an organization, else
 * the built-in default). The raw tab edits the YAML text, comments included.
 */

import { useCallback, useEffect, useId, useState, type CSSProperties, type ReactNode } from 'react';
import * as api from '../api';
import type { AnalysisEngine, AuthMode, ConfigResponse, EscalationLevel, GitCredential, OrgList, PolicyRule, PolicySpec, ReportLevel, SessionEscalationLevel } from '../types';
import { Button, DefaultSelect, Field, PageHeader, colors, s } from '../ui';
import { ChannelSetup } from '../components/ChannelSetup';
import { InlinePolicyInput } from '../components/PolicyJsonModal';
import { EscalationSlider } from '../components/EscalationSlider';
import { BuiltInList, ListEditor } from '../components/ListEditor';
import { GitCredentialsEditor } from '../components/GitCredentialsEditor';
import { AWS_ESTIMATE_WARNING, builtinEgressHosts, builtinExtensions, deniedBy, editorHasOwnAi, LIFT_TITLE, LIFTED_TITLE } from '../defaults';

type Data = Record<string, unknown>;

const EXTENSION_ID = /^[A-Za-z0-9][A-Za-z0-9-]{0,63}\.[A-Za-z0-9][A-Za-z0-9-]{0,63}$/;
const PACKAGE_NAME = /^[a-z0-9][a-z0-9+.-]{1,63}$/;
const IAM_ACTION = /^[a-zA-Z0-9-]{1,64}:[a-zA-Z0-9]{1,128}$/;
// git.push_branches: a branch name or glob (config.py, PUSH_BRANCH_PATTERN).
const BRANCH_GLOB = /^[A-Za-z0-9._*?][A-Za-z0-9._/*?-]{0,199}$/;
// allowed_tools: a tool name as the agents' hooks give it, or a glob (config.py, AGENT_TOOL_PATTERN).
const TOOL_NAME = /^[A-Za-z0-9_.:*?[\]-]{1,128}$/;
// What switching the list on starts from: Claude Code's file and shell tools.
const STARTER_TOOLS = ['Read', 'Edit', 'Write', 'Glob', 'Grep', 'Bash', 'TodoWrite'];
const ORG_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const EGRESS_HOST = /^(\*\.)?[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)+$/;
const GIT_CONFIG_KEY = /^[A-Za-z][A-Za-z0-9-]*(\.[^\s\\"[\]]{1,128})?\.[A-Za-z][A-Za-z0-9-]*$/;
const MAIN = '';          // the selector's value for the main config
const NEW_ORG = '__new__'; // ... and for "+ New organization" (never an org name: those start with a letter or digit)

const MAIN_TEMPLATE = `# Cactus configuration. Every key is optional; see the documentation.
# profiles: [default]
# role_name: CactusAgentRole
# policies:
#   default:
#     managed: [ReadOnlyAccess]
`;

const ORG_TEMPLATE = `# Settings for this organization, laid over ~/.cactus/cactus.yaml:
# only what differs needs to be here (sections are merged key by key).

# profiles: ["acme-*"]
# role_name: CactusAgentRole

# The log archive account: with athena.enabled the activity report runs one
# query against the organizational trail there instead of calling CloudTrail
# LookupEvents in every member account.
# logging_account:
#   profile: acme-logging
#   region: eu-west-1
#   athena:
#     enabled: true

# The analyses on Amazon Nova instead of Claude (no Claude tokens):
# analysis:
#   engine: bedrock
#   profile: acme-ai
`;

/** The file's `escalation_guard` as a session level: a string, or the older {level, inline} mapping. */
function sessionLevel(value: unknown): SessionEscalationLevel | null {
  const isLevel = (v: unknown): v is SessionEscalationLevel => v === 'off' || v === 'low' || v === 'medium' || v === 'high';
  if (typeof value === 'string') return isLevel(value) ? value : null;
  const rec = asRecord(value);
  if (!('level' in rec) && !('inline' in rec)) return null;
  if (rec.inline === false) return 'off';
  return isLevel(rec.level) ? rec.level : null;
}

function asList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map(String);
  if (typeof value === 'string') return [value];
  return [];
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function isEmpty(value: unknown): boolean {
  return value === undefined || value === null || value === '' || (Array.isArray(value) && value.length === 0) ||
    (typeof value === 'object' && !Array.isArray(value) && Object.keys(value as object).length === 0);
}

/** `data` with `path` set to `value`; an empty value removes the key, and parents left empty go too. */
function setPath(data: Data, path: string[], value: unknown): Data {
  const [key, ...rest] = path;
  const next = { ...data };
  const child = rest.length ? setPath(asRecord(data[key]), rest, value) : value;
  if (isEmpty(child)) delete next[key];
  else next[key] = child;
  return next;
}

function getPath(data: Data, path: string[]): unknown {
  return path.reduce<unknown>((node, key) => asRecord(node)[key], data);
}

function parseList(text: string): string[] {
  return text.split(/[\n,]/).map((x) => x.trim()).filter(Boolean);
}

function spec(value: unknown): PolicySpec {
  const r = asRecord(value);
  return { managed: asList(r.managed), inline: typeof r.inline === 'string' ? r.inline : null };
}

export function SettingsPage() {
  const [orgs, setOrgs] = useState<OrgList | null>(null);
  const [selected, setSelected] = useState<string>(MAIN);
  const [newName, setNewName] = useState('');
  const [config, setConfig] = useState<ConfigResponse | null>(null);
  const [data, setData] = useState<Data>({});
  const [raw, setRaw] = useState('');
  const [tab, setTab] = useState<'form' | 'raw'>('form');
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);

  const org = selected === MAIN || selected === NEW_ORG ? null : selected;

  const loadOrgs = useCallback(async () => {
    try {
      setOrgs(await api.getOrgs());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to list the organizations');
    }
  }, []);

  const load = useCallback(async (name: string | null) => {
    try {
      const [cfg, file] = await Promise.all([api.getConfig(name), api.getConfigFile(name)]);
      setConfig(cfg);
      setData(cfg.file_data);
      setRaw(file.exists ? file.content : name ? ORG_TEMPLATE : MAIN_TEMPLATE);
      setDirty(false);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load configuration');
    }
  }, []);

  useEffect(() => { void loadOrgs(); }, [loadOrgs]);
  useEffect(() => { if (selected !== NEW_ORG) void load(org); }, [selected, org, load]);

  const choose = (value: string) => {
    if (dirty && !window.confirm('Discard the unsaved changes?')) return;
    setSaved(null);
    setError(null);
    setSelected(value);
  };

  const set = (path: string[], value: unknown) => {
    setDirty(true);
    setSaved(null);
    setData((d) => setPath(d, path, value));
  };

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      if (tab === 'form') {
        const cfg = await api.saveConfig(data, org);
        setConfig(cfg);
        setData(cfg.file_data);
        setRaw((await api.getConfigFile(org)).content);
      } else {
        const file = await api.saveConfigFile(raw, org);
        setRaw(file.content);
        const cfg = await api.getConfig(org);
        setConfig(cfg);
        setData(cfg.file_data);
      }
      setDirty(false);
      setSaved(`Saved to ${config?.config_path}`);
      void loadOrgs();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to save');
    } finally {
      setSaving(false);
    }
  };

  const run = async (what: () => Promise<void>) => {
    setError(null);
    setSaved(null);
    try {
      await what();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const create = () => run(async () => {
    const name = newName.trim();
    if (!ORG_NAME.test(name)) throw new Error('The name must be 1-64 characters of letters, digits, ".", "_" or "-".');
    if (orgs?.orgs.some((o) => o.name === name)) throw new Error(`${name} already exists.`);
    await api.saveConfigFile(ORG_TEMPLATE, name);
    await loadOrgs();
    setNewName('');
    setSelected(name);
    setSaved(`Created ${name}. Set what differs from the main config, then Save.`);
  });

  const use = (name: string | null) => run(async () => {
    setOrgs(await api.selectOrg(name));
    await load(org);
    setSaved(name ? `New sessions now use ${name} (laid over the main config).` : 'New sessions now use the main config alone.');
  });

  const remove = (name: string) => run(async () => {
    if (!window.confirm(`Delete the settings file of ${name}? This cannot be undone.`)) return;
    setOrgs(await api.deleteOrg(name));
    setDirty(false);
    setSelected(MAIN);
  });

  const active = orgs?.active ?? null;
  const inUse = selected === MAIN ? active === null : selected === active;

  return (
    <div>
      <PageHeader title="Settings" subtitle="What new sessions start with.">
        {selected !== NEW_ORG && (
          <>
            {/* Form or raw YAML: one control with two halves, the one shown pressed. */}
            <div style={styles.segmented}>
              <button type="button" aria-pressed={tab === 'form'} onClick={() => setTab('form')} style={{ ...styles.segment, ...(tab === 'form' ? styles.segmentOn : {}) }}>Form</button>
              <button type="button" aria-pressed={tab === 'raw'} onClick={() => setTab('raw')} style={{ ...styles.segment, ...(tab === 'raw' ? styles.segmentOn : {}) }}>Raw YAML</button>
            </div>
            <Button onClick={() => void load(org)} disabled={saving}>Reload</Button>
            <Button kind="primary" onClick={save} disabled={saving || !dirty}>{saving ? 'Saving…' : 'Save'}</Button>
          </>
        )}
      </PageHeader>

      {/* Which file: the main config or an organization's, and which one new sessions use. */}
      <div style={{ ...s.card, padding: '14px 18px' }}>
        <div style={{ ...s.row, flexWrap: 'wrap', gap: 12 }}>
          <label style={{ ...s.label, margin: 0 }} htmlFor="config-file">Configuration file</label>
          <select id="config-file" style={{ ...s.input, width: 280 }} value={selected} onChange={(e) => choose(e.target.value)}>
            <option value={MAIN}>Main config (cactus.yaml)</option>
            {orgs?.orgs.map((o) => (
              <option key={o.name} value={o.name}>{o.name} (organization){o.valid ? '' : ' · invalid'}</option>
            ))}
            <option value={NEW_ORG}>+ New organization…</option>
          </select>
          {selected !== NEW_ORG && (inUse ? (
            <span style={{ ...s.badge, backgroundColor: colors.primaryBg, color: colors.primary }}>✓ used by new sessions</span>
          ) : (
            <Button small onClick={() => use(org)}>Use for new sessions</Button>
          ))}
          {org && <Button small kind="danger" onClick={() => remove(org)}>Delete</Button>}
        </div>
        {selected === NEW_ORG ? (
          <div style={{ ...s.row, marginTop: 12, alignItems: 'flex-end' }}>
            <div style={{ flex: 1 }}>
              <Field label="Name of the organization" hint={`Letters, digits, '.', '_' or '-'. It becomes <name>.yaml in ${orgs?.orgs_dir ?? '~/.cactus/orgs'}.`}>
                {(id) => <input id={id} style={{ ...s.input, ...s.mono }} value={newName} placeholder="acme" autoFocus
                  onChange={(e) => setNewName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') void create(); }} />}
              </Field>
            </div>
            <div style={{ marginBottom: 14 }}><Button kind="primary" onClick={create} disabled={!newName.trim()}>Create</Button></div>
          </div>
        ) : (
          <div style={{ ...s.hint, marginTop: 8 }}>
            <span style={s.mono}>{config?.config_path}</span>
            {config && !config.config_exists && ' (not created yet: the values shown apply)'}
            {org
              ? ' · Laid over the main config: set only what differs; a field left empty shows the value that applies.'
              : active
                ? ` · New sessions use it with ${active}'s file laid over it.`
                : ' · A field left empty shows the built-in default.'}
          </div>
        )}
      </div>

      {error && <div style={s.error}>{error}</div>}
      {saved && <div style={s.success}>{saved}</div>}

      {selected === NEW_ORG ? null : !config ? (
        <div style={s.empty}>Loading configuration…</div>
      ) : tab === 'raw' ? (
        <div style={s.card}>
          <textarea
            aria-label="Raw YAML"
            style={{ ...s.input, ...s.mono, minHeight: 480, resize: 'vertical' }}
            value={raw}
            spellCheck={false}
            onChange={(e) => { setRaw(e.target.value); setDirty(true); setSaved(null); }}
          />
          <div style={s.hint}>Validated like the file is on load before it is written. Known keys: {config.defaults.known_keys.join(', ')}.</div>
        </div>
      ) : (
        <ConfigForm config={config} data={data} org={org} set={set} />
      )}
    </div>
  );
}

function ConfigForm({ config, data, org, set }: {
  config: ConfigResponse;
  data: Data;
  org: string | null;
  set: (path: string[], value: unknown) => void;
}) {
  const d = config.defaults;
  const la = config.logging_account;
  const rulesId = useId(); // each rule's match label points at `${rulesId}${index}`
  const policies = asRecord(data.policies);
  const defaultSpec = 'default' in policies ? (policies.default === null ? null : spec(policies.default)) : config.policies.default;
  const rules: PolicyRule[] = (Array.isArray(policies.rules) ? (policies.rules as unknown[]) : []).map((r) => {
    const rec = asRecord(r);
    return { match: asList(rec.match), ...spec(rec) };
  });
  const auth = asRecord(data.auth);
  const bedrockMode = (typeof data.auth === 'string' ? data.auth : auth.mode ?? config.auth.mode) === 'bedrock';
  // The agents and the editor the form's values give (the file's, else what applies), for the lists that follow them.
  const fileAgents = Array.isArray(data.agent) ? asList(data.agent) : typeof data.agent === 'string' && data.agent
    ? data.agent.split(',').map((a) => a.trim()).filter(Boolean) : [];
  const ide = typeof data.ide === 'string' && data.ide ? data.ide : config.ide;
  // `agent: none` (or []): the editor's own AI only. Not set: none with Cursor and Kiro, else Claude Code.
  const fileNone = (Array.isArray(data.agent) && data.agent.length === 0) || fileAgents.join(',') === 'none';
  const ownAi = editorHasOwnAi(d, ide);
  const defaultAgentList = ownAi ? [] : ['claude-code'];
  const agents = fileNone ? [] : fileAgents.length ? fileAgents : defaultAgentList;
  // Unless the file names one, the analyses run on Nova when it names Nova's profile, else on the
  // agents' own CLI, which signs in as they do (also on Bedrock): the sign-in does not choose.
  const analysisEngine = String(getPath(data, ['analysis', 'engine'])
    ?? (getPath(data, ['analysis', 'profile']) ? 'bedrock'
      : agents.includes('claude-code') || !agents.includes('codex') ? 'claude' : 'codex'));
  const toggleAgent = (value: string, on: boolean) => {
    const next = on ? [...agents.filter((a) => a !== value), value] : agents.filter((a) => a !== value);
    // One agent is written as a name, several as a list, none as `none`; the editor's default is left unset.
    set(['agent'], next.join(',') === defaultAgentList.join(',') ? undefined
      : next.length === 0 ? 'none' : next.length === 1 ? next[0] : next);
  };
  const egressBuiltin = builtinEgressHosts(d, agents, ide, bedrockMode,
    (getPath(data, ['egress', 'packages']) ?? config.egress.packages) !== false);
  // A built-in host taken back is still a `deny` entry, shown once: struck in egress.allow, where ↺ gives it back.
  const shownInDeny = (h: string) => !egressBuiltin.includes(h);
  const egressDeny = asList(getPath(data, ['egress', 'deny']));
  const egressUndeny = asList(getPath(data, ['egress', 'undeny']));
  // `egress: allowlist` is short for {mode: allowlist}: a key set here keeps the mode.
  const setEgress = (key: string, value: unknown) =>
    set(['egress'], { ...(typeof data.egress === 'string' ? { mode: data.egress } : asRecord(data.egress)), [key]: value });
  const egressMode = String(getPath(data, ['egress', 'mode']) ?? (typeof data.egress === 'string' ? data.egress : config.egress.mode));
  const athenaOn = (getPath(data, ['logging_account', 'athena', 'enabled']) ?? la.athena.enabled) === true;
  // The AWS budget is estimated by live monitoring only.
  const monitorOn = Number(getPath(data, ['analysis', 'monitor_minutes']) ?? config.analysis.monitor_minutes) > 0;
  const aws = (getPath(data, ['budget', 'aws_usd']) ?? config.budget.aws_usd) != null;
  // What an unset analysis.engine means here: the main config's choice for an
  // organization's file, else Nova when Nova's profile is set, else the session's agent (on Bedrock with auth bedrock).
  const fileEngine = getPath(data, ['analysis', 'engine']) as AnalysisEngine | undefined;
  const inherited = org && !fileEngine ? config.analysis.engine_preference as AnalysisEngine | null : null;
  const engineDefault = inherited ? `${ENGINE_LABELS[inherited]}, from the main config`
    : getPath(data, ['analysis', 'profile']) ? 'Amazon Nova, as analysis.profile is set'
      : bedrockMode ? "The session's agent, on Amazon Bedrock" : "The session's agent";
  const setPolicies = (patch: Record<string, unknown>) => set(['policies'], { ...policies, ...patch });
  const setRules = (next: PolicyRule[]) =>
    setPolicies({ rules: next.map((r) => ({ match: r.match, managed: r.managed, ...(r.inline ? { inline: r.inline } : {}) })) });

  /**
   * A text field: the file's value, or the value that applies as the placeholder.
   * It and `bool` are a Field's children: given the id its label points at.
   */
  const text = (path: string[], placeholder: unknown, props: { mono?: boolean; type?: string } = {}) => (id: string) => {
    const value = getPath(data, path);
    return (
      <input
        id={id}
        type={props.type || 'text'}
        style={{ ...s.input, ...(props.mono ? s.mono : {}) }}
        value={value == null ? '' : String(value)}
        placeholder={placeholder == null || placeholder === '' ? '' : String(placeholder)}
        onChange={(e) => set(path, props.type === 'number' ? (e.target.value === '' ? undefined : Number(e.target.value)) : e.target.value)}
      />
    );
  };
  const bool = (path: string[], effective: boolean) => (id: string) => (
    <BoolSelect id={id} value={getPath(data, path) as boolean | undefined} effective={effective} onChange={(v) => set(path, v)} />
  );

  return (
    <>
      {/* The sections' links stay at the top of the window while the form scrolls under them. */}
      <nav aria-label="Sections" style={styles.sectionNav}>
        {SECTIONS.map(([id, title, , label], i) => (
          <a key={id} href={`#/settings`} onClick={(e) => { e.preventDefault(); document.getElementById(id)?.scrollIntoView({ block: 'start' }); }}
            className="section-link" style={styles.sectionLink} title={title}>
            <span style={{ color: colors.faint }}>{i + 1}.</span> {label}
          </a>
        ))}
      </nav>

      <Section n={1}>
        <div style={GRID}>
          <Field label="profiles" hint="Host profiles (names or globs), one per line. An empty list in the file means no AWS.">
            {(id) => <textarea id={id} style={{ ...s.input, ...s.mono, minHeight: 80 }} value={asList(data.profiles).join('\n')} placeholder={config.profiles.join('\n')} onChange={(e) => set(['profiles'], parseList(e.target.value))} />}
          </Field>
          <Field label="role_name" hint="The role assumed in every account: the ceiling of every session.">{text(['role_name'], config.role_name)}</Field>
        </div>
        <More>
          <div style={GRID}>
            <Field label="default_profile" hint="Also the container's [default].">
              {text(['default_profile'], config.default_profile || 'none')}
            </Field>
            <Field label="region" hint="For the STS calls; empty = each profile's.">{text(['region'], config.region || 'from profile')}</Field>
          </div>
          <Field label="roles" hint="Profile glob → role name, first match wins, for accounts whose role has another name.">
            <KeyValueEditor value={asRecord(data.roles) as Record<string, string>} keyLabel="Profile glob" keyPlaceholder="net-*"
              valueLabel="Role name" valuePlaceholder="CactusNetworkAdmin" onChange={(v) => set(['roles'], v)} />
          </Field>
          <Field label="no_role" hint="Profiles that assume a role of their own account with the session policy, instead of the cactus role: the one they switch to (role_arn, from their source_profile), or the role named here, assumed from the source profile named here (an SSO profile then stands for its account). First match wins. No ceiling but that role's own policy: not recommended (docs: Using the terminal, Without the cactus role).">
            {(id) => (
              <>
                <label style={{ ...s.checkbox, marginBottom: 8 }}>
                  <input type="checkbox" checked={data.no_role === true} onChange={(e) => set(['no_role'], e.target.checked ? true : undefined)} />
                  Every profile
                </label>
                {data.no_role !== true && (
                  <NoRoleEditor id={id} value={data.no_role} onChange={(v) => set(['no_role'], v.length ? v : undefined)} />
                )}
              </>
            )}
          </Field>
        </More>
      </Section>

      <Section n={2}>
        <Field label="policies.default" hint="For a profile no rule matches. Without one such a profile gets no credentials.">
          <label style={{ ...s.checkbox, marginBottom: 8 }}>
            <input type="checkbox" checked={defaultSpec !== null} onChange={(e) => setPolicies({ default: e.target.checked ? { managed: d.policies.default.managed } : null })} />
            Provide a default policy
          </label>
          {defaultSpec !== null && (
            <SpecEditor value={defaultSpec} placeholderManaged={d.policies.default.managed.join('\n')} onChange={(v) => setPolicies({ default: { managed: v.managed, ...(v.inline ? { inline: v.inline } : {}) } })} />
          )}
        </Field>
        <Field label="policies.rules" hint="First match wins. Managed policies: readonly, poweruser, a name or an ARN; inline: a JSON file.">
          {rules.map((rule, i) => (
            <div key={i} style={{ border: `1px solid ${colors.border}`, borderRadius: 6, padding: 10, marginBottom: 8 }}>
              <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 6 }}>
                <strong style={{ fontSize: 13 }}>Rule {i + 1}</strong>
                <Button small kind="danger" onClick={() => setRules(rules.filter((_, j) => j !== i))}>Remove</Button>
              </div>
              <label htmlFor={`${rulesId}${i}`} style={s.label}>match (profile globs, comma separated)</label>
              <input id={`${rulesId}${i}`} style={{ ...s.input, marginBottom: 8 }} value={rule.match.join(', ')} placeholder="dev-*, sandbox" onChange={(e) => setRules(rules.map((r, j) => (j === i ? { ...r, match: parseList(e.target.value) } : r)))} />
              <SpecEditor value={rule} onChange={(v) => setRules(rules.map((r, j) => (j === i ? { ...r, ...v } : r)))} />
            </div>
          ))}
          <Button small onClick={() => setRules([...rules, { match: [], managed: [], inline: null }])}>+ Add rule</Button>
        </Field>
        <Field label="escalation_guard" hint="Denies added to every session policy; a session can pick another level. Raised to medium on its own for a profile that can escalate through IAM.">
          <EscalationSlider
            value={sessionLevel(data.escalation_guard)}
            onChange={(v: EscalationLevel | null) => set(['escalation_guard'], v ?? '')}
            levels={d.escalation_levels}
            defaultLevel={config.escalation_guard.level}
            costs={d.escalation_costs}
            maxChars={d.inline_policy_max_chars}
          />
        </Field>
      </Section>

      <Section n={3}>
        <div style={GRID}>
          <Field label="ask_access" hint="cactus-perm in the container, and the session's instructions to the agent.">
            {bool(['ask_access'], config.ask_access)}
          </Field>
          <Field label="editor" hint="Opens to edit a request from the terminal.">
            {text(['editor'], config.editor || '$VISUAL / $EDITOR / nano / vi')}
          </Field>
        </div>
        <More title="IAM Access Analyzer checks">
          <div style={{ ...s.hint, marginBottom: 8 }}>
            Advice shown with a request, never a decision. They run only when the scan after a session is on (<span style={s.mono}>analysis.auto_minutes</span> above 0).
            {!config.analysis.auto_minutes && <strong> Currently off.</strong>}
          </div>
          <div style={GRID}>
            <Field label="policy_validation.validate" hint="ValidatePolicy (free).">
              {bool(['policy_validation', 'validate'], config.policy_validation.validate)}
            </Field>
            <Field label="policy_validation.auto_fix" hint="Offer the corrected policy.">
              {bool(['policy_validation', 'auto_fix'], config.policy_validation.auto_fix)}
            </Field>
            <Field label="policy_validation.check_access_not_granted" hint="Check the critical actions (billed).">
              {bool(['policy_validation', 'check_access_not_granted'], config.policy_validation.check_access_not_granted)}
            </Field>
          </div>
          <Field label="policy_validation.critical_actions" hint="service:Action, no wildcards, at most 100.">
            {(id) => <ListEditor
              id={id}
              fixed={[]}
              value={asList(getPath(data, ['policy_validation', 'critical_actions']))}
              onChange={(v) => set(['policy_validation', 'critical_actions'], v)}
              placeholder={`e.g. ${config.policy_validation.critical_actions.slice(0, 2).join(', ')}`}
              emptyLabel={`not set here: ${config.policy_validation.critical_actions.length} built-in actions apply`}
              pattern={IAM_ACTION}
              hint="service:Action"
            />}
          </Field>
        </More>
      </Section>

      <Section n={4}>
        <div style={GRID}>
          <Field label="agent" hint={`${fileAgents.length || fileNone ? '' : `Not set: ${ownAi ? `none, ${ide}'s own AI` : 'Claude Code'}. `}None ticked: the editor's own AI (Cursor, Kiro). The first ticked is the primary one.`}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14, paddingTop: 6 }}>
              {(d.agents || []).map((a) => (
                <label key={a.value} style={{ ...s.checkbox, fontSize: 13 }}>
                  <input type="checkbox" checked={agents.includes(a.value)} onChange={(e) => toggleAgent(a.value, e.target.checked)} />
                  {a.label}{a.experimental ? ' (experimental)' : ''}
                </label>
              ))}
            </div>
          </Field>
          <Field label="ide" hint="Its command (code, cursor, kiro) must be on the PATH.">
            {(id) => (
              <DefaultSelect id={id} value={String(data.ide ?? '')} onChange={(v) => set(['ide'], v || undefined)} configValue={d.ide} defaultTag="default"
                options={(d.ides || []).map((i) => ({ value: i.value, label: `${i.label}${i.experimental ? ' (experimental)' : ''}` }))} />
            )}
          </Field>
          <Field label="auth.mode" hint="login: the agent's own sign-in. bedrock: Amazon Bedrock through a profile you prepared.">
            {(id) => (
              <select id={id} style={s.input} value={String(getPath(data, ['auth', 'mode']) ?? (typeof data.auth === 'string' ? data.auth : config.auth.mode))}
                onChange={(e) => set(['auth'], { ...asRecord(data.auth), mode: e.target.value })}>
                {d.auth_modes.map((m: AuthMode) => <option key={m} value={m}>{m}</option>)}
              </select>
            )}
          </Field>
        </div>
        {bedrockMode && (
          <div style={GRID}>
            <Field label="auth.agent_profile" hint="Host profile for the agent; its temporary credentials reach the container.">
              {/* A file that still says claude_profile keeps its key. */}
              {text(['auth', auth.claude_profile !== undefined && auth.agent_profile === undefined ? 'claude_profile' : 'agent_profile'],
                config.auth.agent_profile || 'required', { mono: true })}
            </Field>
            <Field label="auth.region" hint="Empty = the profile's.">
              {text(['auth', 'region'], config.auth.region || 'from profile')}
            </Field>
            <Field label="auth.model" hint="Optional model or inference profile id.">
              {text(['auth', 'model'], config.auth.model || "the agent's default", { mono: true })}
            </Field>
          </div>
        )}
        <div style={GRID}>
          <Field label="extensions" hint="Installed in every container (publisher.name). Hover Live Preview and click ✕ to leave it out.">
            {(id) => <BuiltInList id={id} fixed={builtinExtensions(d, agents, ide)} fixedTitle="Built in, for the agents and the editor above"
              removable={d.removable_extensions || []} list={asList(data.extensions)} onChange={(v) => set(['extensions'], v)}
              placeholder="e.g. ms-python.python" pattern={EXTENSION_ID} hint="publisher.name" />}
          </Field>
          <Field label="tools" hint="Ubuntu packages in the tools image; a new set builds a new image once. Hover aws-cli or terraform and click ✕ to leave it out.">
            {(id) => <BuiltInList id={id} fixed={d.builtin_tools} fixedTitle="Built in" removable={d.removable_tools || []}
              list={asList(data.tools)} onChange={(v) => set(['tools'], v)}
              placeholder="e.g. jq" pattern={PACKAGE_NAME} hint="an Ubuntu package name" />}
          </Field>
        </div>
        <More>
          <div style={GRID}>
            <Field label="agent_cli" hint="Also install the agents' CLI in the image (the extensions need none).">
              {bool([data.claude_cli !== undefined && data.agent_cli === undefined ? 'claude_cli' : 'agent_cli'], config.agent_cli)}
            </Field>
          </div>
        </More>
        <More title="Model and effort, by agent">
          <div style={{ ...s.hint, marginTop: 0, marginBottom: 8 }}>
            What each one starts with; empty: its own default. Claude Code and Codex take them in every session; Kiro's
            and Cursor's in remote sessions (Cursor picks the effort with the model's variant).
          </div>
          <div style={GRID}>
            {d.model_agents.map((agent) => (
              <Field key={agent} label={`models.${agent}`} hint="Model id, then effort.">
                {(id) => (
                  <div style={{ ...s.row, gap: 6 }}>
                    <input id={id} style={{ ...s.input, ...s.mono }} placeholder="default"
                      value={String(getPath(data, ['models', agent, 'model']) ?? '')}
                      onChange={(e) => set(['models', agent, 'model'], e.target.value || undefined)} />
                    <select aria-label={`models.${agent}.effort`} style={{ ...s.input, maxWidth: 110 }}
                      value={String(getPath(data, ['models', agent, 'effort']) ?? '')}
                      onChange={(e) => set(['models', agent, 'effort'], e.target.value || undefined)}>
                      <option value="">default</option>
                      {d.effort_levels.map((level) => <option key={level} value={level}>{level}</option>)}
                    </select>
                  </div>
                )}
              </Field>
            ))}
          </div>
        </More>
      </Section>

      <Section n={5}>
        <Sub title="Network">
          <div style={GRID}>
            <Field label="egress.mode" hint="open: anything is reachable. allowlist: HTTPS to the hosts below only, through the session's proxy.">
              {(id) => (
                <select id={id} style={s.input} value={egressMode} onChange={(e) => setEgress('mode', e.target.value)}>
                  {d.egress_modes.map((m: string) => <option key={m} value={m}>{m}</option>)}
                </select>
              )}
            </Field>
            <Field label="egress.packages" hint="PyPI, npm and the Terraform registry.">
              {bool(['egress', 'packages'], config.egress.packages)}
            </Field>
            <Field label="egress.analysis" hint="Confine the analysis sandbox to the model's API (always on with auth: bedrock).">
              {bool(['egress', 'analysis'], config.egress.analysis)}
            </Field>
          </div>
          <More title={egressMode === 'allowlist' ? 'Allowlist hosts' : 'Allowlist hosts (for sessions started with allowlist)'} open={egressMode === 'allowlist'}>
            <Field label="egress.allow" hint="Extra hosts: example.com or *.example.com; only these may resolve to private addresses. Hover a built-in host and click ✕ to deny it.">
              {(id) => <ListEditor id={id} fixed={egressBuiltin} fixedTitle="Built in, for the agents and the editor above"
                takeBack={egressBuiltin} struck={(h) => deniedBy(h, egressDeny)}
                onTakeBack={(h) => setEgress('deny', [...egressDeny, h])}
                restorable={() => true} onRestore={(h) => setEgress('deny', egressDeny.filter((x) => !deniedBy(h, [x])))}
                value={asList(getPath(data, ['egress', 'allow']))} onChange={(v) => setEgress('allow', v)}
                placeholder="registry.example.com or *.example.com" pattern={EGRESS_HOST} hint="a host name or *.domain" />}
            </Field>
            <Field label="egress.deny" hint="Checked first, so it wins over allow. Built in: endpoints anyone can own under amazonaws.com (the AWS APIs stay reachable); ✕ lifts one (egress.undeny).">
              {(id) => <ListEditor id={id} fixed={d.egress_builtin.denied} fixedTitle={BUILTIN_DENY_TITLE} value={egressDeny.filter(shownInDeny)}
                onChange={(v) => setEgress('deny', [...new Set([...egressDeny.filter((h) => !shownInDeny(h)), ...v])])}
                takeBack={d.egress_builtin.denied} takeBackTitle={LIFT_TITLE} struckTitle={LIFTED_TITLE}
                struck={(e) => egressUndeny.includes(e)} onTakeBack={(e) => setEgress('undeny', [...egressUndeny, e])}
                restorable={() => true} onRestore={(e) => setEgress('undeny', egressUndeny.filter((x) => x !== e))}
                placeholder="marketplace.visualstudio.com" pattern={EGRESS_HOST} hint="a host name or *.domain" />}
            </Field>
          </More>
        </Sub>
        <Sub title="Git">
          <div style={GRID}>
            <Field label="git.identity" hint="host: user.name and user.email from your git config.">
              {(id) => (
                <select id={id} style={s.input} value={gitIdentity(data.git, config.git.identity)}
                  onChange={(e) => set(['git', 'identity'], e.target.value === 'set'
                    ? { name: config.git.name || '', email: config.git.email || '' } : e.target.value)}>
                  <option value="host">host</option>
                  <option value="none">none</option>
                  <option value="set">set</option>
                </select>
              )}
            </Field>
            {gitIdentity(data.git, config.git.identity) === 'set' && <>
              <Field label="git.identity.name">{text(['git', 'identity', 'name'], config.git.name || '')}</Field>
              <Field label="git.identity.email">{text(['git', 'identity', 'email'], config.git.email || '', { mono: true })}</Field>
            </>}
          </div>
          <Field label="git.credentials" hint="A token file (mode 0600) per host and the owner/repo globs it is for; empty = every repository. The container can read it: use a fine-grained token.">
            <GitCredentialsEditor value={(getPath(data, ['git', 'credentials']) as GitCredential[] | undefined) ?? []}
              onChange={(v) => set(['git', 'credentials'], v)} />
          </Field>
          <div style={GRID}>
            <Field label="git.clone" hint="The container gets a copy of the repository, never the workspace; the agent asks for a branch to be pushed back, and you see its diff first.">
              {bool(['git', 'clone'], !!config.git.clone)}
            </Field>
            <Field label="git.push_branches" hint="The branches the agent may have pushed back (globs); a branch is created or fast-forwarded, never the one checked out.">
              {(id) => <ListEditor id={id} fixed={[]} value={asList(getPath(data, ['git', 'push_branches']))}
                onChange={(v) => set(['git', 'push_branches'], v.length ? v : undefined)}
                placeholder="agent/*" emptyLabel={`not set here: ${(config.git.push_branches || []).join(', ')}`}
                pattern={BRANCH_GLOB} hint="a branch name or glob" />}
            </Field>
          </div>
          <More>
            <Field label="git.host_config" hint="Keys of your global git config to carry over. Keys that run a command or hand out credentials are refused.">
              {(id) => <ListEditor id={id} fixed={['user.name', 'user.email']} fixedTitle="Always copied with identity: host"
                value={asList(getPath(data, ['git', 'host_config']))} onChange={(v) => set(['git', 'host_config'], v)}
                placeholder="pull.rebase" pattern={GIT_CONFIG_KEY} hint="a git config key, section.name" />}
            </Field>
            <Field label="git.ssh_key" hint="A deploy key for SSH-only remotes, readable in the container; tokens are preferred.">
              {text(['git', 'ssh_key'], config.git.ssh_key || 'none', { mono: true })}
            </Field>
          </More>
        </Sub>
      </Section>

      <Section n={6}>
        <div style={{ ...s.hint, marginBottom: 8 }}>
          Both send the session's chat and AWS activity to a model, so both are off by default.
        </div>
        <Sub title="When">
          <div style={GRID}>
            <Field label="analysis.auto_minutes" hint="Scan that many minutes after a session ends (cactus scan); also turns on the checks on requests. 0 = off.">
              {text(['analysis', 'auto_minutes'], config.analysis.auto_minutes || '0 (off)', { type: 'number' })}
            </Field>
            <Field label="analysis.monitor_minutes" hint="Live review every N minutes (5-240), alerting only on anomalies. 0 = off.">
              {text(['analysis', 'monitor_minutes'], config.analysis.monitor_minutes || '0 (off)', { type: 'number' })}
            </Field>
            <Field label="analysis.level" hint="low also reads read events: slower, costlier.">
              {(id) => (
                <select id={id} style={s.input} value={String(getPath(data, ['analysis', 'level']) ?? config.analysis.level)} onChange={(e) => set(['analysis', 'level'], e.target.value)}>
                  {d.analysis_levels.map((l: ReportLevel) => <option key={l} value={l}>{l}</option>)}
                </select>
              )}
            </Field>
            <Field label="analysis.notify" hint="Notify when a finding is dangerous.">
              {bool(['analysis', 'notify'], config.analysis.notify)}
            </Field>
          </div>
        </Sub>
        <Sub title="Budget">
          <div style={{ ...s.hint, marginTop: 0, marginBottom: 8 }}>
            An indicative limit per session, none by default. Tokens are counted on this machine from the recorded
            chat; the AWS spend is estimated by live monitoring, in the same model call.
            {aws && !monitorOn && <strong> Live monitoring is off: the AWS budget would not be checked.</strong>}
          </div>
          {aws && <div style={{ ...s.hint, marginTop: 0, marginBottom: 8, color: colors.warning }}>AWS budget: {AWS_ESTIMATE_WARNING}</div>}
          <div style={GRID}>
            <Field label="budget.agent_tokens" hint="The agents' tokens per session (input, cache writes, output). Empty = none.">
              {text(['budget', 'agent_tokens'], config.budget.agent_tokens ?? 'none', { type: 'number' })}
            </Field>
            <Field label="budget.aws_usd" hint="Approximate AWS spend per session, in US dollars, estimated by live monitoring (needs analysis.monitor_minutes). Empty = none.">
              {text(['budget', 'aws_usd'], config.budget.aws_usd ?? 'none', { type: 'number' })}
            </Field>
            <Field label="budget.pricing_profile" hint="Host profile allowed pricing:GetProducts, for exact resource prices. Empty = the session's own profiles; without the permission, EC2 comes from the public pricing data and the model estimates the rest.">
              {text(['budget', 'pricing_profile'], config.budget.pricing_profile || "the session's profiles", { mono: true })}
            </Field>
            <Field label="budget.enforce" hint="Over the budget: stop the session (tokens), revoke its AWS credentials (AWS). Off: you are alerted and decide.">
              {bool(['budget', 'enforce'], config.budget.enforce)}
            </Field>
          </div>
        </Sub>
        <Sub title="Model">
          <div style={GRID}>
            <Field label="analysis.engine" hint={ENGINE_HINT}>
              {(id) => (
                <DefaultSelect id={id} value={String(getPath(data, ['analysis', 'engine']) ?? '')} onChange={(v) => set(['analysis', 'engine'], v || undefined)}
                  configValue={null} configLabel={engineDefault} defaultTag="default"
                  options={d.analysis_engines.map((m: AnalysisEngine) => ({ value: m, label: ENGINE_LABELS[m] }))} />
              )}
            </Field>
            {analysisEngine === 'bedrock' && <>
              <Field label="analysis.profile" hint="Host profile with bedrock:InvokeModel; never reaches a container.">
                {text(['analysis', 'profile'], config.analysis.profile || 'required', { mono: true })}
              </Field>
              <Field label="analysis.region" hint="Empty = region, then the profile's.">
                {text(['analysis', 'region'], config.analysis.region || 'from profile')}
              </Field>
            </>}
          </div>
        </Sub>
        <Sub title="CloudTrail events">
          <div style={GRID}>
            <Field label="Source" hint="For every engine. Athena queries the organization trail in the log archive account once, instead of LookupEvents in each account. Usually set in an organization's file; cactus setup writes it.">
              {(id) => (
                <select id={id} style={s.input} value={athenaOn ? 'athena' : 'lookup'}
                  onChange={(e) => set(['logging_account', 'athena', 'enabled'], e.target.value === 'athena' ? true : (la.athena.enabled ? false : undefined))}>
                  <option value="lookup">LookupEvents in each account, with your profiles</option>
                  <option value="athena">Athena on the organization trail</option>
                </select>
              )}
            </Field>
            {athenaOn && <>
              <Field label="logging_account.profile" hint="Host profile of the log archive account.">{text(['logging_account', 'profile'], la.profile || 'required', { mono: true })}</Field>
              <Field label="logging_account.region">{text(['logging_account', 'region'], la.region || 'from profile')}</Field>
            </>}
          </div>
          {athenaOn && (
            <More title="Athena table and workgroup (written by cactus setup)">
              <div style={GRID}>
                <Field label="athena.database">{text(['logging_account', 'athena', 'database'], la.athena.database, { mono: true })}</Field>
                <Field label="athena.table">{text(['logging_account', 'athena', 'table'], la.athena.table, { mono: true })}</Field>
                <Field label="athena.workgroup">{text(['logging_account', 'athena', 'workgroup'], la.athena.workgroup, { mono: true })}</Field>
                <Field label="athena.output_location" hint="s3:// URI; empty = the workgroup's.">{text(['logging_account', 'athena', 'output_location'], la.athena.output_location || "the workgroup's", { mono: true })}</Field>
                <Field label="athena.timeout_seconds">{text(['logging_account', 'athena', 'timeout_seconds'], la.athena.timeout_seconds, { type: 'number' })}</Field>
                <Field label="athena.organization_id" hint="For cactus setup.">{text(['logging_account', 'athena', 'organization_id'], la.athena.organization_id || 'o-…', { mono: true })}</Field>
                <Field label="athena.cloudtrail_bucket" hint="For cactus setup.">{text(['logging_account', 'athena', 'cloudtrail_bucket'], la.athena.cloudtrail_bucket || '', { mono: true })}</Field>
                <Field label="athena.cloudtrail_prefix">{text(['logging_account', 'athena', 'cloudtrail_prefix'], la.athena.cloudtrail_prefix || 'none', { mono: true })}</Field>
              </div>
            </More>
          )}
        </Sub>
      </Section>

      <Section n={7}>
        <div style={{ ...s.hint, marginBottom: 8 }}>
          Sessions on an EC2 instance that go on while this computer is off. A profile, a subnet with a way out
          and an instance profile with Systems Manager are enough. With Cursor or Kiro and no agent, their own
          CLI runs: its API key goes in <code>~/.cactus/kiro-api-key</code> or <code>~/.cactus/cursor-api-key</code>.
        </div>
        <div style={GRID}>
          <Field label="remote.profile" hint="The account that runs the instances (a sandbox account). Empty: off.">
            {text(['remote', 'profile'], config.remote.profile || 'off', { mono: true })}
          </Field>
          <Field label="remote.subnet" hint="A subnet with a way out to the internet (a NAT gateway): the instance gets a private address only.">
            {text(['remote', 'subnet'], config.remote.subnet || 'subnet-…', { mono: true })}
          </Field>
          <Field label="remote.credentials" hint="Yours: your temporary credentials, until your profiles' session ends. From your phone: you sign in to AWS in the companion when the session asks, renewed while it lasts (Phone section). The instances' role: trusted by the cactus role of each account (cactus setup --remote), no end, no sign-in.">
            {(id) => (
              <DefaultSelect id={id} value={String(getPath(data, ['remote', 'credentials']) ?? '')}
                onChange={(v) => set(['remote', 'credentials'], v || undefined)} configValue="user" defaultTag="default"
                options={[{ value: 'user', label: 'Yours' }, { value: 'phone', label: 'From your phone' },
                          { value: 'role', label: "The instances' role" }]} />
            )}
          </Field>
          <Field label="remote.instance_profile" hint="The role way only: the other ways give the instance no role. Empty: cactus setup remote's.">
            {text(['remote', 'instance_profile'], config.remote.instance_profile || 'name or ARN', { mono: true })}
          </Field>
          <Field label="remote.idle_minutes" hint="The session ends this long after the agent's last turn without your reply.">
            {text(['remote', 'idle_minutes'], config.remote.idle_minutes, { type: 'number' })}
          </Field>
          <Field label="remote.max_hours" hint="The instance stops after this, whatever happens.">
            {text(['remote', 'max_hours'], config.remote.max_hours, { type: 'number' })}
          </Field>
          <Field label="remote.agent_permissions" hint="What the agent does without asking, in the container.">
            {(id) => (
              <DefaultSelect id={id} value={String(getPath(data, ['remote', 'agent_permissions']) ?? '')}
                onChange={(v) => set(['remote', 'agent_permissions'], v || undefined)} configValue={d.remote.agent_permissions}
                defaultTag="default" options={[{ value: 'edits', label: 'File edits' }, { value: 'all', label: 'Every tool' }]} />
            )}
          </Field>
        </div>
        <More>
          <div style={GRID}>
            <Field label="remote.region" hint="Empty: the profile's.">
              {text(['remote', 'region'], config.remote.region || "the profile's", { mono: true })}
            </Field>
            <Field label="remote.instance_type" hint="A t instance by default.">
              {text(['remote', 'instance_type'], config.remote.instance_type, { mono: true })}
            </Field>
            <Field label="remote.spot" hint="Spot capacity: cheaper; an interruption stops the instance, and Bring back starts it again.">
              {bool(['remote', 'spot'], config.remote.spot)}
            </Field>
            <Field label="remote.security_group" hint="Empty: made at the first start, with no inbound rule.">
              {text(['remote', 'security_group'], config.remote.security_group || 'made by cactus', { mono: true })}
            </Field>
            <Field label="remote.volume_gb" hint="The encrypted disk.">
              {text(['remote', 'volume_gb'], config.remote.volume_gb, { type: 'number' })}
            </Field>
            <Field label="remote.end_with_credentials" hint="End the session when its AWS credentials end. Off: the agent goes on without AWS.">
              {bool(['remote', 'end_with_credentials'], config.remote.end_with_credentials)}
            </Field>
            <Field label="remote.disk_key" hint="What encrypts the instance's disk: cactus (a KMS key only you may use, made once), account (the account's EBS key: anyone allowed EBS there can read it), or a KMS key's ARN or alias.">
              {text(['remote', 'disk_key'], config.remote.disk_key, { mono: true })}
            </Field>
            <Field label="remote.disk_key_admins" hint="Who besides you may manage your disk key, never use it: nobody, principals tagged cactus:key-admin (a break-glass role), or the account's administrators (it is never lost).">
              {(id) => (
                <DefaultSelect id={id} value={String(getPath(data, ['remote', 'disk_key_admins']) ?? '')}
                  onChange={(v) => set(['remote', 'disk_key_admins'], v || undefined)} configValue="none" defaultTag="default"
                  options={[{ value: 'none', label: 'Nobody but you' }, { value: 'tagged', label: 'Tagged cactus:key-admin' },
                            { value: 'account', label: "The account's administrators" }]} />
              )}
            </Field>
          </div>
        </More>
      </Section>

      <Section n={8}>
        <div style={{ ...s.hint, marginBottom: 8 }}>
          Telegram: local sessions' notifications; for remote sessions the agent's replies, your next instruction,
          your answers, and the AWS sign-in from the companion.
        </div>
        <ChannelSetup paired={!!config.channel.paired} authenticator={!!config.channel.authenticator}
          companion={String(getPath(data, ['channel', 'companion']) ?? config.channel.companion ?? '') || null}
          companionPaired={!!config.channel.companion_paired} />
        <div style={GRID}>
          <Field label="channel.type" hint="Empty: no channel.">
            {(id) => (
              <DefaultSelect id={id} value={String(getPath(data, ['channel', 'type']) ?? '')}
                onChange={(v) => set(['channel', 'type'], v || undefined)} configValue={null}
                configLabel="none" defaultTag="default" options={d.channel_types} />
            )}
          </Field>
          <Field label="channel.notify" hint="Local sessions' notifications too.">
            {bool(['channel', 'notify'], config.channel.notify)}
          </Field>
          <Field label="channel.agent_replies" hint="The agent's reply at each turn's end; it is told to keep secrets out, and credentials are masked. Off: only that the turn ended.">
            {bool(['channel', 'agent_replies'], config.channel.agent_replies)}
          </Field>
          <Field label="channel.totp" hint="High-risk requests approved only with an authenticator code.">
            {bool(['channel', 'totp'], config.channel.totp)}
          </Field>
          <Field label="channel.voice" hint="Voice messages, transcribed on the instance; /y sends the text to the agent.">
            {bool(['channel', 'voice'], config.channel.voice)}
          </Field>
          <Field label="channel.companion" hint="The companion's Mini App link, from BotFather (/newapp): where a remote session asks for your AWS sign-in (remote.credentials: from your phone).">
            {text(['channel', 'companion'], config.channel.companion || 'https://t.me/<bot>/<app>', { mono: true })}
          </Field>
        </div>
      </Section>

      <Section n={9}>
        <div style={GRID}>
          {!org && (
            <Field label="orgs_dir" hint="Where the organization files live; a shared folder shares them with a team.">
              {text(['orgs_dir'], config.orgs_dir || d.orgs_dir, { mono: true })}
            </Field>
          )}
          <Field label="assistant" hint="The help assistant at the bottom of the sidebar: questions about Cactus, answered from the documentation on the analyses' cheapest model. It sends no session data.">
            {bool(['assistant'], config.assistant)}
          </Field>
          <Field label="debug_renewal_seconds" hint="Testing only: renew when fewer seconds than this remain.">
            {text(['debug_renewal_seconds'], config.debug_renewal_seconds ?? 'default (1200)', { type: 'number' })}
          </Field>
        </div>
        <Field label="allowed_tools" hint="Off: the agent may call any tool. On: only these, by the agent's own names or globs (MCP tools are mcp__<server>__<tool>, e.g. mcp__github__*); the host refuses any other call before it runs.">
          {(id) => (
            <div>
              <label style={{ ...s.checkbox, fontSize: 13, marginBottom: 6 }}>
                <input type="checkbox" checked={Array.isArray(data.allowed_tools)}
                  onChange={(e) => set(['allowed_tools'], e.target.checked ? [...(config.allowed_tools || STARTER_TOOLS)] : undefined)} />
                Limit the agent's tools
              </label>
              {Array.isArray(data.allowed_tools) && <ListEditor
                id={id}
                fixed={[]}
                value={asList(data.allowed_tools)}
                onChange={(v) => set(['allowed_tools'], v)}
                placeholder="e.g. Read, Bash, mcp__github__*"
                emptyLabel="none: every tool call is refused"
                pattern={TOOL_NAME}
                hint="a tool name or glob"
              />}
              {!Array.isArray(data.allowed_tools) && Array.isArray(config.allowed_tools) && (
                <div style={s.hint}>Limited by the main configuration: {config.allowed_tools.join(', ') || 'none'}.</div>
              )}
            </div>
          )}
        </Field>
      </Section>
    </>
  );
}

const ENGINE_LABELS: Record<AnalysisEngine, string> = {
  claude: 'Claude, in the sandbox',
  codex: 'Codex, in the sandbox',
  bedrock: 'Amazon Nova on Bedrock',
};
const ENGINE_HINT = "Default: the CLI of the session's agent, on its shared login (with no agent, the one agent: names). "
  + 'Claude or Codex: which of the two when a session has both, and the one for sessions with no agent. '
  + 'Nova: every session, no Claude or OpenAI tokens.';
const BUILTIN_DENY_TITLE = 'Built in, allowlist mode only: EC2 instances, load balancers, API Gateway and AppSync endpoints, '
  + 'which anyone can create under amazonaws.com. The AWS APIs themselves stay reachable.';

// The same nine sections, in the same order, as examples/cactus.yaml and
// docs/configuration.md: [anchor id, title, guide page, the links bar's label].
// The labels are two words at most, so the bar stays on one line.
const SECTIONS: [string, string, string, string][] = [
  ['settings-aws', 'AWS access', 'cli#working-with-several-accounts', 'AWS access'],
  ['settings-policies', 'Session policies', 'session-policies', 'Policies'],
  ['settings-requests', 'Permission requests', 'permission-requests', 'Requests'],
  ['settings-container', 'Agent, editor and the container', 'agents-and-editors', 'Agent, editor'],
  ['settings-network', 'Network and git', 'egress', 'Network, git'],
  ['settings-reports', 'Reports and monitoring', 'reports', 'Reports'],
  ['settings-remote', 'Remote', 'remote', 'Remote'],
  ['settings-notify', 'Phone', 'telegram', 'Phone'],
  ['settings-advanced', 'Advanced', 'configuration#9-advanced', 'Advanced'],
];

// Fields side by side while there is room, one per row in a narrow window.
const GRID: CSSProperties = { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: '0 16px' };

/** One settings card: its number, title and a link to the guide that explains it. */
function Section({ n, children }: { n: number; children: ReactNode }) {
  const [id, title, doc] = SECTIONS[n - 1];
  return (
    <div id={id} style={{ ...s.card, padding: '20px 22px', scrollMarginTop: 64 }}>
      <div style={{ ...s.row, justifyContent: 'space-between', alignItems: 'baseline', marginBottom: 6 }}>
        <h3 style={{ ...s.h3, fontSize: 17 }}><span style={{ color: colors.faint, marginRight: 4 }}>{n}.</span> {title}</h3>
        <a href={`#/docs/${doc}`} style={{ fontSize: 13, fontWeight: 550, color: colors.primary, textDecoration: 'none' }}>Guide →</a>
      </div>
      {children}
    </div>
  );
}

/** The less used settings of a section, folded away (open to start with when `open`). */
function More({ title = 'More', open, children }: { title?: string; open?: boolean; children: ReactNode }) {
  return (
    <details open={open} style={{ marginTop: 4 }}>
      <summary style={{ cursor: 'pointer', fontSize: 13, fontWeight: 600, color: colors.muted, margin: '4px 0 10px' }}>{title}</summary>
      {children}
    </details>
  );
}

/** A group of related fields inside a section, under a small heading. */
function Sub({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div style={{ marginTop: 8 }}>
      <div style={{ fontSize: 13, fontWeight: 600, margin: '0 0 8px', paddingBottom: 4, borderBottom: `1px solid ${colors.border}` }}>{title}</div>
      {children}
    </div>
  );
}

/** The file's git.identity as the select's value: host, none, or set (a {name, email} mapping). */
function gitIdentity(git: unknown, effective: string): string {
  const identity = asRecord(git).identity;
  if (identity === undefined) return effective;
  if (identity === null || identity === false) return 'none';
  return typeof identity === 'string' ? identity : 'set';
}

/**
 * true / false, nothing else: a key the file does not set shows the value that
 * applies (the main config's for an organization, else the built-in default).
 */
function BoolSelect({ id, value, effective, onChange }: { id: string; value: boolean | undefined; effective: boolean; onChange: (v: boolean) => void }) {
  return (
    <select id={id} style={s.input} value={String(value ?? effective)} onChange={(e) => onChange(e.target.value === 'true')}>
      <option value="true">true</option>
      <option value="false">false</option>
    </select>
  );
}

function SpecEditor({ value, placeholderManaged, onChange }: { value: PolicySpec; placeholderManaged?: string; onChange: (v: PolicySpec) => void }) {
  const id = useId();
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
      <div>
        <label htmlFor={`${id}managed`} style={s.label}>managed (one per line)</label>
        <textarea id={`${id}managed`} style={{ ...s.input, ...s.mono, minHeight: 60 }} value={value.managed.join('\n')} placeholder={placeholderManaged || 'ReadOnlyAccess'} onChange={(e) => onChange({ ...value, managed: parseList(e.target.value) })} />
      </div>
      <div>
        <label htmlFor={`${id}inline`} style={s.label}>inline (JSON policy file)</label>
        <InlinePolicyInput id={`${id}inline`} value={value.inline || ''} onChange={(v) => onChange({ ...value, inline: v || null })} title="Inline policy file" />
      </div>
    </div>
  );
}

type NoRoleEntry = string | { profile: string; role?: string; source?: string };

/** The file's `no_role` list as entries: a glob, or {profile, role, source}. */
function noRoleEntries(value: unknown): NoRoleEntry[] {
  const list = Array.isArray(value) ? value : typeof value === 'string' ? [value] : [];
  return list.flatMap((v): NoRoleEntry[] => {
    if (typeof v === 'string') return [v];
    const rec = asRecord(v);
    return typeof rec.profile === 'string'
      ? [{ profile: rec.profile, ...(typeof rec.role === 'string' ? { role: rec.role } : {}), ...(typeof rec.source === 'string' ? { source: rec.source } : {}) }]
      : [];
  });
}

/** An entry as the file writes it: the glob alone when no role or source is set. */
function noRoleEntry(profile: string, role: string, source: string): NoRoleEntry {
  return role || source ? { profile, ...(role ? { role } : {}), ...(source ? { source } : {}) } : profile;
}

/** `no_role` as rows: the profile glob, and optionally the role and the profile that assumes it. */
function NoRoleEditor({ id, value, onChange }: { id: string; value: unknown; onChange: (v: NoRoleEntry[]) => void }) {
  const entries = noRoleEntries(value);
  const parts = (e: NoRoleEntry) => (typeof e === 'string' ? { profile: e, role: '', source: '' } : { role: '', source: '', ...e });
  const [draft, setDraft] = useState({ profile: '', role: '', source: '' });
  const commit = () => {
    if (!draft.profile.trim()) return;
    onChange([...entries, noRoleEntry(draft.profile.trim(), draft.role.trim(), draft.source.trim())]);
    setDraft({ profile: '', role: '', source: '' });
  };
  const change = (i: number, key: 'role' | 'source', v: string) => {
    const p = parts(entries[i]);
    const next = { ...p, [key]: v.trim() };
    onChange(entries.map((e, j) => (j === i ? noRoleEntry(next.profile, next.role, next.source) : e)));
  };
  return (
    <div>
      {entries.map((e, i) => {
        const p = parts(e);
        return (
          <div key={`${p.profile}-${i}`} style={{ ...s.row, marginBottom: 6 }}>
            <input style={{ ...s.input, ...s.mono }} value={p.profile} readOnly aria-label="Profile glob" />
            <input style={s.input} value={p.role} placeholder="the profile's role_arn" aria-label={`Role for ${p.profile}`} onChange={(ev) => change(i, 'role', ev.target.value)} />
            <input style={{ ...s.input, ...s.mono }} value={p.source} placeholder="its source_profile" aria-label={`Source profile for ${p.profile}`} onChange={(ev) => change(i, 'source', ev.target.value)} />
            <Button small kind="danger" aria-label={`Remove ${p.profile}`} onClick={() => onChange(entries.filter((_, j) => j !== i))}>✕</Button>
          </div>
        );
      })}
      <div style={s.row}>
        <input id={id} style={{ ...s.input, ...s.mono }} value={draft.profile} placeholder="acme-*" aria-label="New profile glob"
          onChange={(e) => setDraft({ ...draft, profile: e.target.value })} />
        <input style={s.input} value={draft.role} placeholder="role (optional)" aria-label="New role"
          onChange={(e) => setDraft({ ...draft, role: e.target.value })} />
        <input style={{ ...s.input, ...s.mono }} value={draft.source} placeholder="source profile (optional)" aria-label="New source profile"
          onChange={(e) => setDraft({ ...draft, source: e.target.value })} onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); commit(); } }} />
        <Button small onClick={commit} disabled={!draft.profile.trim()}>Add</Button>
      </div>
    </div>
  );
}

/** Pairs as rows of two inputs, with no column headings: each input says what it holds. */
function KeyValueEditor({ value, keyLabel, keyPlaceholder, valueLabel, valuePlaceholder, onChange }: {
  value: Record<string, string>;
  keyLabel: string;
  keyPlaceholder: string;
  valueLabel: string;
  valuePlaceholder: string;
  onChange: (v: Record<string, string>) => void;
}) {
  const entries = Object.entries(value);
  const [draft, setDraft] = useState<[string, string]>(['', '']);
  const commit = () => {
    if (!draft[0].trim() || !draft[1].trim()) return;
    onChange({ ...value, [draft[0].trim()]: draft[1].trim() });
    setDraft(['', '']);
  };
  return (
    <div>
      {entries.map(([k, v]) => (
        <div key={k} style={{ ...s.row, marginBottom: 6 }}>
          <input style={{ ...s.input, ...s.mono }} value={k} readOnly aria-label={keyLabel} />
          <input style={s.input} value={v} aria-label={`${valueLabel} for ${k}`} onChange={(e) => onChange({ ...value, [k]: e.target.value })} />
          <Button small kind="danger" aria-label={`Remove ${k}`} onClick={() => { const next = { ...value }; delete next[k]; onChange(next); }}>✕</Button>
        </div>
      ))}
      <div style={s.row}>
        <input style={{ ...s.input, ...s.mono }} value={draft[0]} placeholder={keyPlaceholder} aria-label={`New ${keyLabel.toLowerCase()}`}
          onChange={(e) => setDraft([e.target.value, draft[1]])} />
        <input style={s.input} value={draft[1]} placeholder={valuePlaceholder} aria-label={`New ${valueLabel.toLowerCase()}`} onChange={(e) => setDraft([draft[0], e.target.value])} onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); commit(); } }} />
        <Button small onClick={commit} disabled={!draft[0].trim() || !draft[1].trim()}>Add</Button>
      </div>
    </div>
  );
}

const styles: Record<string, CSSProperties> = {
  segmented: { display: 'inline-flex', padding: 3, gap: 2, borderRadius: 10, backgroundColor: colors.surfaceRaised },
  segment: { minHeight: 30, padding: '0 14px', border: 'none', borderRadius: 7, backgroundColor: 'transparent', color: colors.muted, fontFamily: 'inherit', fontSize: 13, fontWeight: 550, cursor: 'pointer' },
  segmentOn: { backgroundColor: colors.surface, color: colors.text, fontWeight: 650, boxShadow: colors.shadow },
  sectionNav: { position: 'sticky', top: 0, zIndex: 2, display: 'flex', flexWrap: 'wrap', gap: 4, padding: '10px 0', marginBottom: 12, backgroundColor: colors.bg, borderBottom: `1px solid ${colors.border}` },
  sectionLink: { display: 'inline-flex', alignItems: 'center', gap: 2, minHeight: 30, padding: '0 11px', borderRadius: 8, textDecoration: 'none', color: colors.text, fontSize: 12.5, fontWeight: 550 },
};
