/**
 * git.credentials entries: a host, the file on this machine that holds its
 * token (never the token itself) or "from your git" (the credential this
 * machine's git has for the host, asked of its helpers at start), and the
 * owner/repo globs it is for. Used in Guardrails › Git (the config's tokens)
 * and in the session form (tokens for one session); the backend checks them
 * with the config file's parser.
 */

import { useEffect, useRef, useState, type CSSProperties } from 'react';
import type { GitCredential } from '../types';
import { Button, colors, s } from '../ui';

const FROM_HOST = "your git's own credential";

/** The new-token row: typed, not part of the value until Add. */
export interface GitCredentialDraft { host: string; token_file: string; remotes: string; from_host: boolean }
export const EMPTY_GIT_DRAFT: GitCredentialDraft = { host: '', token_file: '', remotes: '', from_host: false };

/**
 * Why a Start or a Save must wait for the new-token row, or null when it is empty: what is typed there is
 * not in the value until Add, and would otherwise be dropped without a word (the session starting without
 * the token the user just chose).
 */
export function gitDraftProblem(draft: GitCredentialDraft): string | null {
  const host = draft.host.trim();
  if (!host && !draft.token_file.trim() && !draft.remotes.trim() && !draft.from_host) return null;
  if (host && (draft.from_host || draft.token_file.trim())) {
    return `Git: the token for ${host} is typed but not added: click Add, or clear it.`;
  }
  const missing = !host ? 'its host' : 'its token file, or From your git';
  return `Git: a new token is partly typed (${missing} missing) and not added: finish it and click Add, or clear it.`;
}

/**
 * `draft`/`onDraft` keep the new-token row in the parent (the session form keeps it across its tabs);
 * without them the editor holds it. `onPending` hears gitDraftProblem whenever it changes, and null once
 * the editor is gone (its own row with it).
 */
export function GitCredentialsEditor({ value, onChange, draft: shownDraft, onDraft, onPending }: {
  value: GitCredential[];
  onChange: (v: GitCredential[]) => void;
  draft?: GitCredentialDraft;
  onDraft?: (d: GitCredentialDraft) => void;
  onPending?: (problem: string | null) => void;
}) {
  const [ownDraft, setOwnDraft] = useState<GitCredentialDraft>(EMPTY_GIT_DRAFT);
  const draft = shownDraft ?? ownDraft;
  const setDraft = onDraft ?? setOwnDraft;
  const remotes = (text: string) => text.split(/[\s,]+/).map((r) => r.trim()).filter(Boolean);
  const ready = draft.host.trim() && (draft.from_host || draft.token_file.trim());
  const problem = gitDraftProblem(draft);
  // Told when the problem changes, not on every render: a parent's inline callback is a new one each time.
  const pending = useRef(onPending);
  useEffect(() => { pending.current = onPending; });
  useEffect(() => { pending.current?.(problem); }, [problem]);
  useEffect(() => () => pending.current?.(null), []);
  const commit = () => {
    if (!ready) return;
    const entry: GitCredential = draft.from_host
      ? { host: draft.host.trim(), from_host: true }
      : { host: draft.host.trim(), token_file: draft.token_file.trim() };
    if (remotes(draft.remotes).length) entry.remotes = remotes(draft.remotes);
    onChange([...value, entry]);
    setDraft(EMPTY_GIT_DRAFT);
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
        {problem && <Button small onClick={() => setDraft(EMPTY_GIT_DRAFT)}>Clear</Button>}
      </div>
      {problem && <div style={{ ...s.hint, color: colors.warning }}>Not added yet: click Add, or Clear.</div>}
    </div>
  );
}

// Each input as wide as what it holds: a host is short, a file path long.
const w: Record<string, CSSProperties> = {
  host: { flex: '1 1 130px', width: 'auto', minWidth: 0 },
  file: { flex: '3 1 200px', width: 'auto', minWidth: 0 },
  repos: { flex: '2 1 130px', width: 'auto', minWidth: 0 },
};
