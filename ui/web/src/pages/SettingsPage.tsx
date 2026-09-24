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

import { useCallback, useEffect, useState } from 'react';
import * as api from '../api';
import type { AuthMode, ConfigResponse, EscalationLevel, GitCredential, OrgList, PolicyRule, PolicySpec, ReportLevel, SessionEscalationLevel } from '../types';
import { Button, Field, colors, s } from '../ui';
import { InlinePolicyInput } from '../components/PolicyJsonModal';
import { EscalationSlider } from '../components/EscalationSlider';
import { ListEditor } from '../components/ListEditor';

type Data = Record<string, unknown>;

const EXTENSION_ID = /^[A-Za-z0-9][A-Za-z0-9-]{0,63}\.[A-Za-z0-9][A-Za-z0-9-]{0,63}$/;
const PACKAGE_NAME = /^[a-z0-9][a-z0-9+.-]{1,63}$/;
const IAM_ACTION = /^[a-zA-Z0-9-]{1,64}:[a-zA-Z0-9]{1,128}$/;
const ORG_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const EGRESS_HOST = /^(\*\.)?[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)+$/;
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
#   bedrock:
#     enabled: false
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
      <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 16 }}>
        <h2 style={s.h2}>Settings</h2>
        {selected !== NEW_ORG && (
          <div style={s.row}>
            <Button kind={tab === 'form' ? 'primary' : 'secondary'} onClick={() => setTab('form')}>Form</Button>
            <Button kind={tab === 'raw' ? 'primary' : 'secondary'} onClick={() => setTab('raw')}>Raw YAML</Button>
            <Button onClick={() => void load(org)} disabled={saving}>Reload</Button>
            <Button kind="success" onClick={save} disabled={saving || !dirty}>{saving ? 'Saving…' : 'Save'}</Button>
          </div>
        )}
      </div>

      {/* Which file: the main config or an organization's, and which one new sessions use. */}
      <div style={{ ...s.card, borderColor: colors.primary }}>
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
                <input style={{ ...s.input, ...s.mono }} value={newName} placeholder="acme" autoFocus
                  onChange={(e) => setNewName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') void create(); }} />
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
  const policies = asRecord(data.policies);
  const defaultSpec = 'default' in policies ? (policies.default === null ? null : spec(policies.default)) : config.policies.default;
  const rules: PolicyRule[] = (Array.isArray(policies.rules) ? (policies.rules as unknown[]) : []).map((r) => {
    const rec = asRecord(r);
    return { match: asList(rec.match), ...spec(rec) };
  });
  const setPolicies = (patch: Record<string, unknown>) => set(['policies'], { ...policies, ...patch });
  const setRules = (next: PolicyRule[]) =>
    setPolicies({ rules: next.map((r) => ({ match: r.match, managed: r.managed, ...(r.inline ? { inline: r.inline } : {}) })) });

  /** A text field: the file's value, or the value that applies as the placeholder. */
  const text = (path: string[], placeholder: unknown, props: { mono?: boolean; type?: string } = {}) => {
    const value = getPath(data, path);
    return (
      <input
        type={props.type || 'text'}
        style={{ ...s.input, ...(props.mono ? s.mono : {}) }}
        value={value == null ? '' : String(value)}
        placeholder={placeholder == null || placeholder === '' ? '' : String(placeholder)}
        onChange={(e) => set(path, props.type === 'number' ? (e.target.value === '' ? undefined : Number(e.target.value)) : e.target.value)}
      />
    );
  };
  const bool = (path: string[], effective: boolean) => (
    <BoolSelect value={getPath(data, path) as boolean | undefined} effective={effective} onChange={(v) => set(path, v)} />
  );

  return (
    <>
      <div style={s.card}>
        <SectionTitle title="Profiles and roles" doc="cli#working-with-several-accounts" />
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
          <Field label="profiles" hint="Host profiles (names or globs), one per line. Each keeps its exact name in the container.">
            <textarea style={{ ...s.input, ...s.mono, minHeight: 80 }} value={asList(data.profiles).join('\n')} placeholder={config.profiles.join('\n')} onChange={(e) => set(['profiles'], parseList(e.target.value))} />
          </Field>
          <div>
            <Field label="role_name" hint="IAM role assumed in every account.">{text(['role_name'], config.role_name)}</Field>
            <Field label="region" hint="AWS region for STS; empty = the profile's own.">{text(['region'], config.region || 'from profile')}</Field>
          </div>
        </div>
        <Field label="roles" hint="Profile glob → IAM role name, first match wins; overrides role_name for the matching profiles (e.g. a team role per account group).">
          <KeyValueEditor value={asRecord(data.roles) as Record<string, string>} keyPlaceholder="net-*" valuePlaceholder="CactusNetworkAdmin" onChange={(v) => set(['roles'], v)} />
        </Field>
        <Field label="default_profile" hint="Profile also exported as [default] in the container.">
          {text(['default_profile'], config.default_profile || 'none (no [default] section)')}
        </Field>
      </div>

      <div style={s.card}>
        <SectionTitle title="Session policies" doc="session-policies" />
        <Field label="policies.default" hint="What a profile matching no rule gets. Without a default it fails closed: such a profile gets no credentials.">
          <label style={{ ...s.checkbox, marginBottom: 8 }}>
            <input type="checkbox" checked={defaultSpec !== null} onChange={(e) => setPolicies({ default: e.target.checked ? { managed: d.policies.default.managed } : null })} />
            Provide a default policy
          </label>
          {defaultSpec !== null && (
            <SpecEditor value={defaultSpec} placeholderManaged={d.policies.default.managed.join('\n')} onChange={(v) => setPolicies({ default: { managed: v.managed, ...(v.inline ? { inline: v.inline } : {}) } })} />
          )}
        </Field>
        <Field label="policies.rules" hint="First matching rule wins. `match` takes profile globs; each rule names managed policies (readonly, poweruser, a name or an ARN) and/or an inline JSON file.">
          {rules.map((rule, i) => (
            <div key={i} style={{ border: `1px solid ${colors.border}`, borderRadius: 6, padding: 10, marginBottom: 8 }}>
              <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 6 }}>
                <strong style={{ fontSize: 13 }}>Rule {i + 1}</strong>
                <Button small kind="danger" onClick={() => setRules(rules.filter((_, j) => j !== i))}>Remove</Button>
              </div>
              <label style={s.label}>match (globs, comma separated)</label>
              <input style={{ ...s.input, marginBottom: 8 }} value={rule.match.join(', ')} placeholder="dev-*, sandbox" onChange={(e) => setRules(rules.map((r, j) => (j === i ? { ...r, match: parseList(e.target.value) } : r)))} />
              <SpecEditor value={rule} onChange={(v) => setRules(rules.map((r, j) => (j === i ? { ...r, ...v } : r)))} />
            </div>
          ))}
          <Button small onClick={() => setRules([...rules, { match: [], managed: [], inline: null }])}>+ Add rule</Button>
        </Field>
      </div>

      <div style={s.card}>
        <SectionTitle title="Escalation guard and permission requests" doc="permission-requests" />
        <Field label="escalation_guard" hint="The deny set added to every session's inline policy (a session can pick another under Advanced; raised to medium on its own when a profile's session policy and role both allow IAM escalation). The deployed role only ever denies sts:AssumeRole*.">
          <EscalationSlider
            value={sessionLevel(data.escalation_guard)}
            onChange={(v: EscalationLevel | null) => set(['escalation_guard'], v ?? '')}
            levels={d.escalation_levels}
            defaultLevel={config.escalation_guard.level}
            costs={d.escalation_costs}
            maxChars={d.inline_policy_max_chars}
          />
        </Field>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
          <Field label="ask_access" hint="Managed CLAUDE.md with the session's policies, and cactus-perm for permission requests.">
            {bool(['ask_access'], config.ask_access)}
          </Field>
          <Field label="editor" hint="Editor for the terminal's `e` answer (the UI edits in the browser).">
            {text(['editor'], config.editor || '$VISUAL / $EDITOR / nano / vi')}
          </Field>
        </div>
        <h4 style={s.h4}>Checks on a request (AI review, IAM Access Analyzer)</h4>
        <div style={{ ...s.hint, marginBottom: 8 }}>
          Run only when <span style={s.mono}>analysis.auto</span> is true (below; off by default). The AI review compares
          the request with what the user asked in the chat; Access Analyzer checks the statements as set here. Advice
          only: the request is shown at once with "analysis in progress", and the findings and any suggested correction follow.
          {!config.analysis.auto && <strong> Currently off: analysis.auto is false.</strong>}
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 16 }}>
          <Field label="policy_validation.validate" hint="ValidatePolicy before you are asked (free, read-only).">
            {bool(['policy_validation', 'validate'], config.policy_validation.validate)}
          </Field>
          <Field label="policy_validation.auto_fix" hint="Offer Access Analyzer's correction first.">
            {bool(['policy_validation', 'auto_fix'], config.policy_validation.auto_fix)}
          </Field>
          <Field label="policy_validation.check_access_not_granted" hint="Also ask whether a critical action would be granted (billed per call).">
            {bool(['policy_validation', 'check_access_not_granted'], config.policy_validation.check_access_not_granted)}
          </Field>
        </div>
        <Field label="policy_validation.critical_actions" hint="The actions CheckAccessNotGranted asks about (service:Action, no wildcards, at most 100). The built-in list applies unless you add your own.">
          <ListEditor
            fixed={[]}
            value={asList(getPath(data, ['policy_validation', 'critical_actions']))}
            onChange={(v) => set(['policy_validation', 'critical_actions'], v)}
            placeholder={`e.g. ${config.policy_validation.critical_actions.slice(0, 2).join(', ')}`}
            emptyLabel={`not set here: ${config.policy_validation.critical_actions.length} actions apply`}
            pattern={IAM_ACTION}
            hint="service:Action"
          />
        </Field>
      </div>

      <div style={s.card}>
        <SectionTitle title="Activity report (analysis)" doc="reports" />
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
          <Field label="analysis.auto" hint="Run the report on its own after a session ends (sends the chat and activity to a model).">
            {bool(['analysis', 'auto'], config.analysis.auto)}
          </Field>
          <Field label="analysis.delay_minutes" hint="Wait for CloudTrail to catch up before the automatic report.">
            {text(['analysis', 'delay_minutes'], config.analysis.delay_minutes, { type: 'number' })}
          </Field>
          <Field label="analysis.level" hint="critical: write events; medium: more findings; low also analyses read events.">
            <select style={s.input} value={String(getPath(data, ['analysis', 'level']) ?? config.analysis.level)} onChange={(e) => set(['analysis', 'level'], e.target.value)}>
              {d.analysis_levels.map((l: ReportLevel) => <option key={l} value={l}>{l}</option>)}
            </select>
          </Field>
          <Field label="analysis.notify" hint="Tell the UI and VS Code when the analysis finds dangerous actions (never for a clean session).">
            {bool(['analysis', 'notify'], config.analysis.notify)}
          </Field>
          <Field label="analysis.monitor_minutes" hint="Live monitoring: every N minutes (5-240) a small model reviews the new AWS activity of a running session and alerts only on anomalies, with a Revoke button. 0 = off. The final report reuses these reviews.">
            {text(['analysis', 'monitor_minutes'], config.analysis.monitor_minutes || '0 (off)', { type: 'number' })}
          </Field>
        </div>
        <div style={s.hint}>The analysis sandbox is the locally built cactus-analyzer image; its optional token is ~/.cactus/analyzer-token (without it the shared Claude login is used).</div>
      </div>

      <div style={s.card}>
        <SectionTitle title="Logging account (organization)" doc="reports#events-from-athena" />
        <div style={s.hint}>
          The organization's log archive account. With Athena the report runs one query against the organizational trail
          there instead of CloudTrail LookupEvents in each account; Bedrock adds a cheap second opinion on the same profile.
          The table and workgroup are deployed by <span style={s.mono}>cactus setup</span> (docs: Setting up AWS).
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16, marginTop: 12 }}>
          <Field label="logging_account.profile" hint="Host profile of the log archive account.">{text(['logging_account', 'profile'], la.profile || 'none', { mono: true })}</Field>
          <Field label="logging_account.region" hint="Region of the Athena workgroup and of Bedrock.">{text(['logging_account', 'region'], la.region || 'from profile')}</Field>
        </div>
        <h4 style={s.h4}>Athena</h4>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 16 }}>
          <Field label="athena.enabled" hint="Needs logging_account.profile.">{bool(['logging_account', 'athena', 'enabled'], la.athena.enabled)}</Field>
          <Field label="athena.database">{text(['logging_account', 'athena', 'database'], la.athena.database, { mono: true })}</Field>
          <Field label="athena.table">{text(['logging_account', 'athena', 'table'], la.athena.table, { mono: true })}</Field>
          <Field label="athena.workgroup">{text(['logging_account', 'athena', 'workgroup'], la.athena.workgroup, { mono: true })}</Field>
          <Field label="athena.output_location" hint="s3:// URI; empty = the workgroup's.">{text(['logging_account', 'athena', 'output_location'], la.athena.output_location || "the workgroup's", { mono: true })}</Field>
          <Field label="athena.timeout_seconds">{text(['logging_account', 'athena', 'timeout_seconds'], la.athena.timeout_seconds, { type: 'number' })}</Field>
          <Field label="athena.organization_id" hint="o-…; used by cactus setup.">{text(['logging_account', 'athena', 'organization_id'], la.athena.organization_id || 'o-…', { mono: true })}</Field>
          <Field label="athena.cloudtrail_bucket" hint="The trail's bucket; used by cactus setup.">{text(['logging_account', 'athena', 'cloudtrail_bucket'], la.athena.cloudtrail_bucket || '', { mono: true })}</Field>
          <Field label="athena.cloudtrail_prefix" hint="The trail's key prefix, if any.">{text(['logging_account', 'athena', 'cloudtrail_prefix'], la.athena.cloudtrail_prefix || 'none', { mono: true })}</Field>
        </div>
        <h4 style={s.h4}>Bedrock cross-check</h4>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 16 }}>
          <Field label="bedrock.enabled" hint="Needs logging_account.profile.">{bool(['logging_account', 'bedrock', 'enabled'], la.bedrock.enabled)}</Field>
          <Field label="bedrock.model_id" hint="Model or inference profile id.">{text(['logging_account', 'bedrock', 'model_id'], la.bedrock.model_id, { mono: true })}</Field>
          <Field label="bedrock.max_tokens">{text(['logging_account', 'bedrock', 'max_tokens'], la.bedrock.max_tokens, { type: 'number' })}</Field>
        </div>
      </div>

      <div style={s.card}>
        <SectionTitle title="Claude sign-in" doc="sign-in" />
        <div style={s.hint}>
          How Claude Code (and the analysis) reaches the model. <span style={s.mono}>login</span>: the claude.ai sign-in
          (Pro, Max, Team, Enterprise) or a Claude Console account, made once in a container and shared by every
          workspace. <span style={s.mono}>bedrock</span>: Amazon Bedrock through a host profile you prepared for Claude
          Code beforehand (permissions, model access, use-case form), copied into the container's AWS config with
          its temporary credentials, renewed by the host. The report and the AI review run on Amazon Nova (Lite,
          Micro) with another host profile, from your machine; Cactus enables or subscribes nothing on Bedrock.
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16, marginTop: 12 }}>
          <Field label="auth.mode">
            <select style={s.input} value={String(getPath(data, ['auth', 'mode']) ?? (typeof data.auth === 'string' ? data.auth : config.auth.mode))}
              onChange={(e) => set(['auth'], { ...asRecord(data.auth), mode: e.target.value })}>
              {d.auth_modes.map((m: AuthMode) => <option key={m} value={m}>{m}</option>)}
            </select>
          </Field>
          <Field label="auth.claude_profile" hint="bedrock: host profile prepared for Claude Code, copied into the container (SSO, role or credential_process).">
            {text(['auth', 'claude_profile'], config.auth.claude_profile || 'none', { mono: true })}
          </Field>
          <Field label="auth.profile" hint="bedrock: host profile the analyses run on (Amazon Nova); stays on your machine.">
            {text(['auth', 'profile'], config.auth.profile || 'none', { mono: true })}
          </Field>
          <Field label="auth.region" hint="bedrock: region of the Bedrock endpoint; empty = the Claude profile's.">
            {text(['auth', 'region'], config.auth.region || 'from profile')}
          </Field>
          <Field label="auth.model" hint="bedrock, optional: model or inference profile id (ANTHROPIC_MODEL).">
            {text(['auth', 'model'], config.auth.model || "Claude Code's default", { mono: true })}
          </Field>
        </div>
      </div>

      <div style={s.card}>
        <SectionTitle title="Network" doc="egress" />
        <div style={s.hint}>
          <span style={s.mono}>open</span>: the container reaches anything, as Docker does by default.{' '}
          <span style={s.mono}>allowlist</span>: the container is on an internal network whose only way out is the
          session's proxy, which lets through HTTPS to AWS, the model's API, VS Code, (optionally) package registries,
          the hosts of git.credentials and the hosts below. Refused connections are logged and appear in the report.
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 16, marginTop: 12 }}>
          <Field label="egress.mode" hint="A session can pick the other one under Advanced (--egress).">
            <select style={s.input} value={String(getPath(data, ['egress', 'mode']) ?? (typeof data.egress === 'string' ? data.egress : config.egress.mode))}
              onChange={(e) => set(['egress'], { ...asRecord(data.egress), mode: e.target.value })}>
              {d.egress_modes.map((m: string) => <option key={m} value={m}>{m}</option>)}
            </select>
          </Field>
          <Field label="egress.packages" hint="allowlist: also PyPI, npm and the Terraform registry.">
            {bool(['egress', 'packages'], config.egress.packages)}
          </Field>
          <Field label="egress.analysis" hint="Also confine the analysis sandbox to the model's API.">
            {bool(['egress', 'analysis'], config.egress.analysis)}
          </Field>
        </div>
        <Field label="egress.allow" hint="Extra hosts for allowlist sessions: example.com or *.example.com. These may resolve to private addresses (a company registry).">
          <ListEditor fixed={[...d.egress_builtin.aws, ...d.egress_builtin.claude, ...d.egress_builtin.editor]} fixedTitle="Always reachable in allowlist mode"
            value={asList(getPath(data, ['egress', 'allow']))} onChange={(v) => set(['egress'], { ...asRecord(data.egress), allow: v })}
            placeholder="registry.example.com or *.example.com" pattern={EGRESS_HOST} hint="a host name or *.domain" />
        </Field>
      </div>

      <div style={s.card}>
        <SectionTitle title="Git in the container" doc="git" />
        <div style={s.hint}>
          Git in the container reads only the session's own config: the identity below and, for pushes and private
          clones, a dedicated HTTPS token per host, handed out only for the listed repositories. The host's own git
          credentials are never used. Use fine-grained, repository-scoped tokens: the container can read them.
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 16, marginTop: 12 }}>
          <Field label="git.identity" hint="host: user.name and user.email from your host git config; none; or set them here.">
            <select style={s.input} value={gitIdentity(data.git, config.git.identity)}
              onChange={(e) => set(['git', 'identity'], e.target.value === 'set'
                ? { name: config.git.name || '', email: config.git.email || '' } : e.target.value)}>
              <option value="host">host</option>
              <option value="none">none</option>
              <option value="set">set</option>
            </select>
          </Field>
          {gitIdentity(data.git, config.git.identity) === 'set' && <>
            <Field label="git.identity.name">{text(['git', 'identity', 'name'], config.git.name || '')}</Field>
            <Field label="git.identity.email">{text(['git', 'identity', 'email'], config.git.email || '', { mono: true })}</Field>
          </>}
        </div>
        <Field label="git.credentials" hint="Host, token file (mode 0600 on the host) and the owner/repo globs the token is for (comma-separated; empty = every repository on the host).">
          <GitCredentialsEditor value={(getPath(data, ['git', 'credentials']) as GitCredential[] | undefined) ?? []}
            onChange={(v) => set(['git', 'credentials'], v)} />
        </Field>
      </div>

      <div style={s.card}>
        <SectionTitle title="Container" doc="container" />
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
          <Field label="extensions" hint="VS Code extensions installed in every container; add ids as publisher.name.">
            <ListEditor fixed={d.builtin_extensions} fixedTitle="Always installed" value={asList(data.extensions)} onChange={(v) => set(['extensions'], v)}
              placeholder="publisher.name, e.g. ms-python.python" pattern={EXTENSION_ID} hint="publisher.name" />
          </Field>
          <Field label="tools" hint="Ubuntu packages baked into the tools image next to the AWS CLI and Terraform; a new set builds a new image once.">
            <ListEditor fixed={d.builtin_tools} fixedTitle="Always in the image" value={asList(data.tools)} onChange={(v) => set(['tools'], v)}
              placeholder="package name, e.g. jq ripgrep" pattern={PACKAGE_NAME} hint="an Ubuntu package name" />
          </Field>
          <Field label="claude_cli" hint="Build the Claude Code CLI into the tools image (the VS Code extension needs no CLI).">
            {bool(['claude_cli'], config.claude_cli)}
          </Field>
          <Field label="debug_renewal_seconds" hint="Debug aid: renew credentials when fewer than this many seconds remain.">
            {text(['debug_renewal_seconds'], config.debug_renewal_seconds ?? 'default (1200)', { type: 'number' })}
          </Field>
        </div>
        {!org && (
          <Field label="orgs_dir" hint="Where the organization files live (main config only); point it at a shared folder to share them with a team.">
            {text(['orgs_dir'], config.orgs_dir || d.orgs_dir, { mono: true })}
          </Field>
        )}
      </div>
    </>
  );
}

/** A settings card's heading, with a link to the guide that explains it. */
function SectionTitle({ title, doc }: { title: string; doc: string }) {
  return (
    <div style={{ ...s.row, justifyContent: 'space-between', alignItems: 'baseline' }}>
      <h3 style={s.h3}>{title}</h3>
      <a href={`#/docs/${doc}`} style={{ fontSize: 12, color: colors.primary }}>Guide →</a>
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

function GitCredentialsEditor({ value, onChange }: { value: GitCredential[]; onChange: (v: GitCredential[]) => void }) {
  const [draft, setDraft] = useState<{ host: string; token_file: string; remotes: string }>({ host: '', token_file: '', remotes: '' });
  const remotes = (text: string) => text.split(/[\s,]+/).map((r) => r.trim()).filter(Boolean);
  const commit = () => {
    if (!draft.host.trim() || !draft.token_file.trim()) return;
    const entry: GitCredential = { host: draft.host.trim(), token_file: draft.token_file.trim() };
    if (remotes(draft.remotes).length) entry.remotes = remotes(draft.remotes);
    onChange([...value, entry]);
    setDraft({ host: '', token_file: '', remotes: '' });
  };
  return (
    <div>
      {value.map((c, i) => (
        <div key={`${c.host}-${i}`} style={{ ...s.row, marginBottom: 6 }}>
          <input style={{ ...s.input, ...s.mono }} value={c.host} readOnly />
          <input style={{ ...s.input, ...s.mono }} value={c.token_file} readOnly />
          <input style={{ ...s.input, ...s.mono }} value={(c.remotes || ['*']).join(', ')}
            onChange={(e) => onChange(value.map((x, j) => j === i ? { ...x, remotes: remotes(e.target.value) } : x))} />
          <Button small kind="danger" onClick={() => onChange(value.filter((_, j) => j !== i))}>✕</Button>
        </div>
      ))}
      <div style={s.row}>
        <input style={{ ...s.input, ...s.mono }} value={draft.host} placeholder="github.com" onChange={(e) => setDraft({ ...draft, host: e.target.value })} />
        <input style={{ ...s.input, ...s.mono }} value={draft.token_file} placeholder="~/.cactus/git/github.token" onChange={(e) => setDraft({ ...draft, token_file: e.target.value })} />
        <input style={{ ...s.input, ...s.mono }} value={draft.remotes} placeholder="acme/*, acme/tools" onChange={(e) => setDraft({ ...draft, remotes: e.target.value })}
          onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); commit(); } }} />
        <Button small onClick={commit} disabled={!draft.host.trim() || !draft.token_file.trim()}>Add</Button>
      </div>
    </div>
  );
}

/**
 * true / false, nothing else: a key the file does not set shows the value that
 * applies (the main config's for an organization, else the built-in default).
 */
function BoolSelect({ value, effective, onChange }: { value: boolean | undefined; effective: boolean; onChange: (v: boolean) => void }) {
  return (
    <select style={s.input} value={String(value ?? effective)} onChange={(e) => onChange(e.target.value === 'true')}>
      <option value="true">true</option>
      <option value="false">false</option>
    </select>
  );
}

function SpecEditor({ value, placeholderManaged, onChange }: { value: PolicySpec; placeholderManaged?: string; onChange: (v: PolicySpec) => void }) {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
      <div>
        <label style={s.label}>managed (one per line)</label>
        <textarea style={{ ...s.input, ...s.mono, minHeight: 60 }} value={value.managed.join('\n')} placeholder={placeholderManaged || 'ReadOnlyAccess'} onChange={(e) => onChange({ ...value, managed: parseList(e.target.value) })} />
      </div>
      <div>
        <label style={s.label}>inline (JSON policy file)</label>
        <InlinePolicyInput value={value.inline || ''} onChange={(v) => onChange({ ...value, inline: v || null })} title="Inline policy file" />
      </div>
    </div>
  );
}

function KeyValueEditor({ value, keyPlaceholder, valuePlaceholder, onChange }: { value: Record<string, string>; keyPlaceholder: string; valuePlaceholder: string; onChange: (v: Record<string, string>) => void }) {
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
          <input style={{ ...s.input, ...s.mono }} value={k} readOnly />
          <input style={s.input} value={v} onChange={(e) => onChange({ ...value, [k]: e.target.value })} />
          <Button small kind="danger" onClick={() => { const next = { ...value }; delete next[k]; onChange(next); }}>✕</Button>
        </div>
      ))}
      <div style={s.row}>
        <input style={{ ...s.input, ...s.mono }} value={draft[0]} placeholder={keyPlaceholder} onChange={(e) => setDraft([e.target.value, draft[1]])} />
        <input style={s.input} value={draft[1]} placeholder={valuePlaceholder} onChange={(e) => setDraft([draft[0], e.target.value])} onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); commit(); } }} />
        <Button small onClick={commit} disabled={!draft[0].trim() || !draft[1].trim()}>Add</Button>
      </div>
    </div>
  );
}
