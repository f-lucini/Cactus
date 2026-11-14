/**
 * git.credentials entries: a host, the file on this machine that holds its
 * token (never the token itself) or "from your git" (the credential this
 * machine's git has for the host, asked of its helpers at start), and the
 * owner/repo globs it is for. Used in Guardrails › Git (the config's tokens)
 * and in the session form (tokens for one session); the backend checks them
 * with the config file's parser.
 */

import { useState, type CSSProperties } from 'react';
import type { GitCredential } from '../types';
import { Button, s } from '../ui';

const FROM_HOST = "your git's own credential";

export function GitCredentialsEditor({ value, onChange }: { value: GitCredential[]; onChange: (v: GitCredential[]) => void }) {
  const empty = { host: '', token_file: '', remotes: '', from_host: false };
  const [draft, setDraft] = useState<{ host: string; token_file: string; remotes: string; from_host: boolean }>(empty);
  const remotes = (text: string) => text.split(/[\s,]+/).map((r) => r.trim()).filter(Boolean);
  const ready = draft.host.trim() && (draft.from_host || draft.token_file.trim());
  const commit = () => {
    if (!ready) return;
    const entry: GitCredential = draft.from_host
      ? { host: draft.host.trim(), from_host: true }
      : { host: draft.host.trim(), token_file: draft.token_file.trim() };
    if (remotes(draft.remotes).length) entry.remotes = remotes(draft.remotes);
    onChange([...value, entry]);
    setDraft(empty);
  };
  return (
    <div>
      {/* No column headings: each input says what it holds, and for which token. */}
      {value.map((c, i) => (
        <div key={`${c.host}-${i}`} style={{ ...s.row, flexWrap: 'wrap', gap: 6, marginBottom: 6 }}>
          <input style={{ ...s.input, ...s.mono, ...w.host }} value={c.host} readOnly aria-label={`Token ${i + 1}: host`} />
          <input style={{ ...s.input, ...s.mono, ...w.file }} value={c.from_host ? FROM_HOST : c.token_file ?? ''} readOnly
            aria-label={`Token ${i + 1}: ${c.from_host ? 'from your git' : 'token file'}`} />
          <input style={{ ...s.input, ...s.mono, ...w.repos }} value={(c.remotes || ['*']).join(', ')} aria-label={`Token ${i + 1}: repositories`}
            onChange={(e) => onChange(value.map((x, j) => j === i ? { ...x, remotes: remotes(e.target.value) } : x))} />
          <Button small kind="danger" aria-label={`Remove token ${i + 1} (${c.host})`} onClick={() => onChange(value.filter((_, j) => j !== i))}>✕</Button>
        </div>
      ))}
      <div style={{ ...s.row, flexWrap: 'wrap', gap: 6 }}>
        <input style={{ ...s.input, ...s.mono, ...w.host }} value={draft.host} placeholder="github.com" aria-label="New token: host"
          onChange={(e) => setDraft({ ...draft, host: e.target.value })} />
        <input style={{ ...s.input, ...s.mono, ...w.file }} value={draft.from_host ? FROM_HOST : draft.token_file} disabled={draft.from_host}
          placeholder="~/.cactus/git/github.token" aria-label="New token: token file"
          onChange={(e) => setDraft({ ...draft, token_file: e.target.value })} />
        <input style={{ ...s.input, ...s.mono, ...w.repos }} value={draft.remotes} placeholder="acme/*, acme/tools" aria-label="New token: repositories (owner/repo globs)"
          onChange={(e) => setDraft({ ...draft, remotes: e.target.value })}
          onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); commit(); } }} />
        <label style={{ ...s.row, gap: 4, fontSize: 12 }}
          title="The credential this computer's git has for the host (keychain, Git Credential Manager, gh): usually your personal one, with all your access.">
          <input type="checkbox" checked={draft.from_host} onChange={(e) => setDraft({ ...draft, from_host: e.target.checked })} />
          From your git
        </label>
        <Button small onClick={commit} disabled={!ready}>Add</Button>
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
