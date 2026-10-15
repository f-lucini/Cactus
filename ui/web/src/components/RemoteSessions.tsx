/**
 * The remote sessions of this computer (src/remote.py): what each one's
 * instance is doing, and bringing its work back. A start, a fetch and a
 * termination take minutes, so each runs on the server as a job, and the list
 * shows what the job said, as `cactus start --remote` or `cactus stop`
 * prints it.
 *
 * Each card offers the one step its state calls for: a session still running
 * is stopped and brought back in one go; one that ended (its instance
 * stopped) is brought back; one brought back is applied, then terminated.
 * Terminating work that was never brought back asks first.
 */

import { useCallback, useEffect, useState } from 'react';

import * as api from '../api';
import { RemoteCleanup } from './RemoteCleanup';
import type { RemoteRow } from '../types';
import { Button, GroupLabel, Modal, baseName, colors, formatDate, s } from '../ui';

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
  // Asked before an action that cannot be undone or stops the agent: the row, and which action.
  const [asking, setAsking] = useState<{ row: RemoteRow; action: 'stop' | 'terminate' } | null>(null);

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
      <div style={{ ...s.row, justifyContent: 'space-between' }}>
        <GroupLabel hint="on an EC2 instance; bring the work back when you are here">Remote</GroupLabel>
        <RemoteCleanup label="Clean up the account…" />
      </div>
      {error && <div style={s.error}>{error}</div>}
      {shown.map((row) => {
        const job = row.job;
        const result = (job && !job.running && job.action === 'fetch' ? job.result : null) as Fetched | null;
        const open = row.status === 'launching' || row.status === 'launched';
        const live = row.instance_state;
        // What the user reads: where the session and its work are now.
        const where = job?.running ? `${job.action === 'start' ? 'starting' : job.action === 'fetch' ? 'bringing back' : 'terminating'}…`
          : row.status === 'launching' ? 'starting'
          : open && live === 'running' ? 'running on its instance'
          : open && (live === 'stopped' || live === 'stopping') ? 'ended: its work waits on the stopped instance'
          : open ? 'on its instance'
          : row.status === 'fetched' ? `brought back${live === 'stopped' ? '; instance stopped, its disk kept until you terminate it' : ''}`
          : row.status;
        return (
          <div key={row.id} style={{ ...s.card, padding: '12px 14px', marginBottom: 8 }}>
            <div style={{ ...s.row, justifyContent: 'space-between', flexWrap: 'wrap' }}>
              <div>
                <strong>{baseName(row.workspace) || row.id}</strong>{' '}
                <span style={{ fontSize: 12, color: colors.muted }}>
                  {where}{row.instance_id ? ` · ${row.instance_id}` : ''}
                  {row.launched_at ? ` · started ${formatDate(row.launched_at)}` : ''}
                </span>
                {row.task && <div style={{ ...s.hint, marginTop: 2 }}>Task: {row.task}</div>}
              </div>
              <div style={s.row}>
                {open && row.instance_id && live === 'running' && (
                  <Button kind="primary" small disabled={job?.running} onClick={() => setAsking({ row, action: 'stop' })}>
                    Stop and bring back
                  </Button>
                )}
                {open && row.instance_id && live !== 'running' && (
                  <Button kind="primary" small disabled={job?.running} onClick={() => act(() => api.fetchRemote(row.id))}>
                    Bring back
                  </Button>
                )}
                {row.status !== 'destroyed' && row.instance_id && (
                  <Button kind="danger" small disabled={job?.running} onClick={() => {
                    if (open) setAsking({ row, action: 'terminate' });
                    else if (window.confirm(`Terminate ${row.instance_id}? Its disk is deleted with it.`)) void act(() => api.destroyRemote(row.id));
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
      {asking?.action === 'stop' && (
        <Modal title="Stop the session and bring its work back?" onClose={() => setAsking(null)} width={520}>
          <p style={{ fontSize: 14, marginBottom: 16 }}>
            The agent stops where it is. Its work and the session's records come back to this computer, then the
            instance stops; your folder is changed only when you choose <b>Apply</b>.
          </p>
          <div style={{ ...s.row, justifyContent: 'flex-end' }}>
            <Button onClick={() => setAsking(null)}>Cancel</Button>
            <Button kind="primary" onClick={() => { const id = asking.row.id; setAsking(null); void act(() => api.fetchRemote(id, true)); }}>
              Stop and bring back
            </Button>
          </div>
        </Modal>
      )}
      {asking?.action === 'terminate' && (
        <Modal title="Its work has not been brought back" onClose={() => setAsking(null)} width={540}>
          <p style={{ fontSize: 14, marginBottom: 16 }}>
            Terminating <code style={s.mono}>{asking.row.instance_id}</code> deletes its disk, and with it what the
            agent did since the start and the session's records. Bring them back first?
          </p>
          <div style={{ ...s.row, justifyContent: 'flex-end', flexWrap: 'wrap' }}>
            <Button onClick={() => setAsking(null)}>Cancel</Button>
            <Button kind="danger" onClick={() => { const id = asking.row.id; setAsking(null); void act(() => api.destroyRemote(id)); }}>
              Terminate without it
            </Button>
            <Button kind="primary" onClick={() => { const id = asking.row.id; setAsking(null); void act(() => api.fetchRemote(id, true)); }}>
              Bring it back first
            </Button>
          </div>
        </Modal>
      )}
    </div>
  );
}
