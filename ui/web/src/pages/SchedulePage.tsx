/**
 * What runs later: the agents stopped at their plan's usage limit, with their
 * resume (src/limits.py); what the schedule starts at a time (src/schedule.py),
 * run by this computer while the Web UI's server or `cactus schedule run`
 * runs: remote sessions continued, new sessions started; and the
 * instructions a running local session holds for later (its own process
 * runs them, as it runs a resume).
 *
 * New schedules either: a new session, with the start form (its options, a
 * time, a first instruction), or an instruction to a session that exists (a
 * running local one, a remote one whose work is on its instance).
 */

import { useCallback, useEffect, useState, type CSSProperties } from 'react';
import * as api from '../api';
import type { RemoteRow, ScheduleJob, SessionSummary } from '../types';
import { Button, Field, GroupLabel, IconPlus, Modal, PageHeader, PageTabs, Pill, baseName, colors, s, shortTime, useHashTab, type Tone } from '../ui';
import { LimitBanner } from '../components/LimitBanner';
import { ContextBar } from '../components/ContextBar';
import { ConfigureTab } from '../components/ConfigSections';
import { NewSessionForm } from '../components/NewSessionForm';
import { WhenField } from '../components/WhenPicker';
import { useConfig } from '../configStore';
import { scheduleBar, startPanel } from '../bars';

const POLL_MS = 20_000;
const STATUS_TONES: Record<ScheduleJob['status'], Tone> = {
  scheduled: 'info', running: 'success', done: 'success', failed: 'danger', missed: 'danger', cancelled: 'neutral',
};
const OPEN_REMOTE = new Set(['launching', 'launched']);

type NewKind = 'local' | 'remote' | 'instruction';

/** One line of Upcoming: a job of the schedule, or a local session's resume. */
interface Upcoming {
  key: string;
  at: string;
  what: string;
  href: string;
  task: string;
  by: string;
  running: boolean;
  cancel: () => Promise<unknown>;
}

export function SchedulePage() {
  const tab = useHashTab(['upcoming', 'configure'] as const);
  const store = useConfig();
  const [jobs, setJobs] = useState<ScheduleJob[]>([]);
  const [runner, setRunner] = useState<{ running: boolean; here: boolean } | null>(null);
  const [remotes, setRemotes] = useState<RemoteRow[]>([]);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState<NewKind | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [schedule, rows, list] = await Promise.all([api.getSchedule(), api.getRemoteSessions().catch(() => [] as RemoteRow[]),
        api.getSessions().catch(() => [] as SessionSummary[])]);
      setJobs(schedule.jobs);
      setRunner(schedule.runner);
      setRemotes(rows);
      setSessions(list);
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

  const act = async (work: () => Promise<unknown>) => {
    try {
      await work();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    void load();
  };

  const names = Object.fromEntries(remotes.map((r) => [r.id, baseName(r.workspace)]));
  const running = sessions.filter((x) => x.status === 'running');
  const upcoming: Upcoming[] = [
    ...jobs.filter((j) => j.status === 'scheduled' || j.status === 'running').map((j) => ({
      key: j.id, at: j.at, by: j.by, running: j.status === 'running', task: j.task,
      what: j.kind === 'start' ? `New ${j.where} session · ${baseName(j.target)}` : `Continue · ${names[j.target] ?? j.target}`,
      href: j.kind === 'start' && j.where === 'local' ? '#/sessions' : '#/remote',
      cancel: () => api.cancelScheduled(j.id),
    })),
    ...running.filter((x) => x.resume?.status === 'scheduled' && x.resume.at).map((x) => ({
      key: x.session_id, at: x.resume!.at!, by: x.resume!.by || 'user', running: false,
      task: x.resume!.message || (x.resume!.limit ? 'Resume after the usage limit' : ''),
      what: `Local session · ${baseName(x.workspace)}`, href: '#/sessions',
      cancel: () => api.resumeSession(x.session_id, 'cancel'),
    })),
  ].sort((a, b) => (a.at < b.at ? -1 : 1));
  const past = jobs.filter((j) => j.status !== 'scheduled' && j.status !== 'running')
    .sort((a, b) => ((a.finished || a.at) < (b.finished || b.at) ? 1 : -1)).slice(0, 10);

  const done = (text: string) => { setCreating(null); setNote(text); void load(); };
  const panel = creating === 'local' || creating === 'remote'
    ? (store.config ? startPanel(store.config, store.original, store.choices, creating) : { initial: {}, chips: undefined }) : null;

  return (
    <div>
      <PageHeader title="Schedule" subtitle="Resumes after a usage limit, and what starts later.">
        {runner && (runner.running
          ? <Pill tone="success" live>Runner on</Pill>
          : <Pill tone="warning" title="cactus-ui, or cactus schedule run, runs the schedule">No runner</Pill>)}
        <Button kind="primary" onClick={() => { setNote(null); setCreating('local'); }}><IconPlus />New</Button>
      </PageHeader>

      {store.config && <ContextBar page="schedule" forSessions={false} label="What happens at a usage limit" items={scheduleBar(store.config)} />}
      <PageTabs page="schedule" label="Schedule views" current={tab}
        tabs={[{ id: 'upcoming', label: 'Upcoming', count: upcoming.length }, { id: 'configure', label: 'Configure' }]} />

      {tab === 'configure' ? <ConfigureTab sections={['resume']} /> : <>
        {error && <div style={s.error}>{error}</div>}
        {note && <div role="status" style={s.success}>{note}</div>}
        <GroupLabel>Usage limits</GroupLabel>
        <LimitBanner empty={<div style={{ ...s.card, ...s.empty, padding: 20 }}>No agent is waiting for its limit.</div>} />

        <GroupLabel>Upcoming</GroupLabel>
        {upcoming.length === 0 ? (
          <div style={{ ...s.card, ...s.empty, padding: 20 }}>
            Nothing scheduled. <Button kind="link" small onClick={() => setCreating('local')}>Schedule a session</Button>
          </div>
        ) : (
          <div style={{ ...s.card, padding: 0, overflowX: 'auto' }}>
            <table style={styles.table}>
              <thead>
                <tr><th style={styles.th}>When</th><th style={styles.th}>What</th><th style={styles.th}>Instruction</th><th style={styles.th}>Set from</th><th style={styles.th}><span className="sr-only">Actions</span></th></tr>
              </thead>
              <tbody>
                {upcoming.map((u) => (
                  <tr key={u.key} style={styles.tr}>
                    <td style={{ ...styles.td, fontWeight: 650, whiteSpace: 'nowrap' }}>{shortTime(u.at)}</td>
                    <td style={styles.td}><a href={u.href}>{u.what}</a></td>
                    <td style={{ ...styles.td, color: colors.muted }}>{u.task || 'Continue'}</td>
                    <td style={{ ...styles.td, color: colors.muted }}>{u.by}</td>
                    <td style={{ ...styles.td, textAlign: 'right' }}>
                      {u.running ? <Pill tone="success" live>running</Pill>
                        : <Button small kind="danger" onClick={() => void act(u.cancel)}>Cancel</Button>}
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
                <span style={{ flex: 1, minWidth: 0 }}>
                  {j.kind === 'start' ? `New ${j.where} session · ${baseName(j.target)}` : names[j.target] ?? j.target}{j.detail ? `: ${j.detail}` : ''}
                </span>
                <span style={{ color: colors.muted }}>{shortTime(j.finished || j.at)}</span>
              </li>
            ))}
          </ul>
        </>}
      </>}

      {creating && (
        <Modal title="Schedule" side width={780} onClose={() => setCreating(null)}>
          <div role="radiogroup" aria-label="What to schedule" className="segmented" style={s.segmented}>
            {([['local', 'New local session'], ['remote', 'New remote session'], ['instruction', 'Instruction to a session']] as const).map(([kind, label]) => {
              const disabled = kind === 'remote' && !store.config?.remote.profile;
              return (
                <button key={kind} type="button" role="radio" aria-checked={creating === kind} disabled={disabled}
                  title={disabled ? 'Remote sessions need the account, in Remote › Configure' : undefined}
                  onClick={() => setCreating(kind)} style={{ ...s.segment, ...(creating === kind ? s.segmentOn : {}) }}>{label}</button>
              );
            })}
          </div>
          {panel ? (
            <NewSessionForm key={creating} where={creating as 'local' | 'remote'} schedule initialOptions={panel.initial} chips={panel.chips}
              onStarted={() => setCreating(null)} onCancel={() => setCreating(null)}
              onScheduled={(job, local) => done(`${job.where === 'remote' ? 'The remote' : 'The'} session starts at ${local ?? shortTime(job.at)}.`)} />
          ) : (
            <InstructionForm sessions={running} remotes={remotes.filter((r) => OPEN_REMOTE.has(r.status) && r.instance_id)}
              onCancel={() => setCreating(null)} onDone={done} />
          )}
        </Modal>
      )}
    </div>
  );
}

/**
 * An instruction for later to a session that exists: a running local one
 * (its process gives it to the agent's CLI in the container, in its latest
 * conversation, as after a usage limit) or a remote one, continued on its
 * instance with it.
 */
function InstructionForm({ sessions, remotes, onCancel, onDone }: {
  sessions: SessionSummary[];
  remotes: RemoteRow[];
  onCancel: () => void;
  onDone: (note: string) => void;
}) {
  const targets = [
    ...sessions.map((x) => ({ value: `local:${x.session_id}`, label: `${baseName(x.workspace)} · local, running` })),
    ...remotes.map((r) => ({ value: `remote:${r.id}`, label: `${baseName(r.workspace)} · remote${r.scheduled ? ', a continuation set' : ''}` })),
  ];
  const [target, setTarget] = useState(targets[0]?.value ?? '');
  const [when, setWhen] = useState('+1h');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [kind, id] = target.split(/:(.*)/s);

  if (targets.length === 0) {
    return <div style={{ ...s.empty, padding: 24 }}>No running local session, and no remote session with its work on an instance.</div>;
  }

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const outcome = kind === 'local'
        ? await api.resumeSession(id, 'schedule', when, message.trim())
        : await api.continueRemoteSession(id, message.trim(), when);
      onDone(`The instruction goes at ${outcome.local ?? when}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ paddingTop: 4 }}>
      <Field label="Session" hint={kind === 'remote' ? 'Its instance starts again at that time; one continuation per session.'
        : 'It must still run then: the agent gets it in the container, in its latest conversation.'}>
        {(fieldId) => (
          <select id={fieldId} style={s.input} value={target} onChange={(e) => setTarget(e.target.value)}>
            {targets.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
          </select>
        )}
      </Field>
      <Field label="Instruction" hint={kind === 'remote' ? 'Empty: carry on where it left off.' : undefined}>
        {(fieldId) => (
          <textarea id={fieldId} style={{ ...s.input, minHeight: 90, resize: 'vertical' }} value={message}
            placeholder="Run the tests again and fix what fails" onChange={(e) => setMessage(e.target.value)} />
        )}
      </Field>
      <Field label="When">
        <WhenField value={when} onChange={setWhen} />
      </Field>
      {error && <div style={s.error}>{error}</div>}
      <div style={{ ...s.row, justifyContent: 'flex-end', marginTop: 8 }}>
        <Button onClick={onCancel} disabled={busy}>Cancel</Button>
        <Button kind="primary" disabled={busy || !when || (kind === 'local' && !message.trim())} onClick={() => void submit()}>
          {busy ? 'Scheduling…' : 'Schedule the instruction'}
        </Button>
      </div>
    </div>
  );
}

const styles = {
  table: { width: '100%', borderCollapse: 'collapse', fontSize: 13.5, minWidth: 640 },
  th: { textAlign: 'left', padding: '10px 16px', fontSize: 12, fontWeight: 600, color: colors.muted },
  tr: { borderTop: `1px solid ${colors.border}` },
  td: { padding: '10px 16px', verticalAlign: 'top' },
} satisfies Record<string, CSSProperties>;
