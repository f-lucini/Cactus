/**
 * Permissions page: the requests waiting for an answer across all sessions,
 * then what each running session has been granted on top of its policies.
 *
 * A granted permission can be taken back (the trash icon), all of them at once,
 * or the session's AWS credentials revoked altogether while its container keeps
 * running. Each of those scopes the credentials down again without them (or
 * deletes the credential files). Scoped credentials cannot be revoked: a copy
 * issued before stays valid until it expires (30 minutes at most).
 */

import { useCallback, useEffect, useState, type CSSProperties } from 'react';
import * as api from '../api';
import { useWebSocket } from '../hooks';
import type { GrantInfo, PermissionAction, PermissionRequestInfo, PermissionStatement, SessionDetail, WSEvent } from '../types';
import { Button, PageHeader, PageTabs, baseName, colors, describeStatement, formatDate, s, useHashTab } from '../ui';
import { ContextBar } from '../components/ContextBar';
import { ConfigureTab } from '../components/ConfigSections';
import { useConfig } from '../configStore';
import { permissionsBar } from '../bars';
import { PermissionRequestCard } from '../components/PermissionRequestCard';

interface PendingPermission {
  sessionId: string;
  workspace: string;
  request: PermissionRequestInfo;
}

const REFRESH_EVENTS = new Set([
  'permission_request', 'permission_responded', 'session_started', 'session_stopped',
  'permissions_removed', 'credentials_revoked', 'credentials_renewed', 'permission_analysis',
]);

export function PermissionsPage() {
  const tab = useHashTab(['requests', 'configure'] as const);
  const store = useConfig();
  const [pending, setPending] = useState<PendingPermission[]>([]);
  const [running, setRunning] = useState<SessionDetail[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const sessions = await api.getSessions();
      const details = await Promise.all(
        sessions
          .filter((x) => x.status === 'running')
          .map((x) => api.getSession(x.session_id).catch(() => null)),
      );
      const live = details.filter((d): d is SessionDetail => d !== null);
      setRunning(live);
      setPending(live.flatMap((d) => d.pending_permissions.map((request) => ({
        sessionId: d.session_id,
        workspace: d.workspace || 'Unknown',
        request,
      }))));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load permissions');
    } finally {
      setLoading(false);
    }
  }, []);

  const handleEvent = useCallback((event: WSEvent) => {
    if (REFRESH_EVENTS.has(event.type)) void load();
  }, [load]);

  useWebSocket({ onEvent: handleEvent });

  useEffect(() => {
    void load();
    const interval = setInterval(() => void load(), 5000);
    return () => clearInterval(interval);
  }, [load]);

  const handleResponse = async (sessionId: string, requestId: string, action: PermissionAction, edited?: PermissionStatement[]) => {
    setBusy(`${sessionId}-${requestId}`);
    try {
      await api.respondToPermission(sessionId, requestId, action, edited);
      setPending((prev) => prev.filter((p) => !(p.sessionId === sessionId && p.request.id === requestId)));
      void load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to respond to permission');
    } finally {
      setBusy(null);
    }
  };

  /** Run a removal or a revocation; its warnings (a revocation AWS refused) are shown, never dropped. */
  const revoke = async (key: string, question: string, what: () => Promise<{ warnings: string[] }>) => {
    if (!window.confirm(question)) return;
    setBusy(key);
    setError(null);
    setWarnings([]);
    try {
      const result = await what();
      setWarnings(result.warnings);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'The change could not be applied');
    } finally {
      setBusy(null);
    }
  };

  return (
    <div>
      <PageHeader title="Permissions" subtitle="What the agents asked for, and what each session holds now.">
        <Button onClick={() => void load()} disabled={loading}>{loading ? 'Loading…' : '↻ Refresh'}</Button>
      </PageHeader>

      {store.config && <ContextBar page="permissions" label="Permission settings" items={permissionsBar(store.config)} />}
      <PageTabs page="permissions" label="Permissions views" current={tab}
        tabs={[{ id: 'requests', label: 'Requests', count: pending.length }, { id: 'configure', label: 'Configure' }]} />

      {tab === 'configure' ? <ConfigureTab sections={['policies', 'requests']} /> : <>

      {error && <div style={s.error}>{error}</div>}
      {warnings.length > 0 && (
        <div style={{ ...s.error, backgroundColor: colors.warningBg, color: colors.warning }}>
          {warnings.join('\n')}
        </div>
      )}

      <div style={{ ...s.row, justifyContent: 'space-between', alignItems: 'baseline' }}>
        <h3 style={s.h3}>Pending requests</h3>
        <a href="#/docs/permission-requests" style={{ fontSize: 12, color: colors.primary }}>Guide →</a>
      </div>
      {loading ? (
        <div style={s.empty}>Loading…</div>
      ) : pending.length === 0 ? (
        <div style={{ ...s.card, ...s.empty, padding: 20 }}>
          <div style={{ fontSize: 15, fontWeight: 500, color: colors.text }}>✓ No pending requests</div>
          <div style={{ ...s.muted, marginTop: 6 }}>When a session asks for more AWS permissions with <code style={s.mono}>cactus-perm</code>, the request appears here.</div>
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          {pending.map((p) => (
            <div key={`${p.sessionId}-${p.request.id}`} style={s.card}>
              <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 12, paddingBottom: 12, borderBottom: `1px solid ${colors.border}` }}>
                <div>
                  <div style={{ fontWeight: 600, fontSize: 15 }}>{baseName(p.workspace)}</div>
                  <div style={{ ...s.muted, fontSize: 12 }}>
                    Session: {p.sessionId}
                    {p.request.received_at && ` · Received: ${formatDate(p.request.received_at)}`}
                  </div>
                </div>
                <span style={s.badge}>⚠️ Awaiting response</span>
              </div>
              <PermissionRequestCard
                request={p.request}
                onRespond={(action, edited) => handleResponse(p.sessionId, p.request.id, action, edited)}
                disabled={busy === `${p.sessionId}-${p.request.id}`}
              />
            </div>
          ))}
        </div>
      )}

      <h3 style={{ ...s.h3, marginTop: 24 }}>Granted to running sessions</h3>
      {!loading && running.length === 0 && <div style={{ ...s.card, ...s.empty, padding: 20 }}>No running sessions.</div>}
      {running.map((d) => (
        <GrantedList
          key={d.session_id}
          detail={d}
          busy={busy}
          onRemove={(grant) => revoke(
            `${d.session_id}:${grant.id}`,
            `Take back permission ${grant.id} (${grant.profile}) from ${baseName(d.workspace)}?\n\n`
              + 'The credentials are scoped down again without it. Copies issued before stay valid until they expire (30 minutes at most).'
              + (grant.scope === 'workspace' ? '\nIt is also removed from the workspace, so later sessions do not get it.' : ''),
            () => api.removeGrant(d.session_id, grant.id),
          )}
          onRemoveAll={() => revoke(
            `${d.session_id}:all`,
            `Take back every additional permission from ${baseName(d.workspace)}?\n\n`
              + 'The session keeps only the policies it was started with; saved workspace grants are removed too. '
              + 'Credentials issued before stay valid until they expire (30 minutes at most).',
            () => api.removeAllGrants(d.session_id),
          )}
          onRevoke={() => revoke(
            `${d.session_id}:revoke`,
            `Revoke all AWS credentials of ${baseName(d.workspace)}?\n\n`
              + 'The container and the editor keep running, but with no AWS access: renewal stops, the credential files '
              + 'are deleted and further requests are refused. Credentials already issued stay valid until they expire (30 minutes at most). '
              + 'Start a new session to get AWS access again.',
            () => api.revokeCredentials(d.session_id),
          )}
        />
      ))}

      <div style={{ marginTop: 24, padding: 16, backgroundColor: colors.bg, borderRadius: 8 }}>
        <h4 style={{ ...s.h4, marginTop: 0 }}>About permission requests</h4>
        <p style={{ ...s.muted, margin: 0 }}>
          When the agent needs AWS permissions beyond the session policy, it asks with <code style={s.mono}>cactus-perm</code>.
          Approve for this session, approve for the workspace (saved for later sessions), edit the statements first, or deny.
          Taking a permission back scopes the credentials down again without it. Scoped credentials cannot be revoked:
          a copy issued before keeps the permission until it expires (30 minutes at most; the credentials are renewed every 15).
        </p>
      </div>
      </>}
    </div>
  );
}

function GrantedList({ detail, busy, onRemove, onRemoveAll, onRevoke }: {
  detail: SessionDetail;
  busy: string | null;
  onRemove: (grant: GrantInfo) => void;
  onRemoveAll: () => void;
  onRevoke: () => void;
}) {
  const grants = detail.granted_permissions;
  // A session started without AWS access has nothing to take back or revoke.
  const disabled = busy !== null || detail.credentials_revoked || detail.profiles.length === 0;
  return (
    <div style={s.card}>
      <div style={{ ...s.row, justifyContent: 'space-between', flexWrap: 'wrap', marginBottom: 10 }}>
        <div style={{ minWidth: 0 }}>
          <div style={{ fontWeight: 600, fontSize: 15 }}>{baseName(detail.workspace)}</div>
          <div style={{ ...s.muted, fontSize: 12 }}>
            {detail.session_id} · {detail.permissions.join(', ') || 'no AWS access'}
          </div>
        </div>
        <div style={s.row}>
          <Button small onClick={onRemoveAll} disabled={disabled || grants.length === 0}
            title="Keep only the policies the session was started with">
            {busy === `${detail.session_id}:all` ? 'Removing…' : 'Remove all additional permissions'}
          </Button>
          <Button small kind="danger" onClick={onRevoke} disabled={disabled}
            title="Revoke every AWS credential of this session; the container keeps running">
            {busy === `${detail.session_id}:revoke` ? 'Revoking…' : 'Revoke AWS session'}
          </Button>
        </div>
      </div>

      {detail.credentials_revoked ? (
        <div style={{ ...s.muted, color: colors.danger }}>AWS credentials revoked: the container is running without AWS access.</div>
      ) : grants.length === 0 ? (
        <div style={s.muted}>Nothing granted beyond the session's policies.</div>
      ) : (
        grants.map((grant) => (
          <div key={grant.id} style={{ ...s.row, alignItems: 'flex-start', padding: '8px 0', borderTop: `1px solid ${colors.border}` }}>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ ...s.row, flexWrap: 'wrap' }}>
                <strong style={{ fontSize: 13 }}>{grant.profile}</strong>
                <span style={{ ...s.badge, ...(grant.scope === 'workspace' ? {} : { backgroundColor: colors.primaryBg, color: colors.primary }) }}>
                  {grant.scope === 'workspace' ? 'saved for this workspace' : 'this session'}
                </span>
                <span style={s.muted}>{grant.id.startsWith('saved-') ? 'from an earlier session' : `request #${grant.id}`}</span>
                {grant.granted_at && <span style={s.muted}>· {formatDate(grant.granted_at)}</span>}
              </div>
              {grant.reason && <div style={{ ...s.muted, marginTop: 2 }}>{grant.reason}</div>}
              <ul style={{ margin: '4px 0 0 18px', padding: 0 }}>
                {grant.statements.map((st, i) => (
                  <li key={i} style={{ ...s.mono, wordBreak: 'break-all' }}>{describeStatement(st)}</li>
                ))}
              </ul>
            </div>
            <button
              type="button"
              onClick={() => onRemove(grant)}
              disabled={disabled}
              title="Take this permission back (earlier copies of the credentials stay valid until they expire)"
              aria-label={`Remove permission ${grant.id}`}
              style={{ ...trashButton, opacity: disabled ? 0.5 : 1, cursor: disabled ? 'not-allowed' : 'pointer' }}
            >
              <IconTrash />
            </button>
          </div>
        ))
      )}
    </div>
  );
}

const trashButton: CSSProperties = {
  display: 'flex', alignItems: 'center', justifyContent: 'center', width: 30, height: 30, flexShrink: 0,
  border: `1px solid ${colors.border}`, borderRadius: 6, backgroundColor: 'transparent', color: colors.danger,
};

function IconTrash() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M2.5 4h11M6 4V2.5h4V4M4 4l.7 9.2a1 1 0 0 0 1 .8h4.6a1 1 0 0 0 1-.8L12 4" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M6.7 7v4.5M9.3 7v4.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}
