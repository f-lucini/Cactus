/**
 * What runs later: the agents stopped at their plan's usage limit, with their
 * resume (src/limits.py), and the remote sessions' continuations set for a
 * time (src/schedule.py), run by this computer while the Web UI's server or
 * `cactus schedule run` runs.
 */

import { useCallback, useEffect, useState, type CSSProperties } from 'react';
import * as api from '../api';
import type { RemoteRow, ScheduleJob } from '../types';
import { Button, GroupLabel, PageHeader, PageTabs, Pill, baseName, colors, s, shortTime, useHashTab, type Tone } from '../ui';
import { LimitBanner } from '../components/LimitBanner';
import { ContextBar } from '../components/ContextBar';
import { ConfigureTab } from '../components/ConfigSections';
import { useConfig } from '../configStore';
import { scheduleBar } from '../bars';

const POLL_MS = 20_000;
const STATUS_TONES: Record<ScheduleJob['status'], Tone> = {
  scheduled: 'info', running: 'success', done: 'success', failed: 'danger', missed: 'danger', cancelled: 'neutral',
};

export function SchedulePage() {
  const tab = useHashTab(['upcoming', 'configure'] as const);
  const store = useConfig();
  const [jobs, setJobs] = useState<ScheduleJob[]>([]);
  const [runner, setRunner] = useState<{ running: boolean; here: boolean } | null>(null);
  const [names, setNames] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [schedule, rows] = await Promise.all([api.getSchedule(), api.getRemoteSessions().catch(() => [] as RemoteRow[])]);
      setJobs(schedule.jobs);
      setRunner(schedule.runner);
      setNames(Object.fromEntries(rows.map((r) => [r.id, baseName(r.workspace)])));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  const cancel = async (id: string) => {
    try {
      await api.cancelScheduled(id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    void load();
  };

  const upcoming = jobs.filter((j) => j.status === 'scheduled' || j.status === 'running').sort((a, b) => (a.at < b.at ? -1 : 1));
  const past = jobs.filter((j) => !upcoming.includes(j)).sort((a, b) => ((a.finished || a.at) < (b.finished || b.at) ? 1 : -1)).slice(0, 10);

  return (
    <div>
      <PageHeader title="Schedule" subtitle="Resumes after a usage limit, and runs set for later.">
        {runner && (runner.running
          ? <Pill tone="success" live>Runner on</Pill>
          : <Pill tone="warning" title="cactus-ui, or cactus schedule run, runs the schedule">No runner</Pill>)}
      </PageHeader>

      {store.config && <ContextBar page="schedule" forSessions={false} label="What happens at a usage limit" items={scheduleBar(store.config)} />}
      <PageTabs page="schedule" label="Schedule views" current={tab}
        tabs={[{ id: 'upcoming', label: 'Upcoming', count: upcoming.length }, { id: 'configure', label: 'Configure' }]} />

      {tab === 'configure' ? <ConfigureTab sections={['resume']} /> : <>
        {error && <div style={s.error}>{error}</div>}
        <GroupLabel>Usage limits</GroupLabel>
        <LimitBanner empty={<div style={{ ...s.card, ...s.empty, padding: 20 }}>No agent is waiting for its limit.</div>} />

        <GroupLabel>Continuations</GroupLabel>
        {upcoming.length === 0 ? <div style={{ ...s.card, ...s.empty, padding: 20 }}>Nothing scheduled.</div> : (
          <div style={{ ...s.card, padding: 0, overflowX: 'auto' }}>
            <table style={styles.table}>
              <thead>
                <tr><th style={styles.th}>When</th><th style={styles.th}>Session</th><th style={styles.th}>Instruction</th><th style={styles.th}>Set from</th><th style={styles.th}><span className="sr-only">Actions</span></th></tr>
              </thead>
              <tbody>
                {upcoming.map((j) => (
                  <tr key={j.id} style={styles.tr}>
                    <td style={{ ...styles.td, fontWeight: 650, whiteSpace: 'nowrap' }}>{shortTime(j.at)}</td>
                    <td style={styles.td}><a href="#/remote">{names[j.target] ?? j.target}</a></td>
                    <td style={{ ...styles.td, color: colors.muted }}>{j.task || 'Continue'}</td>
                    <td style={{ ...styles.td, color: colors.muted }}>{j.by}</td>
                    <td style={{ ...styles.td, textAlign: 'right' }}>
                      {j.status === 'running' ? <Pill tone="success" live>running</Pill>
                        : <Button small kind="danger" onClick={() => void cancel(j.id)}>Cancel</Button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {past.length > 0 && <>
          <GroupLabel>Recently</GroupLabel>
          <ul style={{ ...s.card, listStyle: 'none', padding: 0 }}>
            {past.map((j, i) => (
              <li key={j.id} style={{ ...s.row, flexWrap: 'wrap', gap: 10, padding: '10px 16px', borderTop: i ? `1px solid ${colors.border}` : undefined, fontSize: 13.5 }}>
                <Pill tone={STATUS_TONES[j.status]}>{j.status}</Pill>
                <span style={{ flex: 1, minWidth: 0 }}>{names[j.target] ?? j.target}{j.detail ? `: ${j.detail}` : ''}</span>
                <span style={{ color: colors.muted }}>{shortTime(j.finished || j.at)}</span>
              </li>
            ))}
          </ul>
        </>}
      </>}
    </div>
  );
}

const styles = {
  table: { width: '100%', borderCollapse: 'collapse', fontSize: 13.5, minWidth: 640 },
  th: { textAlign: 'left', padding: '10px 16px', fontSize: 12, fontWeight: 600, color: colors.muted },
  tr: { borderTop: `1px solid ${colors.border}` },
  td: { padding: '10px 16px', verticalAlign: 'top' },
} satisfies Record<string, CSSProperties>;
