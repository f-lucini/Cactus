/**
 * Sessions page: start a session (every CLI option), list sessions, stop
 * them, and answer permission requests.
 */

import React, { useCallback, useEffect, useState, type ReactNode } from 'react';
import * as api from '../api';
import { useWebSocket } from '../hooks';
import type { BudgetUsage, PermissionAction, PermissionStatement, SessionDetail, SessionSummary, StartSessionOptions, WSEvent } from '../types';
import { Button, Modal, baseName, colors, formatDate, s } from '../ui';
import { NewSessionForm } from '../components/NewSessionForm';
import { PermissionRequestCard } from '../components/PermissionRequestCard';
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
  const [showForm, setShowForm] = useState(false);
  const [restarting, setRestarting] = useState<string | null>(null);
  // A finished session whose workspace is gone: asked before it is recreated
  const [confirmRestart, setConfirmRestart] = useState<{ sessionId: string; workspace: string } | null>(null);
  // Edit options before restarting a session
  const [editingOptions, setEditingOptions] = useState<{ sessionId: string; options: Partial<StartSessionOptions> } | null>(null);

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
      const options = detail.start_options || { workspace: detail.workspace || '', permissions: detail.profiles.map((p) => p.name) };
      setEditingOptions({ sessionId, options });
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
      <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 16 }}>
        <h2 style={s.h2}>Sessions</h2>
        <Button kind={showForm ? 'secondary' : 'primary'} onClick={() => setShowForm((v) => !v)}>
          {showForm ? 'Hide form' : '+ New session'}
        </Button>
      </div>

      {showForm && (
        <NewSessionForm
          onStarted={(id) => {
            loadSessions();
            setSelectedId(id);
            setShowForm(false);
          }}
        />
      )}

      {error && <div style={s.error}>{error}</div>}

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
        <div>
          {loading ? (
            <div style={s.empty}>Loading sessions…</div>
          ) : sessions.length === 0 ? (
            <div style={s.empty}>No sessions yet.</div>
          ) : (
            <>
              {active.length > 0 && <h4 style={s.h4}>Active</h4>}
              {active.map((session) => (
                <SessionCard key={session.session_id} session={session} selected={session.session_id === selectedId} onSelect={() => setSelectedId(session.session_id)} onStop={() => handleStop(session.session_id)} />
              ))}
              {past.length > 0 && (
                <h4 style={s.h4} title="The latest run of each workspace + permissions combination, up to 10">
                  Recent <span style={{ ...s.muted, fontWeight: 400 }}>· latest run of each workspace + permissions</span>
                </h4>
              )}
              {past.map((session) => (
                <SessionCard
                  key={session.session_id}
                  session={session}
                  selected={session.session_id === selectedId}
                  onSelect={() => setSelectedId(session.session_id)}
                  onStop={() => handleStop(session.session_id)}
                  onRestart={session.workspace ? () => handleRestart(session.session_id) : undefined}
                  onEditRestart={session.workspace ? () => handleEditAndRestart(session.session_id) : undefined}
                  restarting={restarting === session.session_id}
                />
              ))}
            </>
          )}
        </div>

        <div style={{ ...s.card, minHeight: 300, position: 'sticky', top: 16, alignSelf: 'start' }}>
          {selectedDetail ? (
            <SessionDetailView
              detail={selectedDetail}
              onPermissionResponse={handlePermissionResponse}
              onRestart={() => handleRestart(selectedDetail.session_id)}
              onEditRestart={() => handleEditAndRestart(selectedDetail.session_id)}
              restarting={restarting === selectedDetail.session_id}
            />
          ) : (
            <div style={s.empty}>Select a session to view details</div>
          )}
        </div>
      </div>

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

      {editingOptions && (
        <Modal title="Modify session options" onClose={() => setEditingOptions(null)} width={700}>
          <NewSessionForm
            initialOptions={editingOptions.options}
            onStarted={(id) => {
              loadSessions();
              setSelectedId(id);
              setEditingOptions(null);
            }}
            onCancel={() => setEditingOptions(null)}
            submitLabel="Start with these options"
          />
        </Modal>
      )}
    </div>
  );
}

function SessionCard({
  session,
  selected,
  onSelect,
  onStop,
  onRestart,
  onEditRestart,
  restarting,
}: {
  session: SessionSummary;
  selected: boolean;
  onSelect: () => void;
  onStop: () => void;
  onRestart?: () => void;
  onEditRestart?: () => void;
  restarting?: boolean;
}) {
  const isActive = session.status === 'running' || session.status === 'starting';
  return (
    <div
      data-testid="session-card"
      onClick={onSelect}
      style={{ ...s.card, cursor: 'pointer', borderColor: selected ? colors.primary : colors.border, backgroundColor: selected ? colors.primaryBg : colors.surface, marginBottom: 8 }}
    >
      <div style={{ ...s.row, justifyContent: 'space-between' }}>
        <div style={{ ...s.row, fontWeight: 600 }}>
          <span style={{ width: 8, height: 8, borderRadius: '50%', backgroundColor: STATUS_COLORS[session.status] || colors.muted }} />
          {baseName(session.workspace)}
          <span style={{ ...s.muted, fontWeight: 400 }}>{session.status}</span>
          {session.has_pending_permissions && <span style={s.badge}>⚠️ permission request</span>}
          <GuardRaisedBadge guardRaised={session.guard_raised} />
        </div>
        {isActive && (
          <Button small kind="danger" onClick={(e) => { e.stopPropagation(); onStop(); }}>
            Stop
          </Button>
        )}
        {!isActive && session.status !== 'stopping' && onRestart && (
          <div style={s.row}>
            <Button small kind="primary" disabled={restarting} title="Start a new session on this workspace with the same options" onClick={(e) => { e.stopPropagation(); onRestart(); }}>
              {restarting ? 'Starting…' : '▶ Start again'}
            </Button>
            {onEditRestart && (
              <Button small title="Modify options and start" onClick={(e) => { e.stopPropagation(); onEditRestart(); }} style={{ fontSize: 16, padding: '4px 10px' }}>
                ⚙
              </Button>
            )}
          </div>
        )}
      </div>
      <PermissionChips permissions={session.permissions} />
      <div style={{ ...s.muted, marginTop: 4 }}>
        {formatDate(session.start_time)} · {agentsAndEditor(session.agents, session.ide) && <>{agentsAndEditor(session.agents, session.ide)} · </>}
        {session.session_id}
      </div>
      {session.error && <div style={{ color: colors.danger, fontSize: 12, marginTop: 4 }}>{session.error}</div>}
    </div>
  );
}

function SessionDetailView({
  detail,
  onPermissionResponse,
  onRestart,
  onEditRestart,
  restarting,
}: {
  detail: SessionDetail;
  onPermissionResponse: (sessionId: string, requestId: string, action: PermissionAction, edited?: PermissionStatement[]) => Promise<void>;
  onRestart: () => void;
  onEditRestart: () => void;
  restarting: boolean;
}) {
  const finished = detail.status === 'stopped' || detail.status === 'error';
  return (
    <div>
      <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 12 }}>
        <h3 style={{ ...s.h3, margin: 0 }}>{baseName(detail.workspace)}</h3>
        {finished && detail.workspace && (
          <div style={s.row}>
            <Button kind="primary" small disabled={restarting} onClick={onRestart} title="Start a new session on this workspace with the same options">
              {restarting ? 'Starting…' : '▶ Start again'}
            </Button>
            <Button small onClick={onEditRestart} title="Modify options and start" style={{ fontSize: 16, padding: '4px 10px' }}>
              ⚙
            </Button>
          </div>
        )}
      </div>
      <table style={{ fontSize: 13, borderCollapse: 'collapse' }}>
        <tbody>
          <Row label="Session">{detail.session_id}</Row>
          <Row label="Workspace"><span style={s.mono}>{detail.workspace}</span></Row>
          <Row label="Status">
            <span style={{ color: STATUS_COLORS[detail.status] }}>{detail.status}</span>
          </Row>
          {agentsAndEditor(detail.agents, detail.ide) && <Row label="Agent">{agentsAndEditor(detail.agents, detail.ide)}</Row>}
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
          {detail.error && <Row label="Error"><span style={{ color: colors.danger }}>{detail.error}</span></Row>}
          {detail.start_time && <Row label="Started">{formatDate(detail.start_time)}</Row>}
          {detail.end_time && <Row label="Ended">{formatDate(detail.end_time)}</Row>}
        </tbody>
      </table>

      {finished && detail.workspace && (
        <div style={{ marginTop: 10 }}>
          <div style={s.label}>{detail.start_options ? 'Started with (what Start again runs)' : 'Start again runs (reconstructed: this session predates the options record)'}</div>
          <pre style={s.pre}>
            {cliCommand(detail.start_options || { workspace: detail.workspace, permissions: detail.profiles.map((p) => p.name) })}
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
                  {p.account_id} · {p.region} · {p.role_arn}
                </div>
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
            These profiles could escalate their own privileges (the session policy and the role both allow the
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
          <h4 style={s.h4}>Git findings</h4>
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
  return <span style={s.badge} title={title}>⚠️ guard: medium</span>;
}

/** profile=Policy per profile, as the session was started; nothing means no AWS access. */
function PermissionChips({ permissions }: { permissions: string[] }) {
  const chip: React.CSSProperties = { ...s.mono, padding: '1px 6px', borderRadius: 4, border: `1px solid ${colors.border}`, backgroundColor: colors.bg };
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 4 }}>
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
