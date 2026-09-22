/**
 * The settings window's organization switcher.
 *
 * Each organization has its own YAML file under `orgs_dir`, with the same
 * schema as the main config; its top-level keys are laid over the base config,
 * so the settings a team shares stay in one file and each organization's file
 * only says what differs.
 *
 * Selecting one writes ~/.cactus/active-org, the same file `cactus orgs --use`
 * writes, so the UI and the CLI never disagree about which settings apply to a
 * session started without --org.
 */

import { useCallback, useEffect, useState } from 'react';
import * as api from '../api';
import type { OrgList, OrgSummary } from '../types';
import { Button, Field, colors, s } from '../ui';

const NAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

const TEMPLATE = `# Settings for this organization, laid over ~/.cactus/cactus.yaml.
# Only what differs needs to be here.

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
#     database: cactus_cloudtrail_db
#     table: cloudtrail_logs
#     workgroup: cactus-audit
#   bedrock:
#     enabled: false

# analysis:
#   auto: false     # the analysis sends the session's chat and activity to a model
#   notify: true    # ... and tells you only when it finds something dangerous
`;

function describe(org: OrgSummary): string {
  if (!org.valid) return org.error || 'unreadable';
  const parts = [
    org.profiles.length ? org.profiles.join(', ') : 'no profiles',
    org.role_name || '',
    org.analysis_auto ? 'analysis: auto' : 'analysis: manual',
    org.events_backend === 'athena' ? `events: athena (${org.logging_profile})` : 'events: cloudtrail lookup',
  ];
  return parts.filter(Boolean).join(' · ');
}

export function OrgSwitcher() {
  const [list, setList] = useState<OrgList | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [content, setContent] = useState('');
  const [newName, setNewName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setList(await api.getOrgs());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const run = async (what: () => Promise<void>, message?: string) => {
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      await what();
      if (message) setNote(message);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const select = (name: string | null) =>
    run(async () => { setList(await api.selectOrg(name)); },
      name ? `Sessions started without --org now use ${name}.` : 'Back to the base config alone.');

  const open = (name: string) =>
    run(async () => {
      const file = await api.getOrgFile(name);
      setEditing(name);
      setContent(file.exists ? file.content : TEMPLATE);
    });

  const save = () =>
    run(async () => {
      if (!editing) return;
      await api.saveOrgFile(editing, content);
      setList(await api.getOrgs());
      setEditing(null);
    }, 'Saved.');

  const create = () =>
    run(async () => {
      const name = newName.trim();
      if (!NAME_PATTERN.test(name)) {
        throw new Error('The name must be 1-64 characters of letters, digits, ".", "_" or "-".');
      }
      if (list?.orgs.some((o) => o.name === name)) throw new Error(`${name} already exists.`);
      setNewName('');
      setEditing(name);
      setContent(TEMPLATE);
    });

  const remove = (name: string) =>
    run(async () => {
      if (!window.confirm(`Delete the settings file for ${name}? This cannot be undone.`)) return;
      setList(await api.deleteOrg(name));
      if (editing === name) setEditing(null);
    }, 'Deleted.');

  if (!list) {
    return <div style={s.card}>{error ? <div style={s.error}>{error}</div> : 'Loading…'}</div>;
  }

  return (
    <div style={s.card}>
      <h3 style={s.h3}>Organizations</h3>
      <div style={s.hint}>
        One settings file per organization in <span style={s.mono}>{list.orgs_dir}</span>, laid over the main
        config. The selected one applies to sessions started without <span style={s.mono}>--org</span>; the CLI
        reads the same choice.
      </div>

      {error && <div style={s.error}>{error}</div>}
      {note && <div style={s.success}>{note}</div>}

      <div style={{ marginTop: 12 }}>
        {list.orgs.length === 0 && (
          <div style={s.muted}>No organization settings files yet. Create one below.</div>
        )}
        {list.orgs.map((org) => (
          <div
            key={org.name}
            style={{
              ...s.row,
              justifyContent: 'space-between',
              padding: '8px 10px',
              marginBottom: 6,
              borderRadius: 6,
              border: `1px solid ${org.active ? colors.primary : colors.border}`,
            }}
          >
            <div style={{ minWidth: 0 }}>
              <div style={s.row}>
                <strong>{org.name}</strong>
                {org.active && <span style={{ ...s.muted, color: colors.primary }}>· in use</span>}
                {!org.valid && <span style={{ ...s.muted, color: colors.danger }}>· invalid</span>}
              </div>
              <div style={{ ...s.muted, ...s.mono, overflow: 'hidden', textOverflow: 'ellipsis' }}>
                {describe(org)}
              </div>
            </div>
            <div style={s.row}>
              {!org.active && (
                <Button onClick={() => select(org.name)} disabled={busy || !org.valid}>Use</Button>
              )}
              {org.active && <Button onClick={() => select(null)} disabled={busy}>Stop using</Button>}
              <Button onClick={() => open(org.name)} disabled={busy}>Edit</Button>
              <Button kind="danger" onClick={() => remove(org.name)} disabled={busy}>Delete</Button>
            </div>
          </div>
        ))}
      </div>

      <div style={{ ...s.row, marginTop: 12 }}>
        <Field label="New organization" hint="Letters, digits, '.', '_' or '-'. It becomes <name>.yaml in the directory above.">
          <input
            style={{ ...s.input, ...s.mono }}
            value={newName}
            placeholder="acme"
            onChange={(e) => setNewName(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') void create(); }}
          />
        </Field>
        <Button onClick={create} disabled={busy || !newName.trim()}>Create</Button>
      </div>

      {editing && (
        <div style={{ marginTop: 16 }}>
          <div style={{ ...s.row, justifyContent: 'space-between' }}>
            <strong>{editing}.yaml</strong>
            <div style={s.row}>
              <Button onClick={() => setEditing(null)} disabled={busy}>Cancel</Button>
              <Button kind="success" onClick={save} disabled={busy}>Save</Button>
            </div>
          </div>
          <textarea
            style={{ ...s.input, ...s.mono, minHeight: 320, resize: 'vertical', marginTop: 8 }}
            value={content}
            spellCheck={false}
            onChange={(e) => setContent(e.target.value)}
          />
          <div style={s.hint}>Validated exactly like the main config before it is written.</div>
        </div>
      )}
    </div>
  );
}
