/**
 * The remote sessions of this computer (src/remote.py): what each one's
 * instance is doing, carrying it on, and bringing its work back. A start, a
 * continuation, a fetch and a termination take minutes, so each runs on the
 * server as a job, and the card shows what the job said, as `cactus start
 * --remote`, `cactus start --continue` or `cactus stop` prints it.
 *
 * Each card says its state first (a pill and the colour of its edge), then
 * offers the steps that state allows: a session still running is stopped and
 * brought back in one go; one whose run ended (its instance stopped, its work
 * and the agent's conversation on it) is continued there, now or at a time
 * (src/schedule.py runs it on this computer), or brought back; one brought
 * back is applied, then terminated. Terminating work that was never brought
 * back asks first. A terminated one keeps its card, as a finished local
 * session does: its Timeline and Analysis (when its records came back) and
 * Edit and start again stay a click away.
 */

import { Fragment, useCallback, useEffect, useState, type ReactNode } from 'react';

import * as api from '../api';
import { agentList, agentsAndEditor } from '../cli';
import { RemoteLivePanel } from './RemoteLivePanel';
import { SessionTimeline } from './SessionTimeline';
import { RemoveDialog } from './RemoveDialog';
import { WhenPicker } from './WhenPicker';
import type { RemoteRow, ScheduleJob, StartSessionOptions } from '../types';
import { Button, Modal, Pill, baseName, colors, formatDate, s, shortTime, toneColor, type Tone } from '../ui';

// Terminated sessions listed (the newest): their records stay in Analysis whatever this shows.
const MAX_ENDED = 10;

interface Fetched {
  status?: string;
  reason?: string;
  ref?: string | null;
  changes?: [string, string][];
  stat?: string;
  symlinks?: string[];
  left_out?: string[];
  commits?: Record<string, string>;
  session_id?: string | null;
  log_tail?: string;
  still_running?: boolean;
  message?: string;
}

/** Where a session and its work are now, as a pill, its tone and a line. */
function stateOf(row: RemoteRow): { label: string; tone: Tone; live?: boolean; line: string } {
  const job = row.job;
  const open = row.status === 'launching' || row.status === 'launched';
  const live = row.instance_state;
  if (job?.running) {
    const doing = { start: 'starting', fetch: 'bringing back', destroy: 'terminating', continue: 'continuing' }[job.action] ?? job.action;
    return { label: doing, tone: 'info', live: true, line: `${doing[0].toUpperCase()}${doing.slice(1)}: some minutes.` };
  }
  if (row.status === 'launching') return { label: 'starting', tone: 'info', live: true, line: 'The instance is starting.' };
  if (row.status === 'failed') return { label: 'failed', tone: 'danger', line: row.error || 'The start failed.' };
  if (open && live === 'running') return { label: 'running', tone: 'success', live: true, line: 'The agent works on its instance; answer it in its chat, or here with Manage.' };
  if (open && live === 'pending') return { label: 'starting', tone: 'info', live: true, line: 'Its instance is starting.' };
  if (open && row.scheduled) return { label: `continues ${shortTime(row.scheduled.at)}`, tone: 'info', line: 'Its run ended; it is scheduled to carry on.' };
  if (open && live === 'stopping') return { label: 'stopping', tone: 'info', live: true, line: 'Its run has just ended and its instance is stopping: Continue and Bring back wait for the stop, then start it again.' };
  if (open && live === 'stopped') return { label: 'stopped', tone: 'warning', line: 'Its run ended: its work and the conversation wait on the stopped instance (only its disk is billed).' };
  if (open) return { label: 'on its instance', tone: 'warning', line: 'Its work is on its instance, but its state cannot be read now (sign in to AWS with its profile): Bring back says whether it is still running, and offers to stop it.' };
  if (row.status === 'destroyed') {
    return { label: 'terminated', tone: 'neutral', line: row.session_id
      ? 'Its instance is gone; its records came back first: analyse them in Analysis.'
      : 'Its instance is gone, and the records on it (it was not brought back first): Analysis has nothing of it.' };
  }
  if (row.status === 'fetched') return { label: 'brought back', tone: 'neutral', line: live === 'stopped' ? 'Its instance is stopped; its disk is kept until you terminate it.' : 'Its work is on this computer.' };
  return { label: row.status, tone: 'neutral', line: '' };
}

/**
 * What a session's "Edit and start again" opens the start panel with: the options it started with, or, for one
 * started before they were kept, what its card knows (its folder, task and template).
 */
function restartOptions(row: RemoteRow): Partial<StartSessionOptions> {
  const recorded = row.start_options ?? row.job?.options;
  if (recorded) return recorded;
  return { workspace: row.workspace, task: row.task || null, template: row.template ?? null, remote: true };
}

export function RemoteSessions({ refreshKey, empty = null, onEdit }: {
  refreshKey: number;
  empty?: ReactNode;
  /** Opens the start panel with a session's options, to change them and start a new one. */
  onEdit?: (initial: Partial<StartSessionOptions>) => void;
}) {
  const [rows, setRows] = useState<RemoteRow[]>([]);
  const [jobs, setJobs] = useState<ScheduleJob[]>([]);
  const [runner, setRunner] = useState<{ running: boolean; here: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [applied, setApplied] = useState<Record<string, string>>({});
  // Asked before an action that cannot be undone or stops the agent: the row, and which action.
  const [asking, setAsking] = useState<{ row: RemoteRow; action: 'stop' | 'terminate' } | null>(null);
  const [continuing, setContinuing] = useState<RemoteRow | null>(null);
  // The card whose timeline is open: its records came back to this computer, so the host reads them as a local session's.
  const [timeline, setTimeline] = useState<RemoteRow | null>(null);
  const [busy, setBusy] = useState(false);
  // A terminated (or failed) session being taken off the list: the dialog asks what goes with it.
  const [removing, setRemoving] = useState<RemoteRow | null>(null);
  // A running session open in its panel: seen and changed from here (RemoteLivePanel).
  const [managing, setManaging] = useState<RemoteRow | null>(null);

  const load = useCallback(async () => {
    try {
      const [list, schedule] = await Promise.all([api.getRemoteSessions(), api.getSchedule().catch(() => null)]);
      setRows(list);
      if (schedule) {
        setJobs(schedule.jobs);
        setRunner(schedule.runner);
      }
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to list the remote sessions');
    }
  }, []);

  const working = rows.some((r) => r.job?.running);
  useEffect(() => { void load(); }, [load, refreshKey]);
  useEffect(() => {
    const timer = window.setInterval(() => { void load(); }, working ? 3000 : 15000);
    return () => window.clearInterval(timer);
  }, [load, working]);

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
  // Terminated ones stay, as finished local sessions do, so that they can still be analysed or started again:
  // the latest ones, newest first, after the others.
  const ended = rows.filter((r) => r.status === 'destroyed' && !r.job?.running).slice(0, MAX_ENDED);
  if (shown.length === 0 && ended.length === 0 && !error) return <>{empty}</>;
  const counts = {
    running: shown.filter((r) => stateOf(r).label === 'running').length,
    waiting: shown.filter((r) => ['stopped', 'stopping', 'on its instance'].includes(stateOf(r).label) || r.scheduled).length,
  };
  const scheduled = jobs.filter((j) => j.status === 'scheduled');
  // The last outcome of a session's scheduled continuation, when it did not run: worth a line on its card.
  const lastMiss = (id: string) => jobs.filter((j) => j.target === id && (j.status === 'failed' || j.status === 'missed'))
    .sort((a, b) => (a.finished < b.finished ? 1 : -1))[0];

  return (
    <section aria-labelledby="remote-title" style={{ marginBottom: 20 }}>
      <div style={{ ...s.row, justifyContent: 'space-between', flexWrap: 'wrap', marginBottom: 10 }}>
        <div style={{ ...s.row, gap: 10, flexWrap: 'wrap' }}>
          <h3 id="remote-title" style={{ ...s.h3, margin: 0 }}>Instances</h3>
          {counts.running > 0 && <Pill tone="success" live>{counts.running} running</Pill>}
          {counts.waiting > 0 && <Pill tone="warning">{counts.waiting} with work on their instance</Pill>}
          {scheduled.length > 0 && <Pill tone="info">{scheduled.length} scheduled</Pill>}
        </div>
        <div style={{ ...s.row, gap: 8 }}>
          {scheduled.length > 0 && runner && !runner.running && (
            <span style={{ fontSize: 12.5, color: colors.warning }} title="The Web UI's server (cactus-ui), or cactus schedule run, runs the schedule">
              No cactus process runs the schedule now
            </span>
          )}
        </div>
      </div>
      {error && <div style={s.error}>{error}</div>}
      <div className="remote-grid">
        {[...shown, ...ended].map((row) => {
          const job = row.job;
          const result = (job && !job.running && job.action === 'fetch' ? job.result : null) as Fetched | null;
          const open = row.status === 'launching' || row.status === 'launched';
          const live = row.instance_state;
          const state = stateOf(row);
          const miss = open ? lastMiss(row.id) : undefined;
          // The agents it started with, as a local session's card names them (none recorded: the config's).
          const agents = agentsAndEditor(agentList(row.start_options?.agent));
          return (
            <Fragment key={row.id}>
            {row === ended[0] && (
              <h4 style={{ ...s.h4, gridColumn: '1 / -1', margin: '6px 0 0', color: colors.muted }}>Terminated</h4>
            )}
            <article data-testid="remote-card" aria-label={`Remote session ${baseName(row.workspace) || row.id}`}
              style={{ ...s.card, margin: 0, padding: '12px 14px', borderLeft: `3px solid ${toneColor(state.tone)}`, minWidth: 0 }}>
              <div style={{ ...s.row, flexWrap: 'wrap', gap: 6 }}>
                <strong style={{ fontSize: 15 }}>{baseName(row.workspace) || row.id}</strong>
                <Pill tone={state.tone} live={state.live}>{state.label}</Pill>
                {row.template && <Pill tone="neutral" title="remote.templates">{row.template}</Pill>}
                {row.new_folder && <Pill tone="neutral" title="Its folder is made on this computer when the work comes back">new folder</Pill>}
                {(row.runs ?? 1) > 1 && <Pill tone="neutral">run {row.runs}</Pill>}
              </div>
              <div style={{ ...s.hint, marginTop: 4 }}>{state.line}</div>
              {row.task && <div style={{ fontSize: 12.5, marginTop: 6, color: colors.text, overflowWrap: 'anywhere' }}>{row.task}</div>}
              <div style={{ fontSize: 12, color: colors.faint, marginTop: 6 }}>
                {agents && `${agents} · `}{row.instance_id ?? row.id}{row.launched_at ? ` · started ${formatDate(row.launched_at)}` : ''}
                {open && row.ends_by && live === 'running' ? ` · ends by ${shortTime(row.ends_by)}` : ''}
              </div>
              {miss && !row.scheduled && (
                <div style={{ fontSize: 12.5, marginTop: 6, color: colors.warning }}>
                  Its scheduled continuation {miss.status === 'missed' ? 'was missed' : 'failed'}: {miss.detail}
                </div>
              )}
              <div style={{ ...s.row, flexWrap: 'wrap', justifyContent: 'space-between', gap: 8, marginTop: 10, paddingTop: 10,
                borderTop: `1px solid ${colors.border}` }}>
                <div style={{ ...s.row, gap: 4, fontSize: 12.5, minWidth: 0 }}>
                  {!job?.running && (row.status === 'destroyed' || (row.status === 'failed' && !row.instance_id)) && (
                    <Button kind="link" small onClick={() => setRemoving(row)}
                      title="Takes it off this list; asks whether Analysis and its records on disk go too">Remove</Button>
                  )}
                  {row.scheduled && (
                    <>
                      <span style={{ color: colors.info }}>Continues at {shortTime(row.scheduled.at)} (set from {row.scheduled.by})</span>
                      <Button kind="link" small onClick={() => act(() => api.cancelScheduled(row.scheduled!.id))}>Cancel</Button>
                    </>
                  )}
                </div>
                <div style={{ ...s.row, flexWrap: 'wrap', justifyContent: 'flex-end', marginLeft: 'auto' }}>
                  {row.session_id && !open && (
                    <>
                      <Button kind="outline" small onClick={() => setTimeline(row)}
                        title="The chat, the AWS calls, the requests and the refusals on one time axis">Timeline</Button>
                      <Button kind={row.status === 'destroyed' ? 'primary' : 'outline'} small
                        title="Its report, its timeline, a scan of its CloudTrail events"
                        onClick={() => { window.location.hash = `#/reports/${row.session_id}`; }}>Analysis</Button>
                    </>
                  )}
                  {onEdit && (row.workspace || row.job?.options) && !job?.running && (
                    <Button kind={row.status === 'failed' || job?.error ? 'primary' : 'link'} small
                      title="A new remote session with this one's options, changed as you like first"
                      onClick={() => onEdit(restartOptions(row))}>Edit and start again…</Button>
                  )}
                  {open && row.instance_id && live === 'running' && (
                    <>
                      <Button kind="outline" small disabled={job?.running} onClick={() => setManaging(row)}
                        title="Its requests, tool calls and grants; revoke or change its AWS access, as for a local session">
                        Manage…
                      </Button>
                      <Button kind="primary" small disabled={job?.running} onClick={() => setAsking({ row, action: 'stop' })}>
                        Stop and bring back
                      </Button>
                    </>
                  )}
                  {open && row.instance_id && !live && (
                    <Button kind="outline" small disabled={job?.running} onClick={() => setManaging(row)}
                      title="If it is running: its requests, tool calls and grants; revoke or change its AWS access">
                      Manage…
                    </Button>
                  )}
                  {open && row.instance_id && live !== 'running' && live !== 'pending' && (
                    <>
                      {/* Its state unknown, it may still be running: Continue is not the step to suggest. */}
                      <Button kind={live ? 'primary' : 'outline'} small disabled={job?.running} onClick={() => setContinuing(row)}
                        title="Start its instance again and carry the agent's conversation on, now or at a time">Continue…</Button>
                      <Button small disabled={job?.running} onClick={() => act(() => api.fetchRemote(row.id))}>Bring back</Button>
                    </>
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
                <details open={job.running || !!job.error} style={{ marginTop: 8 }}>
                  <summary style={{ cursor: 'pointer', fontSize: 12.5, color: colors.muted }}>
                    {job.running ? 'What it is doing' : `What the ${job.action} said`}
                  </summary>
                  <pre style={{ ...s.pre, maxHeight: 160, overflow: 'auto', marginTop: 6, fontSize: 11.5 }}>
                    {job.lines.slice(-12).join('\n')}{job.running ? '\n…' : ''}
                  </pre>
                </details>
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
                  {result.ref && ((result.changes?.length ?? 0) > 0 || Object.keys(result.commits ?? {}).length > 0) && (
                    <>
                      {(result.changes?.length ?? 0) > 0 && <>
                        <div style={s.hint}>The agent's changes ({result.changes?.length} files):</div>
                        <pre style={{ ...s.pre, maxHeight: 200, overflow: 'auto', fontSize: 11.5 }}>{result.stat}</pre>
                      </>}
                      {Object.keys(result.commits ?? {}).length > 0 && (
                        <div style={s.hint}>The agent's commits: {Object.entries(result.commits ?? {}).map(([name, commit]) => `${name} at ${commit.slice(0, 7)}`).join(', ')}</div>
                      )}
                      {(result.symlinks?.length ?? 0) > 0 && <div style={s.hint}>Symbolic links among them: {result.symlinks?.join(', ')}</div>}
                      {(result.left_out?.length ?? 0) > 0 && <div style={s.hint}>Not brought back (secrets, large files, the .git of a repository made in the folder): {result.left_out?.join(', ')}</div>}
                      {applied[row.id] ? (
                        <div style={{ ...s.hint, color: colors.success }}>{applied[row.id]}</div>
                      ) : (
                        <Button kind="primary" small style={{ marginTop: 6 }} onClick={() => act(async () => {
                          const outcome = await api.applyRemote(row.id);
                          setApplied((a) => ({ ...a, [row.id]: row.new_folder
                            ? `Written to ${outcome.folder ?? row.workspace}.${outcome.notes?.length ? ` ${outcome.notes.join(' ')}` : ' Its repositories are cloned there: git status shows the agent\'s changes.'}`
                            : (outcome.elsewhere
                            ? `You changed some of the same files since the start: the whole result is in ${outcome.elsewhere}, your folder is untouched.`
                            : `Applied: ${outcome.written.length} written, ${outcome.deleted.length} deleted.`)
                              + (outcome.notes?.length ? ` ${outcome.notes.join(' ')}` : '') }));
                        })}>{row.new_folder ? `Make ${baseName(row.workspace)} here` : `Apply to ${baseName(row.workspace)}`}</Button>
                      )}
                    </>
                  )}
                  {result.session_id && <div style={s.hint}>Its records are in Analysis (session {result.session_id}).</div>}
                </div>
              )}
            </article>
            </Fragment>
          );
        })}
      </div>
      {continuing && (
        <WhenPicker
          title={`Continue ${baseName(continuing.workspace) || continuing.id}`}
          intro={<>Its instance starts again with new credentials, and the agent carries on the same conversation. At a time: cactus-ui or <code style={s.mono}>cactus schedule run</code> must be running then.</>}
          withTask taskPlaceholder="Leave empty: carry on where it left off (after a usage limit: resume.message)"
          confirmLabel={(when) => (when === 'now' ? 'Continue now' : `Continue ${when}`)} busy={busy} error={error}
          onConfirm={(choice) => {
            setBusy(true);
            void act(() => api.continueRemoteSession(continuing.id, choice.task, choice.at)).finally(() => {
              setBusy(false);
              setContinuing(null);
            });
          }}
          onClose={() => setContinuing(null)}
        />
      )}
      {managing && <RemoteLivePanel row={managing} onClose={() => setManaging(null)} />}
      {timeline?.session_id && (
        <Modal title={`Timeline · ${baseName(timeline.workspace) || timeline.id}`} onClose={() => setTimeline(null)} width={1100}>
          <SessionTimeline sessionId={timeline.session_id} />
        </Modal>
      )}
      {removing && (
        <RemoveDialog title={`Remove ${baseName(removing.workspace) || removing.id}?`} offerAnalysis={Boolean(removing.session_id)}
          intro={removing.session_id
            ? <>Its card leaves this list. Its records came back to this computer, for Analysis: they stay unless you tick below.</>
            : <>Its card leaves this list. Its records never came back, so Analysis has nothing of it; deleting removes its card's state and log.</>}
          onConfirm={async (removal) => {
            await api.removeRemote(removing.id, removal);
            await load();
          }}
          onClose={() => setRemoving(null)} />
      )}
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
            agent did since the start and the session's records: without them, Analysis has nothing of it. Bring them
            back first? Your folder changes only when you choose <b>Apply</b>, and the card stays, for Analysis.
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
    </section>
  );
}
