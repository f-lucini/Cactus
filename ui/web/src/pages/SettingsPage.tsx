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

import { createContext, useCallback, useContext, useEffect, useId, useState, type CSSProperties, type ReactNode } from 'react';
import * as api from '../api';
import type { AnalysisEngine, AuthMode, ConfigResponse, EscalationLevel, GitCredential, OrgList, PolicyRule, PolicySpec, RemoteTemplate, ReportLevel, SessionEscalationLevel } from '../types';
import { Button, DefaultSelect, Field, PageHeader, colors, s } from '../ui';
import { ChannelSetup } from '../components/ChannelSetup';
import { RemoteCleanup } from '../components/RemoteCleanup';
import { RemoteSetup } from '../components/RemoteSetup';
import { InlinePolicyInput } from '../components/PolicyJsonModal';
import { EscalationSlider } from '../components/EscalationSlider';
import { BuiltInList, ListEditor } from '../components/ListEditor';
import { GitCredentialsEditor } from '../components/GitCredentialsEditor';
import { TemplatesEditor } from '../components/TemplatesEditor';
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
  // The file's mapping as loaded or last saved: what the sections' unsaved marks compare with.
  const [original, setOriginal] = useState<Data>({});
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
      setOriginal(cfg.file_data);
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
        setOriginal(cfg.file_data);
        setRaw((await api.getConfigFile(org)).content);
      } else {
        const file = await api.saveConfigFile(raw, org);
        setRaw(file.content);
        const cfg = await api.getConfig(org);
        setConfig(cfg);
        setData(cfg.file_data);
        setOriginal(cfg.file_data);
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
  // The form's sections with a change not saved yet (the raw tab's text has no sections).
  const changed = SECTIONS.map((_, i) => tab === 'form' && SECTION_KEYS[i].some((k) => JSON.stringify(data[k]) !== JSON.stringify(original[k])));
  const changedTitles = SECTIONS.filter((_, i) => changed[i]).map(([, title]) => title);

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
        <ConfigForm config={config} data={data} org={org} set={set} changed={changed} onRemoteNetwork={(subnet, isPublic) => {
          // Set up wrote them to the main config: read it again, or, with changes not saved, keep them in the form.
          if (!dirty && !org) { void load(org); return; }
          set(['remote', 'subnet'], subnet);
          set(['remote', 'public_subnet'], isPublic);
        }} />
      )}

      {/* Save and Discard stay in reach at the bottom of the window, with what is not saved yet. */}
      {selected !== NEW_ORG && config && (
        <div style={styles.saveBar} role="region" aria-label="Save the configuration">
          <span style={{ ...s.row, gap: 8, fontSize: 13, color: dirty ? colors.text : colors.muted, minWidth: 0 }}>
            {dirty && <span aria-hidden style={styles.dirtyDot} />}
            {dirty
              ? `Unsaved changes${changedTitles.length ? ` in ${changedTitles.join(', ')}` : ''}`
              : 'No unsaved changes'}
          </span>
          <div style={s.row}>
            <Button onClick={() => void load(org)} disabled={saving || !dirty}>Discard</Button>
            <Button kind="primary" onClick={save} disabled={saving || !dirty}>{saving ? 'Saving…' : 'Save'}</Button>
          </div>
        </div>
      )}
    </div>
  );
}

function ConfigForm({ config, data, org, set, changed, onRemoteNetwork }: {
  config: ConfigResponse;
  /** Set up made a network: its subnet, and whether it is public. */
  onRemoteNetwork: (subnet: string, isPublic: boolean) => void;
  data: Data;
  org: string | null;
  set: (path: string[], value: unknown) => void;
  /** Per section: a change not saved yet. */
  changed: boolean[];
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
  // A remote session with no agent runs Cursor's or Kiro's own CLI (remote_agent in src/remote.py).
  const nativeCli = agents.length === 0 && (ide === 'cursor' || ide === 'kiro');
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
  // What the remote section shows depends on the way the session's credentials come.
  const credentials = String(getPath(data, ['remote', 'credentials']) ?? config.remote.credentials ?? 'user');
  // The section shown (one at a time, unless "Show all"): a link opens it, `#/settings/<section>` too.
  const [current, setCurrent] = useState(sectionFromHash);
  const [showAll, setShowAll] = useState(loadShowAll);
  useEffect(() => {
    const onHash = () => setCurrent(sectionFromHash());
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  // With every section shown, the one in view is marked in the links (the first whose top is in the upper part of the window).
  useEffect(() => {
    if (!showAll || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver((seen) => {
      const top = seen.filter((e) => e.isIntersecting).sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top)[0];
      if (top) setCurrent(top.target.id);
    }, { rootMargin: '-10% 0px -75% 0px' });
    for (const [id] of SECTIONS) {
      const el = document.getElementById(id);
      if (el) observer.observe(el);
    }
    return () => observer.disconnect();
  }, [showAll]);
  const open = (id: string) => {
    setCurrent(id);
    // Kept in the address, so a reload (or a link) opens the same section.
    window.history.replaceState(null, '', `#/settings/${id.replace('settings-', '')}`);
    if (showAll) document.getElementById(id)?.scrollIntoView({ block: 'start' });
    else window.scrollTo({ top: 0 });
  };

  const bool = (path: string[], effective: boolean) => (id: string) => (
    <BoolSelect id={id} value={getPath(data, path) as boolean | undefined} effective={effective} onChange={(v) => set(path, v)} />
  );

  return (
    <ShownSection.Provider value={showAll ? null : current}>
    <div className="settings-layout">
      {/* The sections' links, by what they are for, stay in view: a column on the left, a bar on top in a narrow window. */}
      <nav aria-label="Sections" className="settings-nav" style={styles.sectionNav}>
        {NAV_GROUPS.map(([group, ids]) => (
          <div key={group} style={{ display: 'contents' }}>
            <div className="settings-group" aria-hidden>{group}</div>
            {ids.map((id) => {
              const i = SECTIONS.findIndex(([sid]) => sid === id);
              const [, title, , label] = SECTIONS[i];
              return (
                <a key={id} href={`#/settings/${id.replace('settings-', '')}`} onClick={(e) => { e.preventDefault(); open(id); }}
                  className="section-link" aria-current={current === id ? 'location' : undefined}
                  style={{ ...styles.sectionLink, ...(current === id ? styles.sectionLinkOn : {}) }} title={title}>
                  <span style={{ flex: 1 }}>{label}</span>
                  {NEW_SECTIONS.has(id) && <span style={styles.newTag}>new</span>}
                  {changed[i] && <span style={styles.dirtyDot} aria-label="unsaved changes" />}
                </a>
              );
            })}
          </div>
        ))}
        <label style={{ ...s.checkbox, fontSize: 12, color: colors.muted, padding: '12px 10px 0' }}>
          <input type="checkbox" checked={showAll} onChange={(e) => { setShowAll(e.target.checked); saveShowAll(e.target.checked); }} />
          Show all sections
        </label>
      </nav>
      <div style={{ minWidth: 0 }}>

      <Section n={1}>
        <div style={GRID}>
          <KeyField label="profiles" hint="Host profiles (names or globs), one per line. An empty list in the file means no AWS.">
            {(id) => <textarea id={id} style={{ ...s.input, ...s.mono, minHeight: 80 }} value={asList(data.profiles).join('\n')} placeholder={config.profiles.join('\n')} onChange={(e) => set(['profiles'], parseList(e.target.value))} />}
          </KeyField>
          <KeyField label="role_name" hint="The role assumed in every account: the ceiling of every session.">{text(['role_name'], config.role_name)}</KeyField>
        </div>
        <More>
          <div style={GRID}>
            <KeyField label="default_profile" hint="Also the container's [default].">
              {text(['default_profile'], config.default_profile || 'none')}
            </KeyField>
            <KeyField label="region" hint="For the STS calls; empty = each profile's.">{text(['region'], config.region || 'from profile')}</KeyField>
          </div>
          <KeyField label="roles" hint="Profile glob → role name, first match wins, for accounts whose role has another name.">
            <KeyValueEditor value={asRecord(data.roles) as Record<string, string>} keyLabel="Profile glob" keyPlaceholder="net-*"
              valueLabel="Role name" valuePlaceholder="CactusNetworkAdmin" onChange={(v) => set(['roles'], v)} />
          </KeyField>
          <KeyField label="no_role" hint="Profiles that assume a role of their own account with the session policy, instead of the cactus role: the one they switch to (role_arn, from their source_profile), or the role named here, assumed from the source profile named here (an SSO profile then stands for its account). First match wins. No ceiling but that role's own policy: not recommended (docs: Using the terminal, Without the cactus role).">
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
          </KeyField>
        </More>
      </Section>

      <Section n={2}>
        <KeyField label="policies.default" hint="For a profile no rule matches. Without one such a profile gets no credentials.">
          <label style={{ ...s.checkbox, marginBottom: 8 }}>
            <input type="checkbox" checked={defaultSpec !== null} onChange={(e) => setPolicies({ default: e.target.checked ? { managed: d.policies.default.managed } : null })} />
            Provide a default policy
          </label>
          {defaultSpec !== null && (
            <SpecEditor value={defaultSpec} placeholderManaged={d.policies.default.managed.join('\n')} onChange={(v) => setPolicies({ default: { managed: v.managed, ...(v.inline ? { inline: v.inline } : {}) } })} />
          )}
        </KeyField>
        <KeyField label="policies.rules" hint="First match wins. Managed policies: readonly, poweruser, a name or an ARN; inline: a JSON file.">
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
        </KeyField>
        <KeyField label="escalation_guard" hint="Denies added to every session policy; a session can pick another level. Raised to medium on its own for a profile that can escalate through IAM.">
          <EscalationSlider
            value={sessionLevel(data.escalation_guard)}
            onChange={(v: EscalationLevel | null) => set(['escalation_guard'], v ?? '')}
            levels={d.escalation_levels}
            defaultLevel={config.escalation_guard.level}
            costs={d.escalation_costs}
            maxChars={d.inline_policy_max_chars}
          />
        </KeyField>
      </Section>

      <Section n={3}>
        <div style={GRID}>
          <KeyField label="ask_access" hint="cactus-perm in the container, and the session's instructions to the agent.">
            {bool(['ask_access'], config.ask_access)}
          </KeyField>
          <KeyField label="editor" hint="Opens to edit a request from the terminal.">
            {text(['editor'], config.editor || '$VISUAL / $EDITOR / nano / vi')}
          </KeyField>
        </div>
        <More title="IAM Access Analyzer checks">
          <div style={{ ...s.hint, marginBottom: 8 }}>
            Advice shown with a request, never a decision. They run only when the scan after a session is on (<span style={s.mono}>analysis.auto_minutes</span> above 0).
            {!config.analysis.auto_minutes && <strong> Currently off.</strong>}
          </div>
          <div style={GRID}>
            <KeyField label="policy_validation.validate" hint="ValidatePolicy (free).">
              {bool(['policy_validation', 'validate'], config.policy_validation.validate)}
            </KeyField>
            <KeyField label="policy_validation.auto_fix" hint="Offer the corrected policy.">
              {bool(['policy_validation', 'auto_fix'], config.policy_validation.auto_fix)}
            </KeyField>
            <KeyField label="policy_validation.check_access_not_granted" hint="Check the critical actions (billed).">
              {bool(['policy_validation', 'check_access_not_granted'], config.policy_validation.check_access_not_granted)}
            </KeyField>
          </div>
          <KeyField label="policy_validation.critical_actions" hint="service:Action, no wildcards, at most 100.">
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
          </KeyField>
        </More>
      </Section>

      <Section n={4}>
        <div style={GRID}>
          <KeyField label="agent" hint={`${fileAgents.length || fileNone ? '' : `Not set: ${ownAi ? `none, ${ide}'s own AI` : 'Claude Code'}. `}None ticked: the editor's own AI (Cursor, Kiro). The first ticked is the primary one.`}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14, paddingTop: 6 }}>
              {(d.agents || []).map((a) => (
                <label key={a.value} style={{ ...s.checkbox, fontSize: 13 }}>
                  <input type="checkbox" checked={agents.includes(a.value)} onChange={(e) => toggleAgent(a.value, e.target.checked)} />
                  {a.label}{a.experimental ? ' (experimental)' : ''}
                </label>
              ))}
            </div>
          </KeyField>
          <KeyField label="ide" hint="Its command (code, cursor, kiro) must be on the PATH.">
            {(id) => (
              <DefaultSelect id={id} value={String(data.ide ?? '')} onChange={(v) => set(['ide'], v || undefined)} configValue={d.ide} defaultTag="default"
                options={(d.ides || []).map((i) => ({ value: i.value, label: `${i.label}${i.experimental ? ' (experimental)' : ''}` }))} />
            )}
          </KeyField>
          <KeyField label="attach" hint="ssh: through docker exec, nothing of this computer's forwarded. dev-container (VS Code, Cursor): their Dev Containers extension, which forwards your SSH agent (and, in VS Code, git and Docker credentials) into the container. Kiro attaches over SSH only.">
            {(id) => (
              <DefaultSelect id={id} value={String(data.attach ?? '')} onChange={(v) => set(['attach'], v || undefined)} configValue={d.attach || 'ssh'} defaultTag="default"
                options={[{ value: 'ssh', label: 'ssh' }, { value: 'dev-container', label: 'dev-container (forwards your SSH agent and credentials)' }]} />
            )}
          </KeyField>
          <KeyField label="auth.mode" hint="login: the agent's own sign-in. bedrock: Amazon Bedrock through a profile you prepared.">
            {(id) => (
              <select id={id} style={s.input} value={String(getPath(data, ['auth', 'mode']) ?? (typeof data.auth === 'string' ? data.auth : config.auth.mode))}
                onChange={(e) => set(['auth'], { ...asRecord(data.auth), mode: e.target.value })}>
                {d.auth_modes.map((m: AuthMode) => <option key={m} value={m}>{m}</option>)}
              </select>
            )}
          </KeyField>
        </div>
        {bedrockMode && (
          <div style={GRID}>
            <KeyField label="auth.agent_profile" hint="Host profile for the agent; its temporary credentials reach the container.">
              {text(['auth', 'agent_profile'], config.auth.agent_profile || 'required', { mono: true })}
            </KeyField>
            <KeyField label="auth.region" hint="Empty = the profile's.">
              {text(['auth', 'region'], config.auth.region || 'from profile')}
            </KeyField>
            <KeyField label="auth.model" hint="Optional model or inference profile id.">
              {text(['auth', 'model'], config.auth.model || "the agent's default", { mono: true })}
            </KeyField>
          </div>
        )}
        <div style={GRID}>
          <KeyField label="extensions" hint="Installed in every container (publisher.name). Hover Live Preview and click ✕ to leave it out.">
            {(id) => <BuiltInList id={id} fixed={builtinExtensions(d, agents, ide)} fixedTitle="Built in, for the agents and the editor above"
              removable={d.removable_extensions || []} list={asList(data.extensions)} onChange={(v) => set(['extensions'], v)}
              placeholder="e.g. ms-python.python" pattern={EXTENSION_ID} hint="publisher.name" />}
          </KeyField>
          <KeyField label="tools" hint="Ubuntu packages in the tools image; a new set builds a new image once. Hover aws-cli or terraform and click ✕ to leave it out.">
            {(id) => <BuiltInList id={id} fixed={d.builtin_tools} fixedTitle="Built in" removable={d.removable_tools || []}
              list={asList(data.tools)} onChange={(v) => set(['tools'], v)}
              placeholder="e.g. jq" pattern={PACKAGE_NAME} hint="an Ubuntu package name" />}
          </KeyField>
        </div>
        <More>
          <div style={GRID}>
            <KeyField label="agent_cli" hint="Also install the agents' CLI in the image (the extensions need none).">
              {bool(['agent_cli'], config.agent_cli)}
            </KeyField>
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
            <KeyField label="egress.mode" hint="open: anything is reachable. allowlist: HTTPS to the hosts below only, through the session's proxy.">
              {(id) => (
                <select id={id} style={s.input} value={egressMode} onChange={(e) => setEgress('mode', e.target.value)}>
                  {d.egress_modes.map((m: string) => <option key={m} value={m}>{m}</option>)}
                </select>
              )}
            </KeyField>
            <KeyField label="egress.packages" hint="PyPI, npm and the Terraform registry.">
              {bool(['egress', 'packages'], config.egress.packages)}
            </KeyField>
            <KeyField label="egress.analysis" hint="Confine the analysis sandbox to the model's API (always on with auth: bedrock).">
              {bool(['egress', 'analysis'], config.egress.analysis)}
            </KeyField>
          </div>
          <More title={egressMode === 'allowlist' ? 'Allowlist hosts' : 'Allowlist hosts (for sessions started with allowlist)'} open={egressMode === 'allowlist'}>
            <KeyField label="egress.allow" hint="Extra hosts: example.com or *.example.com; only these may resolve to private addresses. Hover a built-in host and click ✕ to deny it.">
              {(id) => <ListEditor id={id} fixed={egressBuiltin} fixedTitle="Built in, for the agents and the editor above"
                takeBack={egressBuiltin} struck={(h) => deniedBy(h, egressDeny)}
                onTakeBack={(h) => setEgress('deny', [...egressDeny, h])}
                restorable={() => true} onRestore={(h) => setEgress('deny', egressDeny.filter((x) => !deniedBy(h, [x])))}
                value={asList(getPath(data, ['egress', 'allow']))} onChange={(v) => setEgress('allow', v)}
                placeholder="registry.example.com or *.example.com" pattern={EGRESS_HOST} hint="a host name or *.domain" />}
            </KeyField>
            <KeyField label="egress.deny" hint="Checked first, so it wins over allow. Built in: endpoints anyone can own under amazonaws.com (the AWS APIs stay reachable); ✕ lifts one (egress.undeny).">
              {(id) => <ListEditor id={id} fixed={d.egress_builtin.denied} fixedTitle={BUILTIN_DENY_TITLE} value={egressDeny.filter(shownInDeny)}
                onChange={(v) => setEgress('deny', [...new Set([...egressDeny.filter((h) => !shownInDeny(h)), ...v])])}
                takeBack={d.egress_builtin.denied} takeBackTitle={LIFT_TITLE} struckTitle={LIFTED_TITLE}
                struck={(e) => egressUndeny.includes(e)} onTakeBack={(e) => setEgress('undeny', [...egressUndeny, e])}
                restorable={() => true} onRestore={(e) => setEgress('undeny', egressUndeny.filter((x) => x !== e))}
                placeholder="marketplace.visualstudio.com" pattern={EGRESS_HOST} hint="a host name or *.domain" />}
            </KeyField>
            <KeyField label="egress.upstream" hint="Only when your network reaches the internet through a proxy of its own: http://HOST:PORT. The allowlist is checked first, then that proxy opens the connection. No password: a proxy that asks for one needs a local helper (docs: Network access).">
              {(id) => <input id={id} style={{ ...s.input, ...s.mono }} value={String(getPath(data, ['egress', 'upstream']) ?? '')}
                placeholder={config.egress.upstream || 'none: direct'} onChange={(e) => setEgress('upstream', e.target.value || undefined)} />}
            </KeyField>
          </More>
        </Sub>
        <Sub title="Git">
          <div style={GRID}>
            <KeyField label="git.identity" hint="host: user.name and user.email from your git config.">
              {(id) => (
                <select id={id} style={s.input} value={gitIdentity(data.git, config.git.identity)}
                  onChange={(e) => set(['git', 'identity'], e.target.value === 'set'
                    ? { name: config.git.name || '', email: config.git.email || '' } : e.target.value)}>
                  <option value="host">host</option>
                  <option value="none">none</option>
                  <option value="set">set</option>
                </select>
              )}
            </KeyField>
            {gitIdentity(data.git, config.git.identity) === 'set' && <>
              <KeyField label="git.identity.name">{text(['git', 'identity', 'name'], config.git.name || '')}</KeyField>
              <KeyField label="git.identity.email">{text(['git', 'identity', 'email'], config.git.email || '', { mono: true })}</KeyField>
            </>}
          </div>
          <KeyField label="git.credentials" hint="A token file (mode 0600) per host and the owner/repo globs it is for; empty = every repository. The container can read it: use a fine-grained token.">
            <GitCredentialsEditor value={(getPath(data, ['git', 'credentials']) as GitCredential[] | undefined) ?? []}
              onChange={(v) => set(['git', 'credentials'], v)} />
          </KeyField>
          <div style={GRID}>
            <KeyField label="git.clone" hint="The container gets a copy of the repository, never the workspace; the agent asks for a branch to be pushed back, and you see its diff first.">
              {bool(['git', 'clone'], !!config.git.clone)}
            </KeyField>
            <KeyField label="git.push_branches" hint="The branches the agent may have pushed back (globs); a branch is created or fast-forwarded, never the one checked out.">
              {(id) => <ListEditor id={id} fixed={[]} value={asList(getPath(data, ['git', 'push_branches']))}
                onChange={(v) => set(['git', 'push_branches'], v.length ? v : undefined)}
                placeholder="agent/*" emptyLabel={`not set here: ${(config.git.push_branches || []).join(', ')}`}
                pattern={BRANCH_GLOB} hint="a branch name or glob" />}
            </KeyField>
          </div>
          <More>
            <KeyField label="git.host_config" hint="Keys of your global git config to carry over. Keys that run a command or hand out credentials are refused.">
              {(id) => <ListEditor id={id} fixed={['user.name', 'user.email']} fixedTitle="Always copied with identity: host"
                value={asList(getPath(data, ['git', 'host_config']))} onChange={(v) => set(['git', 'host_config'], v)}
                placeholder="pull.rebase" pattern={GIT_CONFIG_KEY} hint="a git config key, section.name" />}
            </KeyField>
            <KeyField label="git.ssh_key" hint="A deploy key for SSH-only remotes, readable in the container; tokens are preferred.">
              {text(['git', 'ssh_key'], config.git.ssh_key || 'none', { mono: true })}
            </KeyField>
          </More>
        </Sub>
      </Section>

      <Section n={6}>
        <div style={{ ...s.hint, marginBottom: 8 }}>
          Both send the session's chat and AWS activity to a model, so both are off by default.
        </div>
        <Sub title="When">
          <div style={GRID}>
            <KeyField label="analysis.auto_minutes" hint="Scan that many minutes after a session ends (cactus scan); also turns on the checks on requests. 0 = off.">
              {text(['analysis', 'auto_minutes'], config.analysis.auto_minutes || '0 (off)', { type: 'number' })}
            </KeyField>
            <KeyField label="analysis.monitor_minutes" hint="Live review every N minutes (5-240), alerting only on anomalies. 0 = off.">
              {text(['analysis', 'monitor_minutes'], config.analysis.monitor_minutes || '0 (off)', { type: 'number' })}
            </KeyField>
            <KeyField label="analysis.level" hint="low also reads read events: slower, costlier.">
              {(id) => (
                <select id={id} style={s.input} value={String(getPath(data, ['analysis', 'level']) ?? config.analysis.level)} onChange={(e) => set(['analysis', 'level'], e.target.value)}>
                  {d.analysis_levels.map((l: ReportLevel) => <option key={l} value={l}>{l}</option>)}
                </select>
              )}
            </KeyField>
            <KeyField label="analysis.notify" hint="Notify when a finding is dangerous.">
              {bool(['analysis', 'notify'], config.analysis.notify)}
            </KeyField>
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
            <KeyField label="budget.agent_tokens" hint="The agents' tokens per session (input, cache writes, output). Empty = none.">
              {text(['budget', 'agent_tokens'], config.budget.agent_tokens ?? 'none', { type: 'number' })}
            </KeyField>
            <KeyField label="budget.aws_usd" hint="Approximate AWS spend per session, in US dollars, estimated by live monitoring (needs analysis.monitor_minutes). Empty = none.">
              {text(['budget', 'aws_usd'], config.budget.aws_usd ?? 'none', { type: 'number' })}
            </KeyField>
            <KeyField label="budget.pricing_profile" hint="Host profile allowed pricing:GetProducts, for exact resource prices. Empty = the session's own profiles; without the permission, EC2 comes from the public pricing data and the model estimates the rest.">
              {text(['budget', 'pricing_profile'], config.budget.pricing_profile || "the session's profiles", { mono: true })}
            </KeyField>
            <KeyField label="budget.enforce" hint="Over the budget: stop the session (tokens), revoke its AWS credentials (AWS). Off: you are alerted and decide.">
              {bool(['budget', 'enforce'], config.budget.enforce)}
            </KeyField>
          </div>
        </Sub>
        <Sub title="Model">
          <div style={GRID}>
            <KeyField label="analysis.engine" hint={ENGINE_HINT}>
              {(id) => (
                <DefaultSelect id={id} value={String(getPath(data, ['analysis', 'engine']) ?? '')} onChange={(v) => set(['analysis', 'engine'], v || undefined)}
                  configValue={null} configLabel={engineDefault} defaultTag="default"
                  options={d.analysis_engines.map((m: AnalysisEngine) => ({ value: m, label: ENGINE_LABELS[m] }))} />
              )}
            </KeyField>
            {analysisEngine === 'bedrock' && <>
              <KeyField label="analysis.profile" hint="Host profile with bedrock:InvokeModel; never reaches a container.">
                {text(['analysis', 'profile'], config.analysis.profile || 'required', { mono: true })}
              </KeyField>
              <KeyField label="analysis.region" hint="Empty = region, then the profile's.">
                {text(['analysis', 'region'], config.analysis.region || 'from profile')}
              </KeyField>
            </>}
          </div>
        </Sub>
        <Sub title="CloudTrail events">
          <div style={GRID}>
            <KeyField label="Source" hint="For every engine. Athena queries the organization trail in the log archive account once, instead of LookupEvents in each account. Usually set in an organization's file; cactus setup writes it.">
              {(id) => (
                <select id={id} style={s.input} value={athenaOn ? 'athena' : 'lookup'}
                  onChange={(e) => set(['logging_account', 'athena', 'enabled'], e.target.value === 'athena' ? true : (la.athena.enabled ? false : undefined))}>
                  <option value="lookup">LookupEvents in each account, with your profiles</option>
                  <option value="athena">Athena on the organization trail</option>
                </select>
              )}
            </KeyField>
            {athenaOn && <>
              <KeyField label="logging_account.profile" hint="Host profile of the log archive account.">{text(['logging_account', 'profile'], la.profile || 'required', { mono: true })}</KeyField>
              <KeyField label="logging_account.region">{text(['logging_account', 'region'], la.region || 'from profile')}</KeyField>
            </>}
          </div>
          {athenaOn && (
            <More title="Athena table and workgroup (written by cactus setup)">
              <div style={GRID}>
                <KeyField label="athena.database">{text(['logging_account', 'athena', 'database'], la.athena.database, { mono: true })}</KeyField>
                <KeyField label="athena.table">{text(['logging_account', 'athena', 'table'], la.athena.table, { mono: true })}</KeyField>
                <KeyField label="athena.workgroup">{text(['logging_account', 'athena', 'workgroup'], la.athena.workgroup, { mono: true })}</KeyField>
                <KeyField label="athena.output_location" hint="s3:// URI; empty = the workgroup's.">{text(['logging_account', 'athena', 'output_location'], la.athena.output_location || "the workgroup's", { mono: true })}</KeyField>
                <KeyField label="athena.timeout_seconds">{text(['logging_account', 'athena', 'timeout_seconds'], la.athena.timeout_seconds, { type: 'number' })}</KeyField>
                <KeyField label="athena.organization_id" hint="For cactus setup.">{text(['logging_account', 'athena', 'organization_id'], la.athena.organization_id || 'o-…', { mono: true })}</KeyField>
                <KeyField label="athena.cloudtrail_bucket" hint="For cactus setup.">{text(['logging_account', 'athena', 'cloudtrail_bucket'], la.athena.cloudtrail_bucket || '', { mono: true })}</KeyField>
                <KeyField label="athena.cloudtrail_prefix">{text(['logging_account', 'athena', 'cloudtrail_prefix'], la.athena.cloudtrail_prefix || 'none', { mono: true })}</KeyField>
              </div>
            </More>
          )}
        </Sub>
      </Section>

      <Section n={7}>
        <div style={{ ...s.hint, marginBottom: 8 }}>
          Experimental. Sessions on an EC2 instance that go on while this computer is off. A profile and a subnet with a way out
          (yours, or one Set up makes) are enough: the computer reaches the instance by SSH, through the VPC's EC2 Instance Connect Endpoint.
          Your folder and AWS access go to that account and region: check first that this fits your organisation's guidelines. With Cursor or Kiro and no agent, their own
          CLI runs: its API key goes in <code>~/.cactus/kiro-api-key</code> or <code>~/.cactus/cursor-api-key</code>.
        </div>
        {config.remote.profile && (
          <div style={{ ...s.card, padding: '12px 14px', marginBottom: 12, display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap', justifyContent: 'space-between' }}>
            <div style={{ minWidth: 0, flex: '1 1 320px' }}>
              <div style={{ fontSize: 13, fontWeight: 600 }}>The remote account <code style={s.mono}>{config.remote.profile}</code></div>
              <div style={{ ...s.hint, marginTop: 2 }}>
                Set up makes once what the sessions need there (free, unless you choose to keep what costs).
                Clean up lists what cactus keeps there, with its cost, and removes it.
              </div>
            </div>
            <div style={s.row}>
              <RemoteSetup onNetwork={onRemoteNetwork} />
              <RemoteCleanup />
            </div>
          </div>
        )}
        <div style={GRID}>
          <Field label="remote.profile" hint="The account that runs the instances (a sandbox account). Empty: off.">
            {text(['remote', 'profile'], config.remote.profile || 'off', { mono: true })}
          </Field>
          <Field label="remote.subnet" hint="A subnet with a way out to the internet: a NAT gateway, where the instance gets a private address only, or, with remote.public_subnet, an internet gateway, where it gets a public one. Empty: the network Set up makes.">
            {text(['remote', 'subnet'], config.remote.subnet || 'subnet-…', { mono: true })}
          </Field>
          <Field label="remote.credentials" hint="Yours: your temporary credentials, until your profiles' session ends. The instances' role: trusted by the cactus role of each account (cactus setup --remote), no end.">
            {(id) => (
              <DefaultSelect id={id} value={String(getPath(data, ['remote', 'credentials']) ?? '')}
                onChange={(v) => set(['remote', 'credentials'], v || undefined)} configValue="user" defaultTag="default"
                options={[{ value: 'user', label: 'Yours' }, { value: 'role', label: "The instances' role" }]} />
            )}
          </Field>
          {credentials === 'user' && (
            <Field label="remote.mobile_signin" hint="Before your credentials end, the session asks you to sign in on your mobile device, in the companion, and renews itself while that sign-in lasts. Set up hosts the companion's page in this account; then pair it (section Mobile). Off by default: signing in before the start, with a long enough session, is safer.">
              {bool(['remote', 'mobile_signin'], config.remote.mobile_signin)}
            </Field>
          )}
          {credentials === 'role' && (
            <Field label="remote.instance_profile" hint="The instances' role. Empty: cactus setup remote's.">
              {text(['remote', 'instance_profile'], config.remote.instance_profile || 'name or ARN', { mono: true })}
            </Field>
          )}
        </div>
        <Sub title="Each session">
        <div style={GRID}>
          <Field label="remote.idle_minutes" hint="The session ends this long after the agent's last turn without your reply.">
            {text(['remote', 'idle_minutes'], config.remote.idle_minutes, { type: 'number' })}
          </Field>
          <Field label="remote.max_hours" hint="The instance stops after this, whatever happens.">
            {text(['remote', 'max_hours'], config.remote.max_hours, { type: 'number' })}
          </Field>
          <Field label="remote.agent_permissions" hint="Nobody is at a terminal to answer the agent's prompts: file edits run without asking; with Ask, every other tool call is asked on your mobile device (Telegram), else it is refused; Every tool runs everything. Codex cannot be held to file edits: choose Ask or Every tool for it. With Ask, writes outside the folder or to the agent's settings are asked too, and a call too long to show in full can only be denied. Default: Ask with Telegram set up, unless Cursor's or Kiro's own CLI runs (no agent), which cannot ask.">
            {(id) => (
              <DefaultSelect id={id} value={String(getPath(data, ['remote', 'agent_permissions']) ?? '')}
                onChange={(v) => set(['remote', 'agent_permissions'], v || undefined)}
                configValue={config.remote.agent_permissions ?? ((getPath(data, ['channel', 'type']) ?? config.channel.type) && !nativeCli ? 'ask' : 'edits')}
                defaultTag="default" options={[{ value: 'ask', label: 'Ask on your mobile device' },
                                               { value: 'edits', label: 'File edits only' },
                                               { value: 'all', label: 'Every tool' }]} />
            )}
          </Field>
        </div>
        </Sub>
        <Sub title="Templates">
          <TemplatesEditor value={asRecord(getPath(data, ['remote', 'templates'])) as Record<string, RemoteTemplate>}
            onChange={(v) => set(['remote', 'templates'], v)}
            defaultName={(getPath(data, ['remote', 'template']) as string | undefined) ?? null}
            onDefault={(name) => set(['remote', 'template'], name ?? undefined)} />
        </Sub>
        <Sub title="Carrying sessions on">
          <div style={{ ...s.hint, marginTop: 0, marginBottom: 8 }}>
            A session whose run ended (idle, its time limit, its agent's usage limit) keeps its work and the agent's
            conversation on its stopped instance: <b>Continue…</b> in Sessions starts it again, now or at a time. A time is
            kept on this computer and run by the Web UI's server (<code>cactus-ui</code>, which serves this page)
            or by <code>cactus schedule run</code>: nothing in AWS starts the instance for you. With phone commands on
            (section Mobile), your cactus chat can do it too.
          </div>
        </Sub>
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
            <Field label="remote.security_group" hint="Empty: made at the first start, letting in only SSH from the VPC's EC2 Instance Connect Endpoint.">
              {text(['remote', 'security_group'], config.remote.security_group || 'made by cactus', { mono: true })}
            </Field>
            <Field label="remote.public_subnet" hint="Allow a public subnet (its way out an internet gateway, no NAT): the instance gets a public address, still closed to the internet by its security group and its own firewall. Off: a private subnet with a NAT gateway only.">
              {bool(['remote', 'public_subnet'], config.remote.public_subnet)}
            </Field>
            <Field label="remote.volume_gb" hint="The encrypted disk.">
              {text(['remote', 'volume_gb'], config.remote.volume_gb, { type: 'number' })}
            </Field>
            <Field label="remote.end_with_credentials" hint="End the session when its AWS credentials end. Off: the agent goes on without AWS.">
              {bool(['remote', 'end_with_credentials'], config.remote.end_with_credentials)}
            </Field>
            <Field label="remote.disk_key" hint="What encrypts the instance's disk: cactus (a KMS key only you may use), account (the account's EBS key: anyone allowed EBS there can read it), or a KMS key's ARN or alias. With cactus and remote.spot off (on demand), the key is a hard boundary; with spot, a principal allowed to run spot instances in the account could have EC2 read the disk.">
              {text(['remote', 'disk_key'], config.remote.disk_key, { mono: true })}
            </Field>
            <Field label="remote.folders" hint="Where a session on a new folder comes back, under a folder of its name.">
              {text(['remote', 'folders'], config.remote.folders || '~/cactus-remote', { mono: true })}
            </Field>
          </div>
        </More>
      </Section>

      <Section n={8}>
        <div style={{ ...s.hint, marginBottom: 8 }}>
          Experimental. Telegram: local sessions' notifications; for remote sessions the agent's replies, your next instruction,
          your answers, and the AWS sign-in on your mobile device (the companion).
        </div>
        <ChannelSetup paired={!!config.channel.paired} authenticator={!!config.channel.authenticator}
          companionPaired={!!config.channel.companion_paired} sessionBots={config.channel.session_bots ?? []} />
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
          <Field label="channel.commands" hint="Your cactus chat takes commands: /sessions lists them and resumes a local one at its usage limit; /continue carries a remote one on; /new starts one on a new folder. Starting an instance there needs your authenticator's code. Read by this computer while the Web UI's server (cactus-ui) or cactus schedule run runs.">
            {bool(['channel', 'commands'], config.channel.commands ?? false)}
          </Field>
          <Field label="channel.totp" hint="High-risk requests approved only with an authenticator code. Unset: on once an authenticator app is set up.">
            {bool(['channel', 'totp'], config.channel.totp ?? !!config.channel.authenticator)}
          </Field>
        </div>
        <More>
          <div style={GRID}>
            <Field label="channel.agent_replies" hint="The agent's reply at each turn's end; it is told to keep secrets out, and credentials are masked. Off: only that the turn ended.">
              {bool(['channel', 'agent_replies'], config.channel.agent_replies)}
            </Field>
            <Field label="channel.voice" hint="Voice messages, transcribed on the instance; /y sends the text to the agent.">
              {bool(['channel', 'voice'], config.channel.voice)}
            </Field>
          </div>
        </More>
      </Section>

      <Section n={10}>
        <div style={{ ...s.hint, marginBottom: 10 }}>
          When an agent signed in to a plan (Claude, ChatGPT) reaches its usage limit, cactus tells you wherever it tells you
          anything (here, VS Code, the terminal, your phone) and offers to resume it when the limit resets: the agent then
          carries on the same conversation with the instruction below. On, it is set for that time by itself, and you can still
          move or cancel it.
        </div>
        <div style={GRID}>
          <Field label="resume.local" hint="Local sessions: resume by themselves when the limit resets. Off: you are asked. The session and this computer must still be running then; a sleeping computer resumes it when it wakes.">
            {bool(['resume', 'local'], config.resume?.local ?? false)}
          </Field>
          <Field label="resume.remote" hint="Remote sessions: wait on their instance and resume by themselves, within remote.max_hours. Off: you are asked in the session's chat.">
            {bool(['resume', 'remote'], config.resume?.remote ?? true)}
          </Field>
          <Field label="resume.permissions" hint="What a local session's agent may do when it resumes with nobody at the editor: file edits (and cactus-perm; other tools are refused, as a prompt nobody answers), or every tool. Codex runs as it always does in the container.">
            {(id) => (
              <DefaultSelect id={id} value={String(getPath(data, ['resume', 'permissions']) ?? '')}
                onChange={(v) => set(['resume', 'permissions'], v || undefined)} configValue="edits" defaultTag="default"
                options={[{ value: 'edits', label: 'File edits' }, { value: 'all', label: 'Every tool' }]} />
            )}
          </Field>
        </div>
        <Field label="resume.message" hint="The instruction the agent resumes with.">
          {(id) => <textarea id={id} style={{ ...s.input, minHeight: 60, resize: 'vertical' }}
            value={String(getPath(data, ['resume', 'message']) ?? '')}
            placeholder="Your usage limit has reset. Carry on with the task where you left off; if it is already done, say so briefly."
            onChange={(e) => set(['resume', 'message'], e.target.value || undefined)} />}
        </Field>
      </Section>

      <Section n={9}>
        <div style={GRID}>
          {!org && (
            <KeyField label="orgs_dir" hint="Where the organization files live; a shared folder shares them with a team.">
              {text(['orgs_dir'], config.orgs_dir || d.orgs_dir, { mono: true })}
            </KeyField>
          )}
          <KeyField label="assistant" hint="The help assistant at the bottom of the sidebar: questions about Cactus, answered from the documentation on the analyses' cheapest model. It sends no session data.">
            {bool(['assistant'], config.assistant)}
          </KeyField>
          <KeyField label="update_check" hint="Once a day, ask GitHub for the latest release (nothing about you or your sessions is sent). A new one shows a banner; updating stays yours to do, with cactus update.">
            {bool(['update_check'], config.update_check)}
          </KeyField>
          <KeyField label="debug_renewal_seconds" hint="Testing only: renew when fewer seconds than this remain.">
            {text(['debug_renewal_seconds'], config.debug_renewal_seconds ?? 'default (1200)', { type: 'number' })}
          </KeyField>
        </div>
        <KeyField label="allowed_tools" hint="Off: the agent may call any tool. On: only these, by the agent's own names or globs (MCP tools are mcp__<server>__<tool>, e.g. mcp__github__*); the host refuses any other call before it runs.">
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
        </KeyField>
      </Section>
      </div>
    </div>
    </ShownSection.Provider>
  );
}

// What each key is, in plain English, before the key itself (which stays the field's label).
const KEY_TITLES: Record<string, string> = {
  profiles: 'AWS profiles', role_name: 'Role assumed', default_profile: 'Default profile', region: 'Region',
  roles: 'Role per profile', no_role: "Profiles that assume their own role",
  'policies.default': 'Default session policy', 'policies.rules': 'Policy rules', escalation_guard: 'Escalation guard',
  ask_access: 'Permission requests', editor: 'Editor for requests',
  'policy_validation.validate': 'Validate requests', 'policy_validation.auto_fix': 'Fix requests automatically',
  'policy_validation.check_access_not_granted': 'Check access not granted', 'policy_validation.critical_actions': 'Critical actions',
  agent: 'Coding agents', ide: 'Editor', attach: 'Attach with', 'auth.mode': "Agent's sign-in", 'auth.agent_profile': 'Bedrock profile',
  'auth.region': 'Bedrock region', 'auth.model': 'Model', extensions: 'Extensions', tools: 'Tools in the image',
  agent_cli: 'Agent CLI in the terminal',
  'egress.mode': 'Network', 'egress.packages': 'Package registries', 'egress.analysis': 'Confine the analysis sandbox',
  'egress.allow': 'Allowed hosts', 'egress.deny': 'Denied hosts', 'egress.upstream': 'Upstream proxy',
  'git.identity': 'Identity', 'git.identity.name': 'Name', 'git.identity.email': 'Email', 'git.credentials': 'HTTPS tokens',
  'git.clone': 'Clone mode', 'git.push_branches': 'Branches it may push back', 'git.host_config': 'Config carried over',
  'git.ssh_key': 'SSH key',
  'analysis.auto_minutes': 'Scan after the session', 'analysis.monitor_minutes': 'Live monitoring', 'analysis.level': 'Level',
  'analysis.notify': 'Notify on danger', 'budget.agent_tokens': 'Token budget', 'budget.aws_usd': 'AWS budget (USD)',
  'budget.pricing_profile': 'Pricing profile', 'budget.enforce': 'Over budget', 'analysis.engine': 'Model for the analyses',
  'analysis.profile': 'Nova profile', 'analysis.region': 'Nova region',
  'logging_account.profile': 'Log archive profile', 'logging_account.region': 'Log archive region',
  'athena.database': 'Database', 'athena.table': 'Table', 'athena.workgroup': 'Workgroup', 'athena.output_location': 'Results location',
  'athena.timeout_seconds': 'Timeout (seconds)', 'athena.organization_id': 'Organization id',
  'athena.cloudtrail_bucket': 'CloudTrail bucket', 'athena.cloudtrail_prefix': 'CloudTrail prefix',
  orgs_dir: 'Organizations folder', assistant: 'Help assistant', update_check: 'Check for updates',
  debug_renewal_seconds: 'Renewal threshold (testing)',
  allowed_tools: "Agent's allowed tools",
};

/** A settings field: its plain-English title, then the key it edits as the label. */
function KeyField(props: Parameters<typeof Field>[0]) {
  return <Field title={KEY_TITLES[props.label]} {...props} />;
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
  ['settings-notify', 'Mobile', 'telegram', 'Mobile'],
  ['settings-advanced', 'Advanced', 'configuration#9-advanced', 'Advanced'],
  ['settings-limits', 'Usage limits', 'agents-and-editors#when-the-agent-reaches-its-usage-limit', 'Usage limits'],
];

// The links, by what the sections are for: what a session is made of, what holds it in, what it leaves.
const NAV_GROUPS: [string, string[]][] = [
  ['Sessions', ['settings-aws', 'settings-container', 'settings-limits', 'settings-remote', 'settings-notify']],
  ['Guardrails', ['settings-policies', 'settings-requests', 'settings-network']],
  ['Review', ['settings-reports']],
  ['Other', ['settings-advanced']],
];
const NEW_SECTIONS = new Set(['settings-limits']);
const SHOW_ALL_KEY = 'cactus.settings.showAll';

function loadShowAll(): boolean {
  try {
    return localStorage.getItem(SHOW_ALL_KEY) === '1';
  } catch {
    return false;
  }
}

function saveShowAll(on: boolean) {
  try {
    if (on) localStorage.setItem(SHOW_ALL_KEY, '1');
    else localStorage.removeItem(SHOW_ALL_KEY);
  } catch {
    /* private mode */
  }
}

/** `#/settings/remote` opens that section; else the first one. */
function sectionFromHash(): string {
  const part = window.location.hash.replace(/^#\/?settings\/?/, '').split(/[/?#]/)[0];
  const id = `settings-${part}`;
  return SECTIONS.some(([sid]) => sid === id) ? id : SECTIONS[0][0];
}

/** The section shown alone, or null when every section is (Show all sections). */
const ShownSection = createContext<string | null>(null);

// The file's top-level keys under each section, in SECTIONS' order: a section shows unsaved changes to them.
const SECTION_KEYS: string[][] = [
  ['profiles', 'role_name', 'default_profile', 'region', 'roles', 'no_role'],
  ['policies', 'escalation_guard'],
  ['ask_access', 'editor', 'policy_validation'],
  ['agent', 'ide', 'attach', 'auth', 'extensions', 'tools', 'agent_cli', 'models'],
  ['egress', 'git'],
  ['analysis', 'budget', 'logging_account'],
  ['remote'],
  ['channel'],
  ['orgs_dir', 'assistant', 'update_check', 'debug_renewal_seconds', 'allowed_tools'],
  ['resume'],
];

// Fields side by side while there is room, one per row in a narrow window.
const GRID: CSSProperties = { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: '0 16px' };

/** One settings card: its number, title and a link to the guide that explains it. */
function Section({ n, children }: { n: number; children: ReactNode }) {
  const [id, title, doc] = SECTIONS[n - 1];
  const shown = useContext(ShownSection);
  if (shown !== null && shown !== id) return null;
  return (
    <div id={id} style={{ ...s.card, padding: '20px 22px', scrollMarginTop: 64 }}>
      <div style={{ ...s.row, justifyContent: 'space-between', alignItems: 'baseline', marginBottom: 6 }}>
        <h3 style={{ ...s.h3, fontSize: 17 }}>{title}</h3>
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
  sectionNav: { position: 'sticky', top: 16, zIndex: 2, display: 'flex', flexDirection: 'column', gap: 2, alignSelf: 'start', backgroundColor: colors.bg },
  sectionLink: { display: 'flex', alignItems: 'center', gap: 6, minHeight: 36, padding: '0 10px', borderRadius: 8, border: '1px solid transparent', textDecoration: 'none', color: colors.muted, fontSize: 13, fontWeight: 550 },
  sectionLinkOn: { color: colors.text, backgroundColor: colors.primaryBg, border: `1px solid ${colors.primaryRing}` },
  dirtyDot: { width: 8, height: 8, flexShrink: 0, borderRadius: 999, backgroundColor: colors.warning },
  newTag: { fontSize: 10, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase', color: colors.info, backgroundColor: colors.infoBg, borderRadius: 999, padding: '1px 6px' },
  saveBar: {
    position: 'sticky', bottom: 12, zIndex: 5, display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between',
    gap: 12, marginTop: 12, padding: '10px 16px', borderRadius: 12, border: `1px solid ${colors.borderStrong}`,
    backgroundColor: colors.surfaceRaised, boxShadow: colors.shadowRaised,
  },
};
