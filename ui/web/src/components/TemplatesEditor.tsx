/**
 * remote.templates (Remote › Templates): named ways to start a remote session with no
 * folder of this computer's (src/config.py RemoteTemplate). One card per
 * template, its common fields first (what it is for, its repositories, its
 * task), the rest folded: the image it starts from, the container's extra
 * tools, the instance's size and market, a setup command, instructions for
 * the agent. The config checks every value again when it is saved.
 */

import { useState } from 'react';

import type { RemoteTemplate, RepoSpec } from '../types';
import { Button, Field, colors, s } from '../ui';
import { ListEditor } from './ListEditor';

const NAME = /^[a-z0-9][a-z0-9-]{0,31}$/;
const PACKAGE_NAME = /^[a-z0-9][a-z0-9+.-]{1,63}$/;
const BASES = [
  { value: 'debian-13', label: 'Debian 13 (default)' },
  { value: 'debian-12', label: 'Debian 12' },
];

type Templates = Record<string, RemoteTemplate>;

function repoOf(entry: RepoSpec | string): RepoSpec {
  return typeof entry === 'string' ? { url: entry } : entry;
}

/** A repository as the file writes it: its URL alone when nothing else is set. */
function written(repo: RepoSpec): RepoSpec | string {
  const branch = repo.branch?.trim();
  const path = repo.path?.trim();
  return branch || path ? { url: repo.url.trim(), ...(branch ? { branch } : {}), ...(path ? { path } : {}) } : repo.url.trim();
}

/** A template as the file writes it: empty fields left out. */
function clean(t: RemoteTemplate): RemoteTemplate {
  const out: RemoteTemplate = {};
  for (const [key, value] of Object.entries(t)) {
    if (key === 'name' || value === undefined || value === null || value === '' || (Array.isArray(value) && value.length === 0)) continue;
    (out as Record<string, unknown>)[key] = value;
  }
  return out;
}

export function TemplatesEditor({ value, onChange, defaultName, onDefault }: {
  value: Templates;
  onChange: (next: Templates | undefined) => void;
  defaultName: string | null;
  onDefault: (name: string | null) => void;
}) {
  const [draft, setDraft] = useState('');
  const names = Object.keys(value);
  const add = () => {
    const name = draft.trim();
    if (!NAME.test(name) || name in value) return;
    onChange({ ...value, [name]: {} });
    setDraft('');
  };
  const set = (name: string, next: RemoteTemplate) => onChange({ ...value, [name]: clean(next) });
  const remove = (name: string) => {
    const next = { ...value };
    delete next[name];
    if (defaultName === name) onDefault(null);
    onChange(Object.keys(next).length ? next : undefined);
  };
  return (
    <div>
      {names.length === 0 && (
        <div style={{ ...s.hint, marginBottom: 10 }}>
          None yet. A template names the repositories a session on a new folder starts from (cloned on the instance), its
          image, tools and setup: so a remote session can start from the phone, or here, without a folder of yours.
        </div>
      )}
      {names.map((name) => (
        <TemplateCard key={name} name={name} template={value[name]} isDefault={defaultName === name}
          onChange={(t) => set(name, t)} onRemove={() => remove(name)} onDefault={(on) => onDefault(on ? name : null)} />
      ))}
      <div style={{ ...s.row, marginTop: 8 }}>
        <input aria-label="New template's name" style={{ ...s.input, ...s.mono, maxWidth: 240 }} value={draft} placeholder="api"
          onChange={(e) => setDraft(e.target.value.toLowerCase())} onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add(); } }} />
        <Button small onClick={add} disabled={!NAME.test(draft.trim()) || draft.trim() in value}>Add a template</Button>
        <span style={s.hint}>lowercase letters, digits and -</span>
      </div>
    </div>
  );
}

function TemplateCard({ name, template, isDefault, onChange, onRemove, onDefault }: {
  name: string;
  template: RemoteTemplate;
  isDefault: boolean;
  onChange: (t: RemoteTemplate) => void;
  onRemove: () => void;
  onDefault: (on: boolean) => void;
}) {
  const repos = (template.repos || []).map(repoOf);
  // A new template opens to be filled; one with content starts closed. Set once: the user opens and closes it after.
  const [startOpen] = useState(!repos.length && !template.description);
  const base = template.base || 'debian-13';
  const customBase = !BASES.some((b) => b.value === base);
  const setRepos = (next: RepoSpec[]) => onChange({ ...template, repos: next.map(written) });
  return (
    <details open={startOpen} style={{ border: `1px solid ${colors.border}`, borderRadius: 10, padding: '10px 14px', marginBottom: 10, backgroundColor: colors.bg }}>
      {/* Closed, a template is one line: its name, what it is for, what it clones. */}
      <summary style={{ cursor: 'pointer', display: 'flex', gap: 10, alignItems: 'baseline', flexWrap: 'wrap' }}>
        <code style={{ ...s.mono, fontSize: 14, fontWeight: 700 }}>{name}</code>
        {isDefault && <span style={{ fontSize: 11.5, fontWeight: 650, color: colors.primary }}>default</span>}
        <span style={{ fontSize: 12.5, color: colors.muted, minWidth: 0 }}>
          {[template.description, repos.length ? `${repos.length} ${repos.length === 1 ? 'repository' : 'repositories'}` : 'no repository',
            template.base && template.base !== 'debian-13' ? template.base : ''].filter(Boolean).join(' · ')}
        </span>
      </summary>
      <div style={{ ...s.row, justifyContent: 'space-between', flexWrap: 'wrap', margin: '10px 0 8px' }}>
        <div style={{ ...s.row, gap: 10 }}>
          <label style={{ ...s.checkbox, fontSize: 12.5 }}>
            <input type="checkbox" checked={isDefault} onChange={(e) => onDefault(e.target.checked)} />
            the default (remote.template)
          </label>
        </div>
        <Button small kind="link" onClick={onRemove}>Remove</Button>
      </div>
      <Field label="description" hint="What it is for: shown where it is chosen.">
        {(fid) => <input id={fid} style={s.input} value={template.description || ''} placeholder="The API service, with its tests"
          onChange={(e) => onChange({ ...template, description: e.target.value })} />}
      </Field>
      <Field label="repos" hint="Cloned on the instance into the new folder, by the host's git (its files only: git's data stays out of the agent's reach), with git.credentials' token for the host; https only. Path: its folder in the session's (default its name; . for the folder itself).">
        <div>
          {repos.map((repo, i) => (
            <div key={i} style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 3fr) minmax(0, 1fr) minmax(0, 1fr) auto', gap: 6, marginBottom: 6 }}>
              <input aria-label={`Repository ${i + 1} URL`} style={{ ...s.input, ...s.mono }} value={repo.url} placeholder="https://github.com/acme/api.git"
                onChange={(e) => setRepos(repos.map((r, j) => (j === i ? { ...r, url: e.target.value } : r)))} />
              <input aria-label={`Repository ${i + 1} branch`} style={{ ...s.input, ...s.mono }} value={repo.branch || ''} placeholder="branch"
                onChange={(e) => setRepos(repos.map((r, j) => (j === i ? { ...r, branch: e.target.value } : r)))} />
              <input aria-label={`Repository ${i + 1} path`} style={{ ...s.input, ...s.mono }} value={repo.path || ''} placeholder="path"
                onChange={(e) => setRepos(repos.map((r, j) => (j === i ? { ...r, path: e.target.value } : r)))} />
              <Button small kind="link" aria-label={`Remove repository ${i + 1}`} onClick={() => setRepos(repos.filter((_, j) => j !== i))}>✕</Button>
            </div>
          ))}
          <Button small onClick={() => setRepos([...repos, { url: '' }])}>Add a repository</Button>
        </div>
      </Field>
      <Field label="task" hint="The first instruction when a start gives none (the phone's /new with no task).">
        {(fid) => <textarea id={fid} style={{ ...s.input, minHeight: 56, resize: 'vertical' }} value={template.task || ''}
          placeholder="Run the tests and fix what fails" onChange={(e) => onChange({ ...template, task: e.target.value })} />}
      </Field>
      <details>
        <summary style={{ cursor: 'pointer', fontSize: 13, fontWeight: 600, color: colors.muted, margin: '4px 0 10px' }}>
          Image, tools, instance, setup
        </summary>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '0 14px' }}>
          <Field label="base" hint="The image the instance starts from: Debian, or an image of the instances' account's own (an image shared with it, or public, is refused). Set up can build a cactus image for the template.">
            {(fid) => (
              <div>
                <select id={fid} style={s.input} value={customBase ? 'ami' : base}
                  onChange={(e) => onChange({ ...template, base: e.target.value === 'ami' ? 'ami-' : e.target.value === 'debian-13' ? undefined : e.target.value })}>
                  {BASES.map((b) => <option key={b.value} value={b.value}>{b.label}</option>)}
                  <option value="ami">An image of the account's own…</option>
                </select>
                {customBase && <input aria-label="Image id" style={{ ...s.input, ...s.mono, marginTop: 6 }} value={base} placeholder="ami-0123456789abcdef0"
                  onChange={(e) => onChange({ ...template, base: e.target.value })} />}
              </div>
            )}
          </Field>
          <Field label="instance_type" hint="Empty: remote.instance_type.">
            {(fid) => <input id={fid} style={{ ...s.input, ...s.mono }} value={template.instance_type || ''} placeholder="t3.xlarge"
              onChange={(e) => onChange({ ...template, instance_type: e.target.value })} />}
          </Field>
          <Field label="volume_gb" hint="Empty: remote.volume_gb.">
            {(fid) => <input id={fid} type="number" style={s.input} value={template.volume_gb ?? ''} placeholder="40"
              onChange={(e) => onChange({ ...template, volume_gb: e.target.value === '' ? null : Number(e.target.value) })} />}
          </Field>
          <Field label="spot" hint="Empty: remote.spot.">
            {(fid) => (
              <select id={fid} style={s.input} value={template.spot == null ? '' : String(template.spot)}
                onChange={(e) => onChange({ ...template, spot: e.target.value === '' ? null : e.target.value === 'true' })}>
                <option value="">remote.spot's</option>
                <option value="true">spot</option>
                <option value="false">on demand</option>
              </select>
            )}
          </Field>
        </div>
        <Field label="tools" hint="Debian packages added to the container's tools image, as `tools`.">
          {(fid) => <ListEditor id={fid} fixed={[]} value={template.tools || []} onChange={(v) => onChange({ ...template, tools: v })}
            placeholder="jq, make" pattern={PACKAGE_NAME} hint="a package name" />}
        </Field>
        <Field label="setup" hint="Run in the container, as the agent's user, before the first turn (npm ci, make deps). Its failure is said in the chat; the agent starts all the same.">
          {(fid) => <input id={fid} style={{ ...s.input, ...s.mono }} value={template.setup || ''} placeholder="make deps"
            onChange={(e) => onChange({ ...template, setup: e.target.value })} />}
        </Field>
        <Field label="instructions" hint="Added to the agent's managed instructions (how to run the tests, where things are).">
          {(fid) => <textarea id={fid} style={{ ...s.input, minHeight: 56, resize: 'vertical' }} value={template.instructions || ''}
            placeholder="Run the tests with make test." onChange={(e) => onChange({ ...template, instructions: e.target.value })} />}
        </Field>
      </details>
    </details>
  );
}
