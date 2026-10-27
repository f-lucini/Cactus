/**
 * What this computer's schedule holds for one page (src/schedule.py), in a
 * few lines: local sessions to start and the instructions running ones hold
 * for later (their resume, src/limits.py), or remote sessions to start; then
 * what ran recently (done, failed, missed, cancelled), folded. A remote
 * session's continuation is on its own card (RemoteSessions), not repeated.
 * Nothing shows while there is nothing to say.
 */

import { useCallback, useEffect, useState, type CSSProperties } from 'react';

import * as api from '../api';
import type { RemoteRow, ScheduleJob, SessionSummary } from '../types';
import { Button, Pill, baseName, colors, s, shortTime, type Tone } from '../ui';

const POLL_MS = 20_000;
const STATUS_TONES: Record<ScheduleJob['status'], Tone> = {
  scheduled: 'info', running: 'success', done: 'success', failed: 'danger', missed: 'danger', cancelled: 'neutral',
};

interface Upcoming {
  key: string;
  at: string;
  what: string;
  task: string;
  running: boolean;
  cancel: () => Promise<unknown>;
}

export function ScheduledJobs({ where, refreshKey = 0 }: { where: 'local' | 'remote'; refreshKey?: number }) {
  const [jobs, setJobs] = useState<ScheduleJob[]>([]);
  const [runner, setRunner] = useState<{ running: boolean; here: boolean } | null>(null);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [remotes, setRemotes] = useState<RemoteRow[]>([]);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [schedule, list, rows] = await Promise.all([
        api.getSchedule(),
        where === 'local' ? api.getSessions().catch(() => [] as SessionSummary[]) : Promise.resolve([] as SessionSummary[]),
        where === 'remote' ? api.getRemoteSessions().catch(() => [] as RemoteRow[]) : Promise.resolve([] as RemoteRow[]),
      ]);
      setJobs(schedule.jobs);
      setRunner(schedule.runner);
      setSessions(list);
      setRemotes(rows);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [where]);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [load, refreshKey]);

  const act = async (work: () => Promise<unknown>) => {
    try {
      await work();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    void load();
  };

  const mine = jobs.filter((j) => (where === 'local' ? j.kind === 'start' && j.where === 'local' : j.kind === 'continue' || j.where === 'remote'));
  const names = Object.fromEntries(remotes.map((r) => [r.id, baseName(r.workspace)]));
  const whatOf = (j: ScheduleJob) => (j.kind === 'start' ? `New session · ${baseName(j.target)}` : `Continue · ${names[j.target] ?? j.target}`);
  const upcoming: Upcoming[] = [
    ...mine.filter((j) => j.kind === 'start' && (j.status === 'scheduled' || j.status === 'running')).map((j) => ({
      key: j.id, at: j.at, what: whatOf(j), task: j.task, running: j.status === 'running', cancel: () => api.cancelScheduled(j.id),
    })),
    ...sessions.filter((x) => x.status === 'running' && x.resume?.status === 'scheduled' && x.resume.at).map((x) => ({
      key: x.session_id, at: x.resume!.at!, running: false, what: `${x.resume!.limit ? 'Resume' : 'Instruction'} · ${baseName(x.workspace)}`,
      task: x.resume!.message || '', cancel: () => api.resumeSession(x.session_id, 'cancel'),
    })),
  ].sort((a, b) => (a.at < b.at ? -1 : 1));
  const past = mine.filter((j) => j.status !== 'scheduled' && j.status !== 'running')
    .sort((a, b) => ((a.finished || a.at) < (b.finished || b.at) ? 1 : -1)).slice(0, 8);
  const waiting = upcoming.length > 0 || mine.some((j) => j.status === 'scheduled');

  if (upcoming.length === 0 && past.length === 0 && !error) return null;

  return (
    <section aria-label="Scheduled" data-testid="scheduled-jobs" style={styles.box}>
      <div style={{ ...s.row, flexWrap: 'wrap', gap: 8 }}>
        <strong style={{ fontSize: 13 }}>Scheduled</strong>
        {waiting && runner && !runner.running && (
          <Pill tone="warning" title="cactus-ui, or cactus schedule run, runs the schedule">No runner</Pill>
        )}
        {upcoming.length === 0 && <span style={{ fontSize: 12.5, color: colors.muted }}>Nothing upcoming</span>}
      </div>
      {upcoming.map((u) => (
        <div key={u.key} data-testid="scheduled-job" style={styles.line}>
          <span style={styles.at}>{shortTime(u.at)}</span>
          <span style={{ fontWeight: 600 }}>{u.what}</span>
          {u.task && <span style={styles.task} title={u.task}>{u.task}</span>}
          <span style={{ marginLeft: 'auto' }}>
            {u.running ? <Pill tone="success" live>running</Pill>
              : <Button small kind="link" onClick={() => void act(u.cancel)}>Cancel</Button>}
          </span>
        </div>
      ))}
      {past.length > 0 && (
        <details style={{ marginTop: 4 }}>
          <summary style={styles.summary}>Recent ({past.length})</summary>
          {past.map((j) => (
            <div key={j.id} style={styles.line}>
              <Pill tone={STATUS_TONES[j.status]}>{j.status}</Pill>
              <span>{whatOf(j)}</span>
              {j.detail && <span style={styles.task} title={j.detail}>{j.detail}</span>}
              <span style={{ ...styles.at, marginLeft: 'auto' }}>{shortTime(j.finished || j.at)}</span>
            </div>
          ))}
        </details>
      )}
      {error && <div style={{ ...s.error, margin: '6px 0 0' }}>{error}</div>}
    </section>
  );
}

const styles: Record<string, CSSProperties> = {
  box: { ...s.card, padding: '8px 14px', marginBottom: 14, borderLeft: `3px solid ${colors.info}` },
  line: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '4px 10px', padding: '5px 0', fontSize: 13, borderTop: `1px solid ${colors.border}` },
  at: { fontWeight: 650, whiteSpace: 'nowrap', fontVariantNumeric: 'tabular-nums', color: colors.muted },
  task: { color: colors.muted, minWidth: 0, flex: '1 1 160px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  summary: { cursor: 'pointer', fontSize: 12.5, fontWeight: 600, color: colors.muted, padding: '4px 0' },
};
