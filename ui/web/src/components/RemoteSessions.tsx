/**
 * The remote sessions of this computer (src/remote.py): what each one's
 * instance is doing, and bringing its work back. A start, a fetch and a
 * termination take minutes, so each runs on the server as a job, and the list
 * shows what the job said, as `cactus start --remote` or `cactus remote fetch`
 * prints it.
 */

import { useCallback, useEffect, useState } from 'react';

import * as api from '../api';
import type { RemoteRow } from '../types';
import { Button, GroupLabel, baseName, colors, formatDate, s } from '../ui';

interface Fetched {
  status?: string;
  reason?: string;
  ref?: string | null;
  changes?: [string, string][];
  stat?: string;
  symlinks?: string[];
  left_out?: string[];
  session_id?: string | null;
  log_tail?: string;
  still_running?: boolean;
  message?: string;
}

export function RemoteSessions({ refreshKey }: { refreshKey: number }) {
  const [rows, setRows] = useState<RemoteRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [applied, setApplied] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    try {
      setRows(await api.getRemoteSessions());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to list the remote sessions');
    }
  }, []);

  const busy = rows.some((r) => r.job?.running);
  useEffect(() => { void load(); }, [load, refreshKey]);
  useEffect(() => {
    const timer = window.setInterval(() => { void load(); }, busy ? 3000 : 15000);
    return () => window.clearInterval(timer);
  }, [load, busy]);

  const act = async (what: () => Promise<unknown>) => {
    setError(null);
    try {
      await what();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    void load();
  };

  const shown = rows.filter((r) => r.status !== 'destroyed' || r.job?.running);
  if (shown.length === 0 && !error) return null;

  return (
    <div style={{ marginBottom: 16 }}>
      <GroupLabel hint="on an EC2 instance; bring the work back when you are here">Remote</GroupLabel>
      {error && <div style={s.error}>{error}</div>}
      {shown.map((row) => {
        const job = row.job;
        const result = (job && !job.running && job.action === 'fetch' ? job.result : null) as Fetched | null;
        const open = row.status === 'launching' || row.status === 'launched';
        return (
          <div key={row.id} style={{ ...s.card, padding: '12px 14px', marginBottom: 8 }}>
            <div style={{ ...s.row, justifyContent: 'space-between', flexWrap: 'wrap' }}>
              <div>
                <strong>{baseName(row.workspace) || row.id}</strong>{' '}
                <span style={{ fontSize: 12, color: colors.muted }}>
                  {row.id} · {row.status}{row.instance_id ? ` · ${row.instance_id}` : ''}
                  {row.launched_at ? ` · started ${formatDate(row.launched_at)}` : ''}
                </span>
                {row.task && <div style={{ ...s.hint, marginTop: 2 }}>Task: {row.task}</div>}
              </div>
              <div style={s.row}>
                {open && row.instance_id && (
                  <Button kind="outline" small disabled={job?.running} onClick={() => act(() => api.fetchRemote(row.id))}>
                    Bring back
                  </Button>
                )}
                {row.status !== 'destroyed' && row.instance_id && (
                  <Button kind="danger" small disabled={job?.running} onClick={() => {
                    const unfetched = open ? ' Its work has not been brought back and is lost with it.' : '';
                    if (window.confirm(`Terminate ${row.instance_id}?${unfetched}`)) void act(() => api.destroyRemote(row.id));
                  }}>Terminate</Button>
                )}
              </div>
            </div>
            {job && (job.running || job.error || job.lines.length > 0) && (
              <pre style={{ ...s.pre, maxHeight: 160, overflow: 'auto', marginTop: 8, fontSize: 11.5 }}>
                {job.lines.slice(-12).join('\n')}{job.running ? '\n…' : ''}
              </pre>
            )}
            {job?.error && <div style={{ ...s.hint, color: colors.danger }}>{job.error}</div>}
            {result?.still_running && (
              <div style={{ ...s.row, marginTop: 8 }}>
                <span style={s.hint}>The session is still running on the instance.</span>
                <Button kind="outline" small onClick={() => act(() => api.fetchRemote(row.id, true))}>Stop it and bring it back</Button>
              </div>
            )}
            {result && !result.still_running && (
              <div style={{ marginTop: 8 }}>
                {result.log_tail && <pre style={{ ...s.pre, fontSize: 11.5 }}>{result.log_tail}</pre>}
                {!result.ref && <div style={s.hint}>No result to bring back: the session did not get as far as its end.</div>}
                {result.ref && (result.changes?.length ?? 0) === 0 && <div style={s.hint}>The agent changed no file.</div>}
                {result.ref && (result.changes?.length ?? 0) > 0 && (
                  <>
                    <div style={s.hint}>The agent's changes ({result.changes?.length} files):</div>
                    <pre style={{ ...s.pre, maxHeight: 200, overflow: 'auto', fontSize: 11.5 }}>{result.stat}</pre>
                    {(result.symlinks?.length ?? 0) > 0 && <div style={s.hint}>Symbolic links among them: {result.symlinks?.join(', ')}</div>}
                    {(result.left_out?.length ?? 0) > 0 && <div style={s.hint}>Not brought back (secrets, large files): {result.left_out?.join(', ')}</div>}
                    {applied[row.id] ? (
                      <div style={{ ...s.hint, color: colors.success }}>{applied[row.id]}</div>
                    ) : (
                      <Button kind="primary" small style={{ marginTop: 6 }} onClick={() => act(async () => {
                        const outcome = await api.applyRemote(row.id);
                        setApplied((a) => ({ ...a, [row.id]: outcome.elsewhere
                          ? `You changed some of the same files since the start: the whole result is in ${outcome.elsewhere}, your folder is untouched.`
                          : `Applied: ${outcome.written.length} written, ${outcome.deleted.length} deleted.` }));
                      })}>Apply to {baseName(row.workspace)}</Button>
                    )}
                  </>
                )}
                {result.session_id && <div style={s.hint}>Its records are in Reports (session {result.session_id}).</div>}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
