/**
 * Settings: what is not any one page's. The configuration files (the main
 * one, ~/.cactus/cactus.yaml, and the organizations' laid over it: which one
 * every page edits, which one new sessions use, a new one, deleting one), AWS
 * access, the advanced keys, and the file as raw YAML. A search finds any
 * setting, and the index says which page holds each area.
 */

import { useCallback, useEffect, useRef, useState, type CSSProperties } from 'react';
import * as api from '../api';
import { Button, Field, PageHeader, colors, s, useHashTab } from '../ui';
import { ConfigureTab, KEY_TITLES, SECTIONS, type SectionId } from '../components/ConfigSections';
import { useConfig } from '../configStore';

const ORG_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

const MAIN_TEMPLATE = `# Cactus configuration. Every key is optional; see the documentation.
# profiles: [default]
# policies:
#   default:
#     managed: [readonly]
`;

const ORG_TEMPLATE = `# Settings for this organization, laid over ~/.cactus/cactus.yaml:
# only what differs needs to be here (sections are merged key by key).

# profiles: ["acme-*"]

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

const TABS = [
  { id: 'files', label: 'Configuration files' },
  { id: 'aws', label: 'AWS access' },
  { id: 'advanced', label: 'Advanced' },
  { id: 'yaml', label: 'Raw YAML' },
] as const;

/** Where the other areas are set: the page that holds each. */
const ELSEWHERE: { title: string; href: string; where: string }[] = [
  { title: 'Agent, editor, container', href: '#/sessions/configure', where: 'Local › Configure' },
  { title: 'Remote sessions', href: '#/remote/configure', where: 'Remote › Configure' },
  { title: 'Usage limits', href: '#/sessions/configure', where: 'Local › Configure' },
  { title: 'Policies, requests', href: '#/permissions/configure', where: 'Permissions › Configure' },
  { title: 'Network, git, tools', href: '#/guardrails', where: 'Guardrails' },
  { title: 'Reports, live monitoring, budget', href: '#/reports/configure', where: 'Analysis › Configure' },
  { title: 'Mobile', href: '#/mobile/configure', where: 'Mobile › Configure' },
];

/** The section that holds a key, by the longest of its paths the key starts with. */
function sectionOf(key: string): SectionId | null {
  const parts = key.startsWith('athena.') ? ['logging_account', ...key.split('.')] : key.split('.');
  let best: [SectionId, number] | null = null;
  for (const [id, section] of Object.entries(SECTIONS) as [SectionId, typeof SECTIONS[SectionId]][]) {
    for (const p of section.paths) {
      if (p.every((seg, i) => parts[i] === seg) && (!best || p.length > best[1])) best = [id, p.length];
    }
  }
  return best?.[0] ?? null;
}

export function SettingsPage() {
  const tab = useHashTab(TABS.map((t) => t.id));
  const [query, setQuery] = useState('');
  const q = query.trim().toLowerCase();
  const hits = q ? Object.entries(KEY_TITLES)
    .filter(([key, title]) => key.toLowerCase().includes(q) || title.toLowerCase().includes(q))
    .map(([key, title]) => ({ key, title, section: sectionOf(key) }))
    .filter((h): h is { key: string; title: string; section: SectionId } => h.section !== null)
    .slice(0, 12) : [];

  return (
    <div>
      <PageHeader title="Settings">
        <label htmlFor="find-setting" className="sr-only">Find a setting</label>
        <input id="find-setting" type="search" style={{ ...s.input, width: 300 }} value={query}
          placeholder="Find a setting: idle, allowlist, budget…" onChange={(e) => setQuery(e.target.value)} />
      </PageHeader>

      {q ? (
        <div style={s.card}>
          {hits.length === 0 ? <div style={s.muted}>No setting matches.</div> : (
            <ul style={{ listStyle: 'none', padding: 0, margin: 0 }}>
              {hits.map((h) => (
                <li key={h.key} style={{ borderTop: `1px solid ${colors.border}` }}>
                  <a href={SECTIONS[h.section].page} onClick={() => setQuery('')} style={styles.hit}>
                    <span style={{ flex: 1 }}>{h.title} <span style={{ ...s.mono, color: colors.faint }}>{h.key}</span></span>
                    <span style={{ fontSize: 12.5, color: colors.muted }}>{SECTIONS[h.section].title}</span>
                  </a>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : (
        <div className="settings-layout">
          <nav aria-label="Sections" className="settings-nav" style={styles.nav}>
            {TABS.map((t, i) => (
              <a key={t.id} href={i === 0 ? '#/settings' : `#/settings/${t.id}`} className="section-link"
                aria-current={tab === t.id ? 'page' : undefined} style={{ ...styles.link, ...(tab === t.id ? styles.linkOn : {}) }}>
                {t.label}
              </a>
            ))}
          </nav>
          <div style={{ minWidth: 0 }}>
            {tab === 'files' && <Files />}
            {tab === 'aws' && <ConfigureTab sections={['aws']} />}
            {tab === 'advanced' && <ConfigureTab sections={['advanced']} />}
            {tab === 'yaml' && <RawYaml />}
          </div>
        </div>
      )}
    </div>
  );
}

/** The files: which one the pages edit, which one new sessions use, a new one. */
function Files() {
  const store = useConfig();
  const { orgs, target } = store;
  const [newName, setNewName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const run = async (what: () => Promise<void>) => {
    setError(null);
    setNote(null);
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
    await store.reloadOrgs();
    setNewName('');
    store.setTarget(name);
    setNote(`Created ${name}: the pages now edit it.`);
  });

  const use = (name: string | null) => run(async () => {
    await store.chooseInUse(name);
    setNote(name ? `New sessions now use ${name} (laid over the main config).` : 'New sessions now use the main config alone.');
  });

  const remove = (name: string) => run(async () => {
    if (!window.confirm(`Delete the settings file of ${name}? This cannot be undone.`)) return;
    if (target === name) store.setTarget(null);
    await api.deleteOrg(name);
    await store.reloadOrgs();
  });

  const main = target === null ? store.config : null;
  const rows: { name: string | null; label: string; path: string; valid: boolean }[] = [
    { name: null, label: 'Main config', path: main?.config_path ?? '~/.cactus/cactus.yaml', valid: true },
    ...(orgs?.orgs ?? []).map((o) => ({ name: o.name, label: o.name, path: o.path, valid: o.valid })),
  ];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {error && <div style={s.error}>{error}</div>}
      {note && <div style={s.success}>{note}</div>}
      <section aria-label="Configuration files" style={{ ...s.card, padding: '18px 20px' }}>
        <h3 style={s.h3}>Configuration files</h3>
        <ul style={{ listStyle: 'none', padding: 0, margin: 0, display: 'flex', flexDirection: 'column', gap: 8 }}>
          {rows.map((r) => {
            const inUse = r.name === (orgs?.active ?? null);
            const editing = r.name === target;
            return (
              <li key={r.name ?? '(main)'} data-testid="config-file" style={{ ...styles.file, ...(editing ? styles.fileOn : {}) }}>
                <div style={{ flex: '1 1 240px', minWidth: 0 }}>
                  <div style={{ fontWeight: 600, fontSize: 14 }}>
                    {r.label}{r.name && <span style={{ fontWeight: 500, color: colors.muted }}> organization</span>}
                    {!r.valid && <span style={{ color: colors.danger }}> · invalid</span>}
                  </div>
                  <div style={{ ...s.mono, color: colors.muted, overflowWrap: 'anywhere' }}>{r.path}</div>
                  {r.name === null && main && !main.config_exists && <div style={s.hint}>Not created yet: the defaults apply.</div>}
                </div>
                {editing && <span style={styles.tag}>Editing</span>}
                {inUse ? <span style={{ ...styles.tag, color: colors.primary, backgroundColor: colors.primaryBg }}>✓ used by new sessions</span>
                  : <Button small onClick={() => void use(r.name)}>Use for new sessions</Button>}
                {!editing && <Button small kind="link" onClick={() => store.setTarget(r.name)}>Edit</Button>}
                {r.name && <Button small kind="danger" onClick={() => void remove(r.name!)}>Delete</Button>}
              </li>
            );
          })}
        </ul>
        <div style={{ ...s.row, marginTop: 14, alignItems: 'flex-end' }}>
          <div style={{ flex: 1 }}>
            <Field label="Name of the organization" hint={`It becomes <name>.yaml in ${orgs?.orgs_dir ?? '~/.cactus/orgs'}.`}>
              {(id) => <input id={id} style={{ ...s.input, ...s.mono }} value={newName} placeholder="acme"
                onChange={(e) => setNewName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') void create(); }} />}
            </Field>
          </div>
          <div style={{ marginBottom: 14 }}><Button onClick={create} disabled={!newName.trim()}>Create</Button></div>
        </div>
      </section>

      <section aria-label="Other settings">
        <h3 style={{ ...s.h3, fontSize: 15 }}>Other settings</h3>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 8 }}>
          {ELSEWHERE.map((e) => (
            <a key={e.href} href={e.href} className="lift" style={styles.where}>
              <span>{e.title}</span>
              <span style={{ fontSize: 12.5, color: colors.muted }}>{e.where}</span>
            </a>
          ))}
        </div>
      </section>
    </div>
  );
}

/** The file being edited as text, comments included, checked by the server before it is written. */
function RawYaml() {
  const store = useConfig();
  const [raw, setRaw] = useState('');
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const target = store.target;
  // Only the last load counts, and never over what was typed since it started: the page's own load and
  // a Reload can both be on their way, and a late answer would otherwise wipe an edit (and disable Save).
  const loads = useRef(0);
  const edits = useRef(0);
  const load = useCallback(async () => {
    const mine = ++loads.current;
    const editsBefore = edits.current;
    try {
      const file = await api.getConfigFile(target);
      if (mine !== loads.current || edits.current !== editsBefore) return;
      setRaw(file.exists ? file.content : target ? ORG_TEMPLATE : MAIN_TEMPLATE);
      setDirty(false);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [target]);
  useEffect(() => { void load(); }, [load]);

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const file = await api.saveConfigFile(raw, store.target);
      setRaw(file.content);
      setDirty(false);
      setSaved(`Saved to ${file.path}`);
      await store.reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div style={s.card}>
      <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 10 }}>
        <span style={{ ...s.mono, color: colors.muted }}>{store.config?.config_path}</span>
        <div style={s.row}>
          <Button onClick={() => void load()} disabled={saving}>Reload</Button>
          <Button kind="primary" onClick={() => void save()} disabled={saving || !dirty}>{saving ? 'Saving…' : 'Save'}</Button>
        </div>
      </div>
      {error && <div style={s.error}>{error}</div>}
      {saved && !dirty && <div style={s.success}>{saved}</div>}
      <textarea aria-label="Raw YAML" style={{ ...s.input, ...s.mono, minHeight: 480, resize: 'vertical' }} value={raw} spellCheck={false}
        onChange={(e) => { edits.current += 1; setRaw(e.target.value); setDirty(true); setSaved(null); }} />
    </div>
  );
}

const styles: Record<string, CSSProperties> = {
  nav: { position: 'sticky', top: 16, display: 'flex', flexDirection: 'column', gap: 2, alignSelf: 'start' },
  link: { display: 'flex', alignItems: 'center', minHeight: 36, padding: '0 10px', borderRadius: 8, border: '1px solid transparent', textDecoration: 'none', color: colors.muted, fontSize: 13.5, fontWeight: 550 },
  linkOn: { color: colors.text, backgroundColor: colors.primaryBg, border: `1px solid ${colors.primaryRing}` },
  file: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 10, padding: '10px 12px', border: `1px solid ${colors.border}`, borderRadius: 8 },
  fileOn: { border: `1px solid ${colors.primary}` },
  tag: { fontSize: 11.5, fontWeight: 650, padding: '2px 9px', borderRadius: 999, color: colors.muted, backgroundColor: colors.surfaceRaised },
  hit: { display: 'flex', alignItems: 'baseline', gap: 10, padding: '10px 4px', textDecoration: 'none', color: colors.text, fontSize: 14 },
  where: {
    display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, padding: '10px 12px', textDecoration: 'none',
    color: colors.text, fontSize: 13.5, backgroundColor: colors.surface, border: `1px solid ${colors.border}`, borderRadius: 10,
  },
};
