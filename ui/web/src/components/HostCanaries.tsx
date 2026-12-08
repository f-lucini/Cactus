/**
 * Guardrails › Canaries, the host's part: the token lines written in this
 * computer's files, and those the saved configuration asks for. Nothing goes
 * into a file before the user has read its path and the exact line and
 * confirmed; the server writes only the changes this panel showed.
 */

import { useCallback, useEffect, useState } from 'react';
import { applyHostCanaries, CONFIG_SAVED, getHostCanaries, rotateHostCanaries } from '../api';
import type { HostCanaryChange, HostCanaryStatus } from '../types';
import { Button, colors, s } from '../ui';

export function HostCanaries({ unsaved }: { unsaved: boolean }) {
  const [status, setStatus] = useState<HostCanaryStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    getHostCanaries().then((st) => { setStatus(st); setError(null); setConfirmed(false); })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  }, []);
  useEffect(() => {
    load();
    window.addEventListener(CONFIG_SAVED, load);
    return () => window.removeEventListener(CONFIG_SAVED, load);
  }, [load]);

  const run = async (action: () => Promise<HostCanaryStatus | { problems: string[]; status: HostCanaryStatus }>) => {
    setBusy(true);
    setProblems([]);
    try {
      const result = await action();
      if ('problems' in result) {
        setProblems(result.problems);
        setStatus(result.status);
      } else {
        setStatus(result);
      }
      setError(null);
      setConfirmed(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      load();
    } finally {
      setBusy(false);
    }
  };

  if (error && !status) return <div style={s.error}>{error}</div>;
  if (!status) return <div style={s.hint}>Loading the host lines…</div>;
  const missing = status.pending.filter((c) => c.action === 'add' && !c.exists);
  return (
    <div>
      {status.planted.length > 0 ? (
        <div style={{ marginBottom: 10 }}>
          <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 4 }}>Written</div>
          {status.planted.map((c) => <LineRow key={c.path} change={c} written />)}
        </div>
      ) : <div style={{ ...s.hint, marginTop: 0, marginBottom: 8 }}>No line written on this computer.</div>}
      {unsaved && (
        <div style={{ ...s.hint, color: colors.warning, marginBottom: 8 }}>
          Save the configuration first: the lines below follow the saved file.
        </div>
      )}
      {status.pending.length > 0 && (
        <div role="region" aria-label="Host lines waiting for your confirmation"
          style={{ border: `1px solid ${colors.warning}`, borderRadius: 8, padding: 12, marginBottom: 8 }}>
          <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 6 }}>
            {status.rotating ? 'A new token: these changes replace the old lines' : 'Waiting for your confirmation'}
          </div>
          {status.pending.map((c) => <LineRow key={`${c.action}:${c.path}`} change={c} />)}
          {missing.length > 0 && (
            <div style={{ ...s.hint, color: colors.warning }}>
              {missing.map((c) => c.path).join(', ')} {missing.length > 1 ? 'are' : 'is'} not there: nothing is written into a missing file.
            </div>
          )}
          <label style={{ ...s.checkbox, fontSize: 13, margin: '8px 0' }}>
            <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
            I have read each file and line above: write exactly these changes.
          </label>
          <div style={s.row}>
            <Button kind="primary" disabled={!confirmed || busy || unsaved}
              onClick={() => void run(() => applyHostCanaries(status.pending))}>Write these changes</Button>
            {status.rotating && (
              <Button disabled={busy} onClick={() => void run(() => rotateHostCanaries(true))}>Keep the current token</Button>
            )}
          </div>
        </div>
      )}
      {status.planted.length > 0 && !status.rotating && (
        <Button small disabled={busy || unsaved} onClick={() => void run(() => rotateHostCanaries())}>New token…</Button>
      )}
      {problems.map((p) => <div key={p} style={s.error}>{p}</div>)}
      {error && <div style={s.error}>{error}</div>}
    </div>
  );
}

function LineRow({ change, written }: { change: HostCanaryChange; written?: boolean }) {
  const verb = written ? 'in' : change.action === 'add' ? 'a line at a random place in' : 'line taken out of';
  return (
    <div style={{ fontSize: 13, marginBottom: 6 }}>
      <div>
        {!written && (
          <span aria-hidden style={{ color: change.action === 'add' ? colors.success : colors.danger, fontWeight: 700 }}>
            {change.action === 'add' ? '+ ' : '− '}
          </span>
        )}
        {verb} <code style={s.mono}>{change.path}</code> <span style={{ color: colors.muted }}>({change.label})</span>
      </div>
      <code style={{ ...s.mono, display: 'block', marginLeft: 16, wordBreak: 'break-all' }}>{change.line}</code>
    </div>
  );
}
