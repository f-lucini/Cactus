/**
 * Settings page: read and edit ~/.cactus/cactus.yaml.
 *
 * The form edits the file's own mapping: a field left empty is removed from
 * the file and the built-in default applies (shown as the placeholder). The
 * raw tab edits the YAML text, comments included.
 */

import { useCallback, useEffect, useState } from 'react';
import * as api from '../api';
import type { ConfigResponse, EscalationLevel, PolicyRule, PolicySpec, ReportLevel, SessionEscalationLevel } from '../types';
import { Button, Field, colors, s } from '../ui';
import { PathInput } from '../components/PathPicker';
import { InlinePolicyInput } from '../components/PolicyJsonModal';
import { EscalationSlider } from '../components/EscalationSlider';
import { ListEditor } from '../components/ListEditor';
import { OrgSwitcher } from '../components/OrgSwitcher';

type Data = Record<string, unknown>;

const EXTENSION_ID = /^[A-Za-z0-9][A-Za-z0-9-]{0,63}\.[A-Za-z0-9][A-Za-z0-9-]{0,63}$/;
const PACKAGE_NAME = /^[a-z0-9][a-z0-9+.-]{1,63}$/;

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

function listText(value: unknown): string {
  return asList(value).join('\n');
}

function parseList(text: string): string[] {
  return text.split(/[\n,]/).map((x) => x.trim()).filter(Boolean);
}

function spec(value: unknown): PolicySpec {
  const r = asRecord(value);
  return { managed: asList(r.managed), inline: typeof r.inline === 'string' ? r.inline : null };
}

export function SettingsPage() {
  const [config, setConfig] = useState<ConfigResponse | null>(null);
  const [data, setData] = useState<Data>({});
  const [raw, setRaw] = useState('');
  const [tab, setTab] = useState<'form' | 'raw' | 'orgs'>('form');
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);

  const load = useCallback(async () => {
    try {
      const [cfg, file] = await Promise.all([api.getConfig(), api.getConfigFile()]);
      setConfig(cfg);
      setData(cfg.file_data);
      // If file doesn't exist, provide a default template for raw mode
      const rawContent = file.exists ? file.content : `# Cactus configuration
# See the documentation for all options: ${cfg.config_path}

# AWS profiles to include (names or globs)
# profiles: [default]

# IAM role assumed in every account
# role_name: CactusAgentRole

# Session policies per profile
# policies:
#   default:
#     managed: [ReadOnlyAccess]
#   rules:
#     - match: ["dev-*"]
#       managed: [PowerUserAccess]

# Permission requests (managed CLAUDE.md + cactus-perm)
# ask_access: true

# Escalation guard for session policies
# escalation_guard: off

# Report settings
# analysis:
#   auto: true
#   delay_minutes: 5
#   level: critical
`;
      setRaw(rawContent);
      setDirty(false);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load configuration');
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const set = (key: string, value: unknown) => {
    setDirty(true);
    setSaved(null);
    setData((d) => {
      const next = { ...d };
      const empty =
        value === undefined || value === '' || (Array.isArray(value) && value.length === 0) ||
        (value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value as object).length === 0);
      if (empty) delete next[key];
      else next[key] = value;
      return next;
    });
  };

  const setNested = (key: string, sub: string, value: unknown) => {
    const current = asRecord(data[key]);
    const next = { ...current };
    if (value === undefined || value === '' || value === null) delete next[sub];
    else next[sub] = value;
    set(key, next);
  };

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      if (tab === 'form') {
        const cfg = await api.saveConfig(data);
        setConfig(cfg);
        setData(cfg.file_data);
        setRaw((await api.getConfigFile()).content);
      } else {
        const file = await api.saveConfigFile(raw);
        setRaw(file.content);
        const cfg = await api.getConfig();
        setConfig(cfg);
        setData(cfg.file_data);
      }
      setDirty(false);
      setSaved(`Saved to ${config?.config_path}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to save');
    } finally {
      setSaving(false);
    }
  };

  if (!config) {
    return error ? <div style={s.error}>{error}</div> : <div style={s.empty}>Loading configuration…</div>;
  }

  const d = config.defaults;
  const policies = asRecord(data.policies);
  const hasDefaultKey = 'default' in policies;
  const defaultSpec = hasDefaultKey ? (policies.default === null ? null : spec(policies.default)) : d.policies.default;
  const rules: PolicyRule[] = (Array.isArray(policies.rules) ? (policies.rules as unknown[]) : []).map((r) => {
    const rec = asRecord(r);
    return { match: asList(rec.match), ...spec(rec) };
  });
  const analysis = asRecord(data.analysis);
  const guardLevel = sessionLevel(data.escalation_guard);
  const roles = asRecord(data.roles);

  const setPolicies = (patch: Record<string, unknown>) => set('policies', { ...policies, ...patch });
  const setRules = (next: PolicyRule[]) =>
    setPolicies({ rules: next.map((r) => ({ match: r.match, managed: r.managed, ...(r.inline ? { inline: r.inline } : {}) })) });

  return (
    <div>
      <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 16 }}>
        <div>
          <h2 style={s.h2}>Settings</h2>
          <div style={{ ...s.muted, ...s.mono }}>
            {config.config_path} {config.config_exists ? '' : '(not created yet: defaults apply)'}
            {config.org ? ` · organization: ${config.org}` : ''}
          </div>
        </div>
        <div style={s.row}>
          <Button kind={tab === 'form' ? 'primary' : 'secondary'} onClick={() => setTab('form')}>Form</Button>
          <Button kind={tab === 'raw' ? 'primary' : 'secondary'} onClick={() => setTab('raw')}>Raw YAML</Button>
          <Button kind={tab === 'orgs' ? 'primary' : 'secondary'} onClick={() => setTab('orgs')}>Organizations</Button>
          {tab !== 'orgs' && <Button onClick={load} disabled={saving}>Reload</Button>}
          {tab !== 'orgs' && (
            <Button kind="success" onClick={save} disabled={saving || !dirty}>{saving ? 'Saving…' : 'Save'}</Button>
          )}
        </div>
      </div>

      {error && <div style={s.error}>{error}</div>}
      {saved && <div style={s.success}>{saved}</div>}

      {tab === 'orgs' ? (
        <OrgSwitcher />
      ) : tab === 'raw' ? (
        <div style={s.card}>
          <textarea
            style={{ ...s.input, ...s.mono, minHeight: 480, resize: 'vertical' }}
            value={raw}
            spellCheck={false}
            onChange={(e) => { setRaw(e.target.value); setDirty(true); setSaved(null); }}
          />
          <div style={s.hint}>Validated like the file is on load before it is written. Known keys: {d.known_keys.join(', ')}.</div>
        </div>
      ) : (
        <>
          <div style={s.card}>
            <h3 style={s.h3}>Profiles and roles</h3>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
              <Field label="profiles" hint="Host profiles (names or globs), one per line. Each profile keeps its exact name in the container.">
                <textarea style={{ ...s.input, ...s.mono, minHeight: 80 }} value={listText(data.profiles)} placeholder={d.profiles.join('\n')} onChange={(e) => set('profiles', parseList(e.target.value))} />
              </Field>
              <div>
                <Field label="role_name" hint="IAM role assumed in every account.">
                  <input style={s.input} value={String(data.role_name ?? '')} placeholder={d.role_name} onChange={(e) => set('role_name', e.target.value)} />
                </Field>
                <Field label="region" hint="AWS region for STS; empty = the profile's own.">
                  <input style={s.input} value={String(data.region ?? '')} placeholder="from profile" onChange={(e) => set('region', e.target.value)} />
                </Field>
              </div>
            </div>
            <Field label="roles" hint="Profile glob → IAM role name, first match wins; overrides role_name for the matching profiles.">
              <KeyValueEditor value={roles as Record<string, string>} keyPlaceholder="prod-*" valuePlaceholder="CactusAgentRoleProd" onChange={(v) => set('roles', v)} />
            </Field>
            <Field label="default_profile" hint="Profile name to also export as [default] in the container. If set, the profile's credentials are available as both [profile NAME] and [default].">
              <input style={s.input} value={String(data.default_profile ?? '')} placeholder="none (no [default] section)" onChange={(e) => set('default_profile', e.target.value || undefined)} />
            </Field>
          </div>

          <div style={s.card}>
            <h3 style={s.h3}>Session policies</h3>
            <Field label="policies.default" hint="What a profile matching no rule gets. 'No default' fails closed: such a profile gets no credentials.">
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
            <h3 style={s.h3}>Escalation guard and permission requests</h3>
            <Field
              label="escalation_guard"
              hint="The default deny set added to every session's inline policy (a session can pick another under Advanced). The deployed role has its own level, chosen when the CloudFormation template is deployed (EscalationGuardLevel); it is not a config setting."
            >
              <EscalationSlider
                value={guardLevel}
                onChange={(v: EscalationLevel | null) => set('escalation_guard', v ?? '')}
                levels={d.escalation_levels}
                defaultLevel={d.escalation_guard.level}
                costs={d.escalation_costs}
                maxChars={d.inline_policy_max_chars}
              />
            </Field>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
              <Field label="ask_access" hint="Managed CLAUDE.md with the session's policies, and cactus-perm for permission requests.">
                <TriState value={data.ask_access as boolean | undefined} defaultValue={d.ask_access} onChange={(v) => set('ask_access', v)} />
              </Field>
              <Field label="editor" hint="Editor for the terminal's `e` answer (the UI edits in the browser).">
                <input style={s.input} value={String(data.editor ?? '')} placeholder="$VISUAL / $EDITOR / nano / vi" onChange={(e) => set('editor', e.target.value)} />
              </Field>
            </div>
          </div>

          <div style={s.card}>
            <h3 style={s.h3}>Activity report (analysis)</h3>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
              <Field label="analysis.auto" hint="Run the report on its own after a session ends.">
                <TriState value={analysis.auto as boolean | undefined} defaultValue={d.analysis.auto} onChange={(v) => setNested('analysis', 'auto', v)} />
              </Field>
              <Field label="analysis.delay_minutes" hint="Wait for CloudTrail to catch up before the automatic report.">
                <input type="number" min={0} style={s.input} value={analysis.delay_minutes == null ? '' : String(analysis.delay_minutes)} placeholder={String(d.analysis.delay_minutes)} onChange={(e) => setNested('analysis', 'delay_minutes', e.target.value === '' ? undefined : Number(e.target.value))} />
              </Field>
              <Field label="analysis.level" hint="critical: write events; low also analyses read events.">
                <select style={s.input} value={String(analysis.level ?? '')} onChange={(e) => setNested('analysis', 'level', e.target.value)}>
                  <option value="">default ({d.analysis.level})</option>
                  {d.analysis_levels.map((l: ReportLevel) => <option key={l} value={l}>{l}</option>)}
                </select>
              </Field>
              <Field label="analysis.image" hint="Docker image of the analysis sandbox.">
                <input style={s.input} value={String(analysis.image ?? '')} placeholder={d.analysis.image} onChange={(e) => setNested('analysis', 'image', e.target.value)} />
              </Field>
              <div style={{ gridColumn: '1 / -1' }}>
                <Field label="analysis.token_file" hint="A `claude setup-token` token or an API key for the analysis; without it the sessions' shared Claude login is used.">
                  <PathInput value={String(analysis.token_file ?? '')} onChange={(v) => setNested('analysis', 'token_file', v)} mode="file" placeholder={d.analysis.token_file} title="Choose the token file" />
                </Field>
              </div>
            </div>
          </div>

          <div style={s.card}>
            <h3 style={s.h3}>Container</h3>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
              <Field label="extensions" hint="VS Code extensions installed in every container. The locked one is always there; add ids as publisher.name.">
                <ListEditor
                  fixed={d.builtin_extensions}
                  fixedTitle="Always installed"
                  value={asList(data.extensions)}
                  onChange={(v) => set('extensions', v)}
                  placeholder="publisher.name, e.g. ms-python.python"
                  pattern={EXTENSION_ID}
                  hint="publisher.name"
                />
              </Field>
              <Field label="tools" hint="Ubuntu packages baked into the tools image next to the AWS CLI and Terraform. A new set builds a new image once (docs: Adding extensions and tools).">
                <ListEditor
                  fixed={d.builtin_tools}
                  fixedTitle="Always in the image"
                  value={asList(data.tools)}
                  onChange={(v) => set('tools', v)}
                  placeholder="package name, e.g. jq ripgrep"
                  pattern={PACKAGE_NAME}
                  hint="an Ubuntu package name"
                />
              </Field>
              <Field label="claude_cli" hint="Build the Claude Code CLI into the tools image (the VS Code extension needs no CLI).">
                <TriState value={data.claude_cli as boolean | undefined} defaultValue={d.claude_cli} onChange={(v) => set('claude_cli', v)} />
              </Field>
              <Field label="forward_host_sockets" hint="Let VS Code forward the host gpg-agent and X11 sockets into the container (blocked by default: both are container-to-host bridges; see Security model).">
                <TriState value={data.forward_host_sockets as boolean | undefined} defaultValue={d.forward_host_sockets} onChange={(v) => set('forward_host_sockets', v)} />
              </Field>
              <Field label="debug_renewal_seconds" hint="Debug aid: renew credentials when fewer than this many seconds remain.">
                <input type="number" min={1} style={s.input} value={data.debug_renewal_seconds == null ? '' : String(data.debug_renewal_seconds)} placeholder="default" onChange={(e) => set('debug_renewal_seconds', e.target.value === '' ? undefined : Number(e.target.value))} />
              </Field>
            </div>
          </div>
        </>
      )}
    </div>
  );
}

function TriState({ value, defaultValue, onChange }: { value: boolean | undefined; defaultValue: boolean; onChange: (v: boolean | undefined) => void }) {
  const current = value === undefined ? '' : String(value);
  return (
    <select style={s.input} value={current} onChange={(e) => onChange(e.target.value === '' ? undefined : e.target.value === 'true')}>
      <option value="">default ({String(defaultValue)})</option>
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
