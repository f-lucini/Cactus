/**
 * git.credentials entries: a host, the file on this machine that holds its
 * token (never the token itself), and the owner/repo globs it is for. Used in
 * Guardrails › Git (the config's tokens) and in the session form (tokens for one
 * session); the backend checks them with the config file's parser.
 */

import { useState, type CSSProperties } from 'react';
import type { GitCredential } from '../types';
import { Button, s } from '../ui';

export function GitCredentialsEditor({ value, onChange }: { value: GitCredential[]; onChange: (v: GitCredential[]) => void }) {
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
      {/* No column headings: each input says what it holds, and for which token. */}
      {value.map((c, i) => (
        <div key={`${c.host}-${i}`} style={{ ...s.row, flexWrap: 'wrap', gap: 6, marginBottom: 6 }}>
          <input style={{ ...s.input, ...s.mono, ...w.host }} value={c.host} readOnly aria-label={`Token ${i + 1}: host`} />
          <input style={{ ...s.input, ...s.mono, ...w.file }} value={c.token_file} readOnly aria-label={`Token ${i + 1}: token file`} />
          <input style={{ ...s.input, ...s.mono, ...w.repos }} value={(c.remotes || ['*']).join(', ')} aria-label={`Token ${i + 1}: repositories`}
            onChange={(e) => onChange(value.map((x, j) => j === i ? { ...x, remotes: remotes(e.target.value) } : x))} />
          <Button small kind="danger" aria-label={`Remove token ${i + 1} (${c.host})`} onClick={() => onChange(value.filter((_, j) => j !== i))}>✕</Button>
        </div>
      ))}
      <div style={{ ...s.row, flexWrap: 'wrap', gap: 6 }}>
        <input style={{ ...s.input, ...s.mono, ...w.host }} value={draft.host} placeholder="github.com" aria-label="New token: host"
          onChange={(e) => setDraft({ ...draft, host: e.target.value })} />
        <input style={{ ...s.input, ...s.mono, ...w.file }} value={draft.token_file} placeholder="~/.cactus/git/github.token" aria-label="New token: token file"
          onChange={(e) => setDraft({ ...draft, token_file: e.target.value })} />
        <input style={{ ...s.input, ...s.mono, ...w.repos }} value={draft.remotes} placeholder="acme/*, acme/tools" aria-label="New token: repositories (owner/repo globs)"
          onChange={(e) => setDraft({ ...draft, remotes: e.target.value })}
          onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); commit(); } }} />
        <Button small onClick={commit} disabled={!draft.host.trim() || !draft.token_file.trim()}>Add</Button>
      </div>
    </div>
  );
}

// Each input as wide as what it holds: a host is short, a file path long.
const w: Record<string, CSSProperties> = {
  host: { flex: '1 1 130px', width: 'auto', minWidth: 0 },
  file: { flex: '3 1 200px', width: 'auto', minWidth: 0 },
  repos: { flex: '2 1 130px', width: 'auto', minWidth: 0 },
};
