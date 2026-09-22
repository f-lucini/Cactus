/**
 * Permissions page: view and respond to pending permission requests across all sessions.
 */

import { useCallback, useEffect, useState } from 'react';
import * as api from '../api';
import { useWebSocket } from '../hooks';
import type { PermissionAction, PermissionRequestInfo, PermissionStatement, SessionDetail, WSEvent } from '../types';
import { Button, colors, formatDate, s } from '../ui';
import { PermissionRequestCard } from '../components/PermissionRequestCard';

interface PendingPermission {
  sessionId: string;
  workspace: string;
  request: PermissionRequestInfo;
}

export function PermissionsPage() {
  const [pending, setPending] = useState<PendingPermission[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [responding, setResponding] = useState<string | null>(null);

  const loadPending = useCallback(async () => {
    try {
      const sessions = await api.getSessions();
      const activeSessions = sessions.filter(
        (s) => s.status === 'running' || s.status === 'starting'
      );

      const allPending: PendingPermission[] = [];

      for (const session of activeSessions) {
        if (session.has_pending_permissions) {
          try {
            const detail: SessionDetail = await api.getSession(session.session_id);
            for (const req of detail.pending_permissions) {
              allPending.push({
                sessionId: session.session_id,
                workspace: session.workspace || 'Unknown',
                request: req,
              });
            }
          } catch {
            // Skip sessions we can't fetch
          }
        }
      }

      setPending(allPending);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load permissions');
    } finally {
      setLoading(false);
    }
  }, []);

  // Handle WebSocket events
  const handleEvent = useCallback(
    (event: WSEvent) => {
      if (event.type === 'permission_request' || event.type === 'permission_responded' || event.type === 'session_stopped') {
        loadPending();
      }
    },
    [loadPending]
  );

  useWebSocket({ onEvent: handleEvent });

  useEffect(() => {
    loadPending();
    const interval = setInterval(loadPending, 5000);
    return () => clearInterval(interval);
  }, [loadPending]);

  const handleResponse = async (
    sessionId: string,
    requestId: string,
    action: PermissionAction,
    edited?: PermissionStatement[]
  ) => {
    setResponding(`${sessionId}-${requestId}`);
    try {
      await api.respondToPermission(sessionId, requestId, action, edited);
      // Remove from local state immediately for responsiveness
      setPending((prev) =>
        prev.filter((p) => !(p.sessionId === sessionId && p.request.id === requestId))
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to respond to permission');
    } finally {
      setResponding(null);
    }
  };

  const baseName = (path: string) => path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || 'Unknown';

  return (
    <div>
      <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 16 }}>
        <h2 style={s.h2}>Pending Permissions</h2>
        <Button onClick={loadPending} disabled={loading}>
          {loading ? 'Loading…' : '↻ Refresh'}
        </Button>
      </div>

      {error && <div style={s.error}>{error}</div>}

      {loading ? (
        <div style={s.empty}>Loading pending permissions…</div>
      ) : pending.length === 0 ? (
        <div style={{ ...s.card, ...s.empty }}>
          <div style={{ fontSize: 48, marginBottom: 16 }}>✓</div>
          <div style={{ fontSize: 16, fontWeight: 500, color: colors.text }}>No pending permissions</div>
          <div style={{ ...s.muted, marginTop: 8 }}>
            When a session requests additional AWS permissions, they will appear here.
          </div>
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          {pending.map((p) => (
            <div key={`${p.sessionId}-${p.request.id}`} style={s.card}>
              <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 12, paddingBottom: 12, borderBottom: `1px solid ${colors.border}` }}>
                <div>
                  <div style={{ fontWeight: 600, fontSize: 15 }}>
                    {baseName(p.workspace)}
                  </div>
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
                disabled={responding === `${p.sessionId}-${p.request.id}`}
              />
            </div>
          ))}
        </div>
      )}

      <div style={{ marginTop: 24, padding: 16, backgroundColor: colors.bg, borderRadius: 8 }}>
        <h4 style={{ ...s.h4, marginTop: 0 }}>About Permission Requests</h4>
        <p style={{ ...s.muted, margin: 0 }}>
          When Claude needs AWS permissions beyond what the session policy allows, it can request them via <code style={s.mono}>cactus-perm</code>.
          You can approve the request for the current session only, approve it permanently for the workspace (saved across sessions),
          edit the requested statements before approving, or deny the request.
        </p>
      </div>
    </div>
  );
}
