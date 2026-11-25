/**
 * Local sessions: start one (every CLI option, in a panel), now or at a time,
 * list them, stop them, and answer their permission requests. Above them, the
 * agents waiting at their usage limit (LimitBanner) and what the schedule
 * holds for this computer (ScheduledJobs). A running session takes an
 * instruction, now or later. The bar above holds the agent and editor new
 * sessions get; Configure, the rest of the container and the usage limits.
 */

import React, { useCallback, useEffect, useState, type ReactNode } from 'react';
import * as api from '../api';
import { useWebSocket } from '../hooks';
import type { BudgetUsage, PermissionAction, PermissionStatement, ResumeState, ScheduleJob, SessionDetail, SessionSummary, StartSessionOptions, WSEvent } from '../types';
import { Button, GroupLabel, IconGear, IconPlay, IconPlus, Modal, PageHeader, PageTabs, Pill, baseName, colors, formatDate, s, shortTime, toneColor, useHashTab, type Tone } from '../ui';
import { WhenPicker } from '../components/WhenPicker';
import { LimitBanner } from '../components/LimitBanner';
import { ScheduledJobs } from '../components/ScheduledJobs';
import { NewSessionForm } from '../components/NewSessionForm';
import { ContextBar } from '../components/ContextBar';
import { ConfigureTab } from '../components/ConfigSections';
import { useConfig } from '../configStore';
import { localBar, startPanel, type StartChips } from '../bars';
import { discardDraft, getDraft, useReopen } from '../drafts';
import { PermissionRequestCard } from '../components/PermissionRequestCard';
import { SessionTimeline } from '../components/SessionTimeline';
import { RemoveDialog } from '../components/RemoveDialog';
import { agentsAndEditor, cliCommand } from '../cli';

const STATUS_COLORS: Record<string, string> = {
  running: colors.success,
  starting: '#eab308',
  stopping: '#f97316',
  stopped: colors.muted,
  error: '#ef4444',
};

export function SessionsPage() {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<SessionDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const store = useConfig();
  // The start panel, opened with what the bars chose (bars.ts), computed once as it opens, or with the draft
  // (drafts.ts) a panel closed without Cancel left.
  const [panel, setPanel] = useState<{ initial: Partial<StartSessionOptions>; chips?: StartChips; fromDraft?: boolean } | null>(null);
  const showForm = panel !== null;
  const setShowForm = (open: boolean) => {
    const draft = open ? getDraft('local') : undefined;
    setPanel(draft ? { initial: draft.initial, chips: draft.chips, fromDraft: true } : open && store.config
      ? startPanel(store.config, store.original, store.choices, 'local') : open ? { initial: {} } : null);
  };
  useReopen('local', (draft) => { setEditingOptions(null); setPanel({ initial: draft.initial, chips: draft.chips, fromDraft: true }); });
  const tab = useHashTab(['sessions', 'configure'] as const);
  const [restarting, setRestarting] = useState<string | null>(null);
  // A finished session whose workspace is gone: asked before it is recreated
  const [confirmRestart, setConfirmRestart] = useState<{ sessionId: string; workspace: string } | null>(null);
  // Edit options before restarting a session
  const [editingOptions, setEditingOptions] = useState<{ sessionId: string; options: Partial<StartSessionOptions> } | null>(null);
  // A running session's AWS access, changed while it runs (its start options, as the form opens on them).
  const [changing, setChanging] = useState<{ sessionId: string; workspace: string; options: Partial<StartSessionOptions> } | null>(null);
  // A session carried on remotely, and its next instruction.
  const [continuing, setContinuing] = useState<{ sessionId: string; task: string; busy: boolean; error: string | null } | null>(null);
  // The session whose timeline a card opened.
  const [timelineOf, setTimelineOf] = useState<SessionSummary | null>(null);
  // A finished session being removed from Recent: the dialog asks what goes with it.
  const [removing, setRemoving] = useState<SessionSummary | null>(null);
  // What the schedule holds: reloaded when the panel sets something there.
  const [scheduleKey, setScheduleKey] = useState(0);
  const [note, setNote] = useState<string | null>(null);
  const scheduledNote = (job: ScheduleJob, local?: string) => {
    setNote(`The session starts at ${local ?? shortTime(job.at)}.`);
    setScheduleKey((n) => n + 1);
  };

  const loadSessions = useCallback(async () => {
    try {
      const data = await api.getSessions();
      setSessions(data);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load sessions');
    } finally {
      setLoading(false);
    }
  }, []);

  const loadDetail = useCallback(async (sessionId: string) => {
    try {
      setSelectedDetail(await api.getSession(sessionId));
    } catch (e) {
      console.error('Failed to load session detail:', e);
    }
  }, []);

  // Events refresh the list and the open session; the desktop notification is App's job
  const handleEvent = useCallback(
    (event: WSEvent) => {
      if (selectedId === event.session_id) {
        loadDetail(event.session_id);
      }
      loadSessions();
    },
    [loadSessions, loadDetail, selectedId]
  );

  useWebSocket({ onEvent: handleEvent });

  useEffect(() => {
    loadSessions();
    const interval = setInterval(loadSessions, 10000);
    return () => clearInterval(interval);
  }, [loadSessions]);

  useEffect(() => {
    if (selectedId) {
      loadDetail(selectedId);
      const interval = setInterval(() => loadDetail(selectedId), 5000); // credentials countdown
      return () => clearInterval(interval);
    }
    setSelectedDetail(null);
  }, [selectedId, loadDetail]);

  const handleStop = async (sessionId: string) => {
    if (!confirm(`Stop session ${sessionId}?`)) return;
    try {
      await api.stopSession(sessionId);
      loadSessions();
    } catch (e) {
      alert(e instanceof Error ? e.message : 'Failed to stop session');
    }
  };

  /**
   * Takes a finished session's workspace + permissions out of Recent, once the dialog says what goes with
   * it: by default its report and journal stay in Analysis.
   */
  const handleHide = async (session: SessionSummary, removal: api.Removal) => {
    await api.hideSession(session.session_id, removal);
    if (selectedId === session.session_id) setSelectedId(null);
    loadSessions();
  };

  /** Start a finished session again with the options it was started with (POST /sessions/{id}/restart). */
  const handleRestart = async (sessionId: string, createWorkspace = false) => {
    setRestarting(sessionId);
    setError(null);
    try {
      const result = await api.restartSession(sessionId, createWorkspace);
      setConfirmRestart(null);
      loadSessions();
      setSelectedId(result.session_id);
    } catch (e) {
      const message = e instanceof Error ? e.message : 'Failed to start the session again';
      if (!createWorkspace && /does not exist/.test(message)) {
        const workspace = sessions.find((x) => x.session_id === sessionId)?.workspace || message;
        setConfirmRestart({ sessionId, workspace });
      } else {
        setError(message);
      }
    } finally {
      setRestarting(null);
    }
  };

  /** Open edit dialog to modify options before restarting. */
  const handleEditAndRestart = async (sessionId: string) => {
    try {
      const detail = await api.getSession(sessionId);
      if (!detail.start_options) throw new Error('This session recorded no start options');
      setEditingOptions({ sessionId, options: detail.start_options });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load session options');
    }
  };

  /** The form on a running session's start options: what it applies changes its AWS access at once. */
  const handleChangeRunning = async (sessionId: string) => {
    try {
      const detail = await api.getSession(sessionId);
      if (!detail.start_options) throw new Error('This session recorded no start options');
      setChanging({ sessionId, workspace: detail.workspace || '', options: detail.start_options });
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load session options');
    }
  };

  const handlePermissionResponse = async (
    sessionId: string,
    requestId: string,
    action: PermissionAction,
    edited?: PermissionStatement[]
  ) => {
    await api.respondToPermission(sessionId, requestId, action, edited);
    loadDetail(sessionId);
    loadSessions();
  };

  const active = sessions.filter((x) => x.status === 'running' || x.status === 'starting' || x.status === 'stopping');
  const past = sessions.filter((x) => !active.includes(x));

  return (
    <div>
      <PageHeader title="Local sessions" subtitle="One agent, one workspace, only the AWS access you chose.">
        <Button kind="primary" onClick={() => { setNote(null); setShowForm(true); }}><IconPlus />New session</Button>
      </PageHeader>

      {store.config && <ContextBar page="sessions" label="Defaults of new local sessions" items={localBar(store.config, store.original)} />}
      <PageTabs page="sessions" label="Local sessions views" current={tab}
        tabs={[{ id: 'sessions', label: 'Sessions', count: active.length }, { id: 'configure', label: 'Configure' }]} />

      {showForm && (
        <Modal title={panel?.fromDraft ? 'New local session (draft)' : 'New local session'} side width={780} onClose={() => setShowForm(false)}>
          <NewSessionForm
            where="local"
            initialOptions={panel?.initial}
            chips={panel?.chips}
            draft={{ kind: 'local', fromDraft: panel?.fromDraft }}
            onStarted={(id) => {
              loadSessions();
              setSelectedId(id);
              setShowForm(false);
              window.location.hash = '#/sessions';
            }}
            onCancel={() => { discardDraft('local'); setShowForm(false); }}
            onScheduled={(job, local) => { setShowForm(false); scheduledNote(job, local); }}
          />
        </Modal>
      )}

      {tab === 'configure' ? <ConfigureTab sections={['agents', 'resume']} /> : <>
      {error && <div style={s.error}>{error}</div>}
      {note && <div role="status" style={s.success}>{note}</div>}
      <LimitBanner />
      <ScheduledJobs where="local" refreshKey={scheduleKey} />

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 20, alignItems: 'start' }}>
        <div>
          {loading ? (
            <div style={s.empty}>Loading sessions…</div>
          ) : sessions.length === 0 ? (
            <div style={s.empty}>No sessions yet.</div>
          ) : (
            <>
              {active.length > 0 && <GroupLabel>Active</GroupLabel>}
              {active.map((session) => (
                <SessionCard key={session.session_id} session={session} selected={session.session_id === selectedId}
                  onSelect={() => setSelectedId(session.session_id)} onStop={() => handleStop(session.session_id)}
                  onTimeline={() => setTimelineOf(session)} onChangeRunning={() => handleChangeRunning(session.session_id)} />
              ))}
              {past.length > 0 && (
                <div title="The latest run of each workspace + permissions combination, up to 10">
                  <GroupLabel hint="latest run of each workspace + permissions">Recent</GroupLabel>
                </div>
              )}
              {past.map((session) => (
                <SessionCard
                  key={session.session_id}
                  session={session}
                  selected={session.session_id === selectedId}
                  onSelect={() => setSelectedId(session.session_id)}
                  onStop={() => handleStop(session.session_id)}
                  onTimeline={() => setTimelineOf(session)}
                  onRestart={session.workspace ? () => handleRestart(session.session_id) : undefined}
                  onEditRestart={session.workspace ? () => handleEditAndRestart(session.session_id) : undefined}
                  onHide={() => setRemoving(session)}
                  restarting={restarting === session.session_id}
                />
              ))}
            </>
          )}
        </div>

        <div style={{ ...s.card, minHeight: 300, position: 'sticky', top: 16, alignSelf: 'start', ...(selectedDetail ? {} : styles.emptyDetail) }}>
          {selectedDetail && (
            <div style={{ ...s.row, justifyContent: 'flex-end', marginBottom: 6 }}>
              <Button kind="link" small title="Stops this session if it runs, and carries its conversation on, on an EC2 instance"
                onClick={() => setContinuing({ sessionId: selectedDetail.session_id, task: '', busy: false, error: null })}>
                Continue on a remote instance…
              </Button>
            </div>
          )}
          {selectedDetail ? (
            <SessionDetailView
              detail={selectedDetail}
              onPermissionResponse={handlePermissionResponse}
              onRestart={() => handleRestart(selectedDetail.session_id)}
              onEditRestart={() => handleEditAndRestart(selectedDetail.session_id)}
              onChangeRunning={() => handleChangeRunning(selectedDetail.session_id)}
              onInstructed={() => { setScheduleKey((n) => n + 1); loadDetail(selectedDetail.session_id); }}
              restarting={restarting === selectedDetail.session_id}
            />
          ) : (
            <div style={styles.emptyInner}>
              <div style={styles.emptyIcon} aria-hidden="true">
                <svg width="22" height="22" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
                  <rect x="1.5" y="1.5" width="5.5" height="5.5" rx="1.2" /><rect x="9" y="1.5" width="5.5" height="5.5" rx="1.2" />
                  <rect x="1.5" y="9" width="5.5" height="5.5" rx="1.2" /><rect x="9" y="9" width="5.5" height="5.5" rx="1.2" />
                </svg>
              </div>
              <div style={{ fontSize: 15, fontWeight: 650 }}>Select a session to view details</div>
              <div style={{ ...s.muted, maxWidth: 320 }}>Its profiles, policies, requests and budget show here.</div>
              <div style={{ fontSize: 12, color: colors.faint, marginTop: 6 }}>
                From a terminal: <code style={styles.cliHint}>cactus start ~/my-project</code>
              </div>
            </div>
          )}
        </div>
      </div>

      </>}

      {timelineOf && (
        <Modal title={`Timeline · ${baseName(timelineOf.workspace)}`} onClose={() => setTimelineOf(null)} width={1100}>
          <SessionTimeline sessionId={timelineOf.session_id} />
        </Modal>
      )}

      {removing && (
        <RemoveDialog title={`Remove ${baseName(removing.workspace)} from Recent?`} offerAnalysis
          intro={<>
            It leaves Recent until this workspace runs again with the same permissions
            {(removing.runs ?? 1) > 1 ? <>, with the {(removing.runs ?? 1) - 1} earlier run{(removing.runs ?? 1) > 2 ? 's' : ''} it stands for (the same choices apply to them)</> : ''}.
            Nothing else changes unless you tick below.
          </>}
          onConfirm={(removal) => handleHide(removing, removal)} onClose={() => setRemoving(null)} />
      )}

      {confirmRestart && (
        <Modal title="Create the workspace directory?" onClose={() => setConfirmRestart(null)} width={520}>
          <p style={{ fontSize: 14, marginBottom: 8 }}>
            <code style={{ ...s.mono, wordBreak: 'break-all' }}>{confirmRestart.workspace}</code> does not exist any more.
          </p>
          <p style={{ ...s.muted, marginBottom: 16 }}>
            It will be created empty, and the session starts on it with the same options.
          </p>
          <div style={{ ...s.row, justifyContent: 'flex-end' }}>
            <Button onClick={() => setConfirmRestart(null)} disabled={restarting !== null}>Cancel</Button>
            <Button kind="primary" onClick={() => handleRestart(confirmRestart.sessionId, true)} disabled={restarting !== null}>
              {restarting ? 'Starting…' : 'Create and start'}
            </Button>
          </div>
        </Modal>
      )}

      {continuing && (
        <Modal title="Continue on a remote instance" onClose={() => setContinuing(null)} width={600}>
          <p style={{ ...s.muted, marginBottom: 8 }}>
            The session stops here if it runs; a remote one starts with its options and files, and the agent resumes
            its conversation with this instruction. You follow it from your mobile device, and bring its work back here.
          </p>
          <textarea style={{ ...s.input, minHeight: 110, resize: 'vertical' }} value={continuing.task} autoFocus
            placeholder="Go on with the task; when the tests pass, sum up what is left in NOTES.md"
            onChange={(e) => setContinuing({ ...continuing, task: e.target.value })} />
          {continuing.error && <div style={{ ...s.error, marginTop: 8 }}>{continuing.error}</div>}
          <div style={{ ...s.row, justifyContent: 'flex-end', marginTop: 12 }}>
            <Button onClick={() => setContinuing(null)} disabled={continuing.busy}>Cancel</Button>
            <Button kind="primary" disabled={continuing.busy || !continuing.task.trim()} onClick={async () => {
              setContinuing({ ...continuing, busy: true, error: null });
              try {
                await api.continueRemote(continuing.sessionId, continuing.task.trim());
                setContinuing(null);
                loadSessions();
                window.location.hash = '#/remote';
              } catch (e) {
                setContinuing({ ...continuing, busy: false, error: e instanceof Error ? e.message : String(e) });
              }
            }}>{continuing.busy ? 'Stopping and starting…' : 'Stop here and continue remotely'}</Button>
          </div>
        </Modal>
      )}

      {changing && (
        <Modal title={`Change AWS access while it runs · ${baseName(changing.workspace)}`} side width={780} onClose={() => setChanging(null)}>
          <NewSessionForm
            where="local"
            initialOptions={changing.options}
            live={{
              sessionId: changing.sessionId,
              onApplied: ({ warnings, changed, denied }) => {
                setChanging(null);
                const denials = denied.length
                  ? ` The pending request${denied.length > 1 ? 's' : ''} of the removed profiles ${denied.length > 1 ? 'were' : 'was'} denied: ${denied.join(', ')}.`
                  : '';
                const said = warnings.join(' ');
                // With no effective change the warnings alone say so ("nothing changes for the session's AWS access").
                const unchanged = said || "nothing changes for the session's AWS access";
                setNote(changed
                  ? `AWS access changed: new credentials are in the container.${denials}${said ? ` ${said}` : ''}`
                  : `${unchanged.charAt(0).toUpperCase()}${unchanged.slice(1)}${/[.!?]$/.test(unchanged) ? '' : '.'}${denials}`);
                loadDetail(changing.sessionId);
                loadSessions();
              },
            }}
            onStarted={() => setChanging(null)}
            onCancel={() => setChanging(null)}
          />
        </Modal>
      )}

      {editingOptions && (
        <Modal title="Modify session options" side width={780} onClose={() => setEditingOptions(null)}>
          <NewSessionForm
            where="local"
            initialOptions={editingOptions.options}
            draft={{ kind: 'local' }}
            onStarted={(id) => {
              loadSessions();
              setSelectedId(id);
              setEditingOptions(null);
            }}
            onCancel={() => { discardDraft('local'); setEditingOptions(null); }}
            onScheduled={(job, local) => { setEditingOptions(null); scheduledNote(job, local); }}
            submitLabel="Start with these options"
          />
        </Modal>
      )}
    </div>
  );
}

/** Where a local session is, as a pill, its tone and a line: the same shape as a remote session's card. */
function stateOf(session: SessionSummary): { tone: Tone; live?: boolean; line: string } {
  switch (session.status) {
    case 'running': return { tone: 'success', live: true, line: 'The agent works in its container.' };
    case 'starting': return { tone: 'info', live: true, line: 'The container is starting.' };
    case 'stopping': return { tone: 'info', live: true, line: 'The session is stopping.' };
    case 'error': return { tone: 'danger', line: session.error || 'The session failed.' };
    default: return { tone: 'neutral', line: 'Ended: its records stay on this computer, for its timeline and Analysis.' };
  }
}

/** The report of a session, its scan and its alerts: Analysis, as a remote session's card opens it. */
function openAnalysis(sessionId: string) {
  window.location.hash = `#/reports/${sessionId}`;
}

function SessionCard({
  session,
  selected,
  onSelect,
  onStop,
  onTimeline,
  onRestart,
  onEditRestart,
  onHide,
  onChangeRunning,
  restarting,
}: {
  session: SessionSummary;
  selected: boolean;
  onSelect: () => void;
  onStop: () => void;
  onTimeline: () => void;
  onRestart?: () => void;
  onEditRestart?: () => void;
  /** A running session this server runs: its AWS access changed while it runs. */
  onChangeRunning?: () => void;
  /** A finished one: out of Recent, its records kept. */
  onHide?: () => void;
  restarting?: boolean;
}) {
  const isActive = session.status === 'running' || session.status === 'starting';
  const state = stateOf(session);
  // Reopen editor: asked of the session's own process, which opens the window within seconds.
  const [reopening, setReopening] = useState(false);
  const [reopenError, setReopenError] = useState<string | null>(null);
  const reopenEditor = () => {
    setReopening(true);
    setReopenError(null);
    api.reopenEditor(session.session_id)
      .catch((e) => setReopenError(e instanceof Error ? e.message : String(e)))
      .finally(() => setTimeout(() => setReopening(false), 4000));
  };
  // The card selects the session; its buttons act without selecting it.
  const act = (what: () => void) => (e: React.MouseEvent) => { e.stopPropagation(); what(); };
  return (
    <div
      data-testid="session-card"
      className="lift"
      onClick={onSelect}
      style={{ ...s.card, cursor: 'pointer', padding: '12px 14px', marginBottom: 10, borderColor: selected ? colors.primary : colors.border,
        borderLeft: `3px solid ${toneColor(state.tone)}`, boxShadow: selected ? `0 0 0 3px ${colors.primaryRing}` : colors.shadow }}
    >
      <div style={{ ...s.row, flexWrap: 'wrap', gap: 6 }}>
        <strong style={{ fontSize: 15 }}>{baseName(session.workspace)}</strong>
        <Pill tone={state.tone} live={state.live}>{session.status}</Pill>
        {session.has_pending_permissions && (
          // To the Permissions page, where it is answered; the card itself is not selected.
          <a href="#/permissions/requests" onClick={(e) => e.stopPropagation()} title="Answer it on the Permissions page" style={{ textDecoration: 'none' }}>
            <Pill tone="warning">permission request</Pill>
          </a>
        )}
        <GuardRaisedBadge guardRaised={session.guard_raised} />
      </div>
      <div style={{ ...s.hint, marginTop: 4, ...(session.status === 'error' ? { color: colors.danger } : {}) }}>{state.line}</div>
      {reopenError && <div style={{ ...s.hint, marginTop: 4, color: colors.danger }}>Reopen editor: {reopenError}</div>}
      <PermissionChips permissions={session.permissions} />
      <div style={{ fontSize: 12, color: colors.faint, marginTop: 6 }}>
        {agentsAndEditor(session.agents, session.ide) && <>{agentsAndEditor(session.agents, session.ide)} · </>}
        {session.session_id}{session.start_time ? ` · started ${formatDate(session.start_time)}` : ''}
      </div>
      <div style={{ ...s.row, flexWrap: 'wrap', justifyContent: 'flex-end', gap: 8, marginTop: 10, paddingTop: 10,
        borderTop: `1px solid ${colors.border}` }}>
        {!isActive && session.status !== 'stopping' && onHide && (
          <Button kind="link" small onClick={act(onHide)} style={{ marginRight: 'auto' }}
            title="Removes it from this list until this workspace runs again with the same permissions; asks whether Analysis and its records on disk go too">
            Remove from Recent
          </Button>
        )}
        <Button kind="outline" small onClick={act(onTimeline)}
          title="The chat, the AWS calls, the requests and the refusals on one time axis">Timeline</Button>
        <Button kind="outline" small onClick={act(() => openAnalysis(session.session_id))}
          title="Its report, a scan of its CloudTrail events, its alerts">Analysis</Button>
        {session.status === 'running' && session.launch_ide !== false && (
          <Button kind="outline" small onClick={act(reopenEditor)} disabled={reopening}
            title="The editor window again on the same container, after it was closed: closing it does not stop the session">
            {reopening ? 'Opening…' : 'Reopen editor'}
          </Button>
        )}
        {session.status === 'running' && onChangeRunning && session.permissions.length > 0 && (
          <Button small title="Change AWS access while it runs: profiles, credentials, policies, guards" aria-label="Change AWS access while it runs"
            onClick={act(onChangeRunning)} style={styles.iconButton}>
            <IconGear />
          </Button>
        )}
        {isActive && <Button small kind="danger" onClick={act(onStop)}>Stop</Button>}
        {!isActive && session.status !== 'stopping' && onRestart && (
          <>
            <Button small kind="primary" disabled={restarting} title="Start a new session on this workspace with the same options" onClick={act(onRestart)}>
              {restarting ? 'Starting…' : <><IconPlay />Start again</>}
            </Button>
            {onEditRestart && (
              <Button small title="Modify options and start" aria-label="Modify options and start" onClick={act(onEditRestart)} style={styles.iconButton}>
                <IconGear />
              </Button>
            )}
          </>
        )}
      </div>
    </div>
  );
}

function SessionDetailView({
  detail,
  onPermissionResponse,
  onRestart,
  onEditRestart,
  onChangeRunning,
  onInstructed,
  restarting,
}: {
  detail: SessionDetail;
  onPermissionResponse: (sessionId: string, requestId: string, action: PermissionAction, edited?: PermissionStatement[]) => Promise<void>;
  onRestart: () => void;
  onEditRestart: () => void;
  onChangeRunning: () => void;
  onInstructed: () => void;
  restarting: boolean;
}) {
  const finished = detail.status === 'stopped' || detail.status === 'error';
  const [timeline, setTimeline] = useState(false);
  // An instruction to the running session's agent, now or at a time (its process gives it, as after a usage limit).
  const [instructing, setInstructing] = useState(false);
  const [sending, setSending] = useState(false);
  const [instructError, setInstructError] = useState<string | null>(null);
  const [instructNote, setInstructNote] = useState<string | null>(null);
  const instruct = async (at: string | null, message: string) => {
    setSending(true);
    setInstructError(null);
    try {
      const outcome = await api.resumeSession(detail.session_id, at ? 'schedule' : 'now', at, message);
      setInstructNote(at ? `The instruction goes at ${outcome.local ?? shortTime(at)}.` : 'Sent: the agent gets it in a few seconds.');
      setInstructing(false);
      onInstructed();
    } catch (e) {
      setInstructError(e instanceof Error ? e.message : String(e));
    } finally {
      setSending(false);
    }
  };
  return (
    <div>
      <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 12 }}>
        <h3 style={{ ...s.h3, margin: 0 }}>{baseName(detail.workspace)}</h3>
        <div style={s.row}>
          {detail.status === 'running' && (
            <Button small kind="outline" onClick={() => { setInstructNote(null); setInstructing(true); }}
              title="An instruction to the agent, in its latest conversation: now or at a time">
              Instruction…
            </Button>
          )}
          {detail.status === 'running' && detail.profiles.length > 0 && !detail.credentials_revoked && (
            <Button small kind="outline" onClick={onChangeRunning}
              title="Profiles, credentials, session policies, ceiling, region and guards, applied at once; the container keeps running">
              AWS access…
            </Button>
          )}
          <Button small kind="outline" onClick={() => setTimeline(true)} title="The chat, the AWS calls, the requests and the refusals on one time axis">
            Timeline
          </Button>
          <Button small kind="outline" onClick={() => openAnalysis(detail.session_id)} title="Its report, a scan of its CloudTrail events, its alerts">
            Analysis
          </Button>
          {finished && detail.workspace && (
            <>
              <Button kind="primary" small disabled={restarting} onClick={onRestart} title="Start a new session on this workspace with the same options">
                {restarting ? 'Starting…' : <><IconPlay />Start again</>}
              </Button>
              <Button small onClick={onEditRestart} title="Modify options and start" aria-label="Modify options and start" style={styles.iconButton}>
                <IconGear />
              </Button>
            </>
          )}
        </div>
      </div>
      {instructNote && <div role="status" style={{ ...s.muted, color: colors.info, marginBottom: 8 }}>{instructNote}</div>}
      {instructing && (
        <WhenPicker title={`Instruction · ${baseName(detail.workspace)}`} withTask
          taskPlaceholder="Run the tests again and fix what fails (empty: resume.message)"
          confirmLabel={(when) => (when === 'now' ? 'Send now' : `Send ${when}`)} busy={sending} error={instructError}
          onConfirm={(choice) => void instruct(choice.at, choice.task)} onClose={() => setInstructing(false)} />
      )}
      {timeline && (
        <Modal title={`Timeline · ${baseName(detail.workspace)}`} onClose={() => setTimeline(false)} width={1100}>
          <SessionTimeline sessionId={detail.session_id} />
        </Modal>
      )}
      <table style={{ fontSize: 13, borderCollapse: 'collapse' }}>
        <tbody>
          <Row label="Session">{detail.session_id}</Row>
          <Row label="Workspace"><span style={s.mono}>{detail.workspace}</span></Row>
          <Row label="Status">
            <span style={{ color: STATUS_COLORS[detail.status] }}>{detail.status}</span>
          </Row>
          {agentsAndEditor(detail.agents, detail.ide) && <Row label="Agent">{agentsAndEditor(detail.agents, detail.ide)}</Row>}
          {detail.attach === 'dev-container' && (
            <Row label="Attached with">
              Dev Containers: its SSH agent and credential forwarding reach the container (<a href="#/docs/agents-and-editors#with-dev-containers">why</a>)
            </Row>
          )}
          <Row label="Permissions"><PermissionChips permissions={detail.permissions} /></Row>
          {detail.granted_permissions.length > 0 && (
            <Row label="Granted">
              <a href="#/permissions">{detail.granted_permissions.length} additional permission(s)</a>
            </Row>
          )}
          {detail.credentials_revoked && (
            <Row label="AWS"><span style={{ color: colors.danger }}>credentials revoked (container still running)</span></Row>
          )}
          {detail.budget && <BudgetRows budget={detail.budget} />}
          {detail.resume && detail.resume.status !== 'idle' ? (
            <Row label="Usage limit"><ResumeRow sessionId={detail.session_id} resume={detail.resume} running={!finished} /></Row>
          ) : !finished && (detail.agents?.length ?? 0) === 0 && (detail.ide === 'cursor' || detail.ide === 'kiro') && (
            // Nothing tells cactus the editor's own AI reached its limit; its CLI, used in the container, can be resumed.
            <Row label="Its CLI"><ResumeRow sessionId={detail.session_id} resume={{ status: 'idle' }} running /></Row>
          )}
          {detail.error && <Row label="Error"><span style={{ color: colors.danger }}>{detail.error}</span></Row>}
          {detail.start_time && <Row label="Started">{formatDate(detail.start_time)}</Row>}
          {detail.end_time && <Row label="Ended">{formatDate(detail.end_time)}</Row>}
        </tbody>
      </table>

      {finished && detail.start_options && (
        <div style={{ marginTop: 10 }}>
          <div style={s.label}>Started with (what Start again runs)</div>
          <pre style={s.pre}>
            {cliCommand(detail.start_options)}
          </pre>
        </div>
      )}

      {detail.profiles.length > 0 && (
        <>
          <h4 style={s.h4}>Profiles</h4>
          {detail.profiles.map((p) => {
            const cred = detail.credentials[p.name];
            return (
              <div key={p.name} style={{ backgroundColor: colors.bg, borderRadius: 6, padding: '8px 10px', marginBottom: 6, fontSize: 13 }}>
                <div style={{ ...s.row, justifyContent: 'space-between' }}>
                  <strong>{p.name}</strong>
                  {cred && (
                    <span style={{ color: cred.status === 'active' ? colors.success : colors.danger }}>
                      {cred.status}
                      {cred.expires_in_seconds != null && ` · ${Math.floor(cred.expires_in_seconds / 60)} min left`}
                    </span>
                  )}
                </div>
                <div style={{ ...s.muted, ...s.mono }}>
                  {p.account_id} · {p.region}
                </div>
                {p.role_arn ? (
                  <div style={{ ...s.muted, ...s.mono, wordBreak: 'break-all' }} title="The role the session assumes in this account, from your own session">
                    role {p.role_arn}
                  </div>
                ) : p.caller_arn && (
                  <div style={{ ...s.muted, ...s.mono, wordBreak: 'break-all' }} title="Your own session in this account: the credentials are scoped down from it">
                    scoped from {p.caller_arn}
                  </div>
                )}
              </div>
            );
          })}
        </>
      )}

      {detail.pending_permissions.length > 0 && (
        <>
          <h4 style={s.h4}>⚠️ Pending permission requests</h4>
          {detail.pending_permissions.map((req) => (
            <PermissionRequestCard key={req.id} request={req} onRespond={(action, edited) => onPermissionResponse(detail.session_id, req.id, action, edited)} />
          ))}
        </>
      )}

      {detail.guard_raised && Object.keys(detail.guard_raised).length > 0 && (
        <>
          <h4 style={s.h4}>⚠️ Escalation guard raised to medium</h4>
          <p style={{ fontSize: 13 }}>
            These profiles could escalate their own privileges (your own permissions and the session policy both allow the
            actions below), so the session denies <code>iam:PassRole</code>, role creation and IAM policy rewrites
            on them.
          </p>
          <ul style={{ fontSize: 13, marginLeft: 20 }}>
            {Object.entries(detail.guard_raised).map(([profile, actions]) => (
              <li key={profile}><span style={s.mono}>{profile}</span>: {actions.join(', ')}</li>
            ))}
          </ul>
        </>
      )}

      {detail.git_findings.length > 0 && (
        <>
          <h4 style={s.h4}>Changed files that run outside the container</h4>
          <ul style={{ fontSize: 13, marginLeft: 20 }}>
            {detail.git_findings.map((f, i) => (
              <li key={i} style={s.mono}>{f}</li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

const RESUME_STATES: Record<ResumeState['status'], [string, Tone]> = {
  idle: ['', 'neutral'], waiting: ['waiting for you', 'warning'], scheduled: ['resume set', 'info'],
  resuming: ['resuming', 'info'], resumed: ['resumed', 'success'], failed: ['resume failed', 'danger'],
  cancelled: ['cancelled', 'neutral'],
};

/** The agent's usage limit in a running session, and its resume: set it, move it, cancel it (src/limits.py). */
function ResumeRow({ sessionId, resume, running }: { sessionId: string; resume: ResumeState; running: boolean }) {
  const [picking, setPicking] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [label, tone] = RESUME_STATES[resume.status] ?? [resume.status, 'neutral'];
  const resets = resume.limit?.resets_at;
  const send = async (action: 'schedule' | 'now' | 'cancel', at?: string | null) => {
    setError(null);
    try {
      const outcome = await api.resumeSession(sessionId, action, at);
      setNote(action === 'cancel' ? 'Cancelling…' : action === 'now' ? 'Resuming now…' : `Resumes at ${outcome.local}.`);
      setPicking(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };
  return (
    <div>
      {resume.status === 'idle' && (
        <div style={s.muted}>Using its CLI in the container's terminal at its usage limit? Resume its latest conversation at a time.</div>
      )}
      <div style={{ ...s.row, flexWrap: 'wrap', gap: 6 }}>
        {label && <Pill tone={tone}>{label}</Pill>}
        {resume.limit && <span>{resume.limit.kind} limit{resets ? `, resets ${shortTime(resets)}` : ''}</span>}
        {resume.status === 'scheduled' && resume.at && <span>· resumes at <b>{shortTime(resume.at)}</b> ({resume.by})</span>}
      </div>
      {resume.detail && <div style={s.muted}>{resume.detail}</div>}
      {note && <div style={{ ...s.muted, color: colors.info }}>{note}</div>}
      {error && <div style={{ ...s.muted, color: colors.danger }}>{error}</div>}
      {running && (
        <div style={{ ...s.row, flexWrap: 'wrap', gap: 6, marginTop: 6 }}>
          {resume.status === 'waiting' && resets && (
            <Button small kind="primary" onClick={() => void send('schedule')}>Resume when it resets</Button>
          )}
          <Button small onClick={() => setPicking(true)}>{resume.status === 'scheduled' ? 'Move…' : 'Resume at…'}</Button>
          {resume.status === 'scheduled' && <Button small kind="danger" onClick={() => void send('cancel')}>Cancel resume</Button>}
        </div>
      )}
      {picking && (
        <WhenPicker title="Resume the agent" suggested={resets ? new Date(new Date(resets).getTime() + 120000).toISOString() : null}
          suggestedLabel="When the limit resets" confirmLabel={(when) => `Resume ${when}`} error={error}
          onConfirm={(choice) => void send(choice.at === null ? 'now' : 'schedule', choice.at)} onClose={() => setPicking(false)} />
      )}
    </div>
  );
}

/** The yellow triangle: the escalation guard was raised to medium at start because the permissions were broad. */
/** The session's budget and what it used so far (budget.json, counted every minute). */
function BudgetRows({ budget }: { budget: BudgetUsage }) {
  const tokens = budget.agent_tokens;
  const aws = budget.aws_usd;
  const over = (when: string | null) => when ? <span style={{ color: colors.danger }}> — over budget since {formatDate(when)}</span> : null;
  return (
    <>
      {tokens.budget != null && (
        <Row label="Tokens">
          {tokens.used.toLocaleString()} of {tokens.budget.toLocaleString()}
          <span style={s.muted}> (cache reads, not counted: {tokens.cache_read.toLocaleString()})</span>
          {over(budget.exceeded.agent_tokens)}
        </Row>
      )}
      {aws.budget != null && (
        <Row label="AWS spend">
          {aws.checked
            ? <>~${aws.estimate.toFixed(2)} of ${aws.budget.toFixed(2)}
                <span style={s.muted}> (approximate, from CloudTrail; running now ~${aws.hourly.toFixed(2)}/h, {aws.windows} window(s) reviewed)</span>
                {over(budget.exceeded.aws_usd)}
                {aws.priced_by_host && aws.priced_by_host.resources.length > 0 && (
                  <div style={s.muted}>
                    Priced from the AWS Price List: ~${aws.priced_by_host.usd.toFixed(2)} ({aws.priced_by_host.resources.map((r) => `${r.what}${r.until ? ', ended' : ''}`).join('; ')})
                  </div>
                )}</>
            : <span style={s.muted}>${aws.budget.toFixed(2)} budget, not checked (live monitoring is off)</span>}
        </Row>
      )}
      {budget.actions.map((action, i) => <Row key={i} label="Budget"><span style={{ color: colors.danger }}>{action}</span></Row>)}
    </>
  );
}

function GuardRaisedBadge({ guardRaised }: { guardRaised?: Record<string, string[]> }) {
  const profiles = Object.keys(guardRaised || {});
  if (profiles.length === 0) return null;
  const title = `Escalation guard raised to medium on ${profiles.join(', ')}: their effective permissions allow `
    + `${Array.from(new Set(Object.values(guardRaised || {}).flat())).join(', ')}. `
    + 'iam:PassRole, role creation and IAM policy rewrites are denied in this session.';
  return <Pill tone="warning" title={title}>guard: medium</Pill>;
}

/** profile=Policy per profile, as the session was started; nothing means no AWS access. */
function PermissionChips({ permissions }: { permissions: string[] }) {
  const chip: React.CSSProperties = { ...s.mono, padding: '2px 8px', borderRadius: 6, border: `1px solid ${colors.border}`, backgroundColor: colors.surfaceRaised };
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 10 }}>
      {permissions.length === 0 ? (
        <span style={{ ...chip, color: colors.muted }}>no AWS access</span>
      ) : (
        permissions.map((p) => {
          const at = p.indexOf('=');
          const [profile, policy] = at < 0 ? [p, ''] : [p.slice(0, at), p.slice(at + 1)];
          return (
            <span key={p} style={chip} title={p}>
              <b>{profile}</b>{policy ? ` = ${policy.replace(/\+/g, ' + ')}` : ''}
            </span>
          );
        })
      )}
    </div>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <tr>
      <td style={{ color: colors.muted, paddingRight: 12, paddingBottom: 4, verticalAlign: 'top', whiteSpace: 'nowrap' }}>{label}</td>
      <td style={{ paddingBottom: 4, wordBreak: 'break-all' }}>{children}</td>
    </tr>
  );
}

const styles: Record<string, React.CSSProperties> = {
  iconButton: { width: 30, padding: 0 },
  // No session selected: a quiet, dashed panel that says what will show there.
  emptyDetail: { borderStyle: 'dashed', backgroundColor: 'transparent', boxShadow: 'none', display: 'flex', alignItems: 'center', justifyContent: 'center' },
  emptyInner: { display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8, padding: 24, textAlign: 'center' },
  emptyIcon: { width: 48, height: 48, borderRadius: 14, backgroundColor: colors.primaryBg, color: colors.primary, display: 'flex', alignItems: 'center', justifyContent: 'center', marginBottom: 4 },
  cliHint: { ...s.mono, padding: '2px 6px', borderRadius: 5, backgroundColor: colors.surfaceRaised, color: colors.text },
};
