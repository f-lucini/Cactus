/**
 * Sessions page - list, start, stop sessions and handle permission requests.
 */

import React, { useCallback, useEffect, useState } from 'react';
import * as api from '../api';
import { useWebSocket, useNotifications } from '../hooks';
import type { SessionSummary, SessionDetail, PermissionRequestInfo, WSEvent } from '../types';

export function SessionsPage() {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<SessionDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showNewSession, setShowNewSession] = useState(false);
  const { showNotification } = useNotifications();

  // Load sessions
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

  // Load session details
  const loadDetail = useCallback(async (sessionId: string) => {
    try {
      const detail = await api.getSession(sessionId);
      setSelectedDetail(detail);
    } catch (e) {
      console.error('Failed to load session detail:', e);
    }
  }, []);

  // Handle WebSocket events
  const handleEvent = useCallback((event: WSEvent) => {
    if (event.type === 'session_started' || event.type === 'session_stopped') {
      loadSessions();
    } else if (event.type === 'permission_request') {
      const request = event.data as unknown as PermissionRequestInfo;
      showNotification(
        `Permission Request #${request.id}`,
        request.reason.slice(0, 100)
      );
      // Reload to show the pending request
      if (selectedId === event.session_id) {
        loadDetail(event.session_id);
      }
      loadSessions();
    } else if (event.type === 'permission_responded') {
      if (selectedId === event.session_id) {
        loadDetail(event.session_id);
      }
      loadSessions();
    }
  }, [loadSessions, loadDetail, selectedId, showNotification]);

  useWebSocket({ onEvent: handleEvent });

  useEffect(() => {
    loadSessions();
    // Refresh every 10 seconds
    const interval = setInterval(loadSessions, 10000);
    return () => clearInterval(interval);
  }, [loadSessions]);

  useEffect(() => {
    if (selectedId) {
      loadDetail(selectedId);
    } else {
      setSelectedDetail(null);
    }
  }, [selectedId, loadDetail]);

  const handleStop = async (sessionId: string) => {
    if (!confirm(`Stop session ${sessionId}?`)) {
      return;
    }
    try {
      await api.stopSession(sessionId);
      loadSessions();
    } catch (e) {
      alert(e instanceof Error ? e.message : 'Failed to stop session');
    }
  };

  const handlePermissionResponse = async (
    sessionId: string,
    requestId: string,
    action: 'approve' | 'deny' | 'always'
  ) => {
    try {
      await api.respondToPermission(sessionId, requestId, action);
      loadDetail(sessionId);
      loadSessions();
    } catch (e) {
      alert(e instanceof Error ? e.message : 'Failed to respond');
    }
  };

  if (loading) {
    return <div style={styles.loading}>Loading sessions...</div>;
  }

  return (
    <div style={styles.container}>
      <div style={styles.header}>
        <h2 style={styles.title}>Sessions</h2>
        <button
          onClick={() => setShowNewSession(true)}
          style={styles.primaryButton}
        >
          + New Session
        </button>
      </div>

      {error && <div style={styles.error}>{error}</div>}

      <div style={styles.grid}>
        <div style={styles.list}>
          {sessions.length === 0 ? (
            <div style={styles.empty}>
              No sessions yet. Click "New Session" to start one.
            </div>
          ) : (
            sessions.map((session) => (
              <SessionCard
                key={session.session_id}
                session={session}
                selected={session.session_id === selectedId}
                onSelect={() => setSelectedId(session.session_id)}
                onStop={() => handleStop(session.session_id)}
              />
            ))
          )}
        </div>

        <div style={styles.detail}>
          {selectedDetail ? (
            <SessionDetailView
              detail={selectedDetail}
              onPermissionResponse={handlePermissionResponse}
            />
          ) : (
            <div style={styles.empty}>
              Select a session to view details
            </div>
          )}
        </div>
      </div>

      {showNewSession && (
        <NewSessionModal
          onClose={() => setShowNewSession(false)}
          onCreated={(sessionId) => {
            setShowNewSession(false);
            loadSessions();
            setSelectedId(sessionId);
          }}
        />
      )}
    </div>
  );
}

function SessionCard({
  session,
  selected,
  onSelect,
  onStop,
}: {
  session: SessionSummary;
  selected: boolean;
  onSelect: () => void;
  onStop: () => void;
}) {
  const workspaceName = session.workspace?.split('/').pop() || 'Unknown';
  const isActive = session.status === 'running' || session.status === 'starting';

  const statusColors: Record<string, string> = {
    running: '#22c55e',
    starting: '#eab308',
    stopping: '#f97316',
    stopped: '#6b7280',
    error: '#ef4444',
  };

  return (
    <div
      onClick={onSelect}
      style={{
        ...styles.card,
        borderColor: selected ? '#3b82f6' : '#e5e7eb',
        backgroundColor: selected ? '#eff6ff' : '#fff',
      }}
    >
      <div style={styles.cardHeader}>
        <div style={styles.cardTitle}>
          <span
            style={{
              ...styles.statusDot,
              backgroundColor: statusColors[session.status] || '#6b7280',
            }}
          />
          {workspaceName}
          {session.has_pending_permissions && (
            <span style={styles.badge}>⚠️ Permission Request</span>
          )}
        </div>
        {isActive && (
          <button
            onClick={(e) => {
              e.stopPropagation();
              onStop();
            }}
            style={styles.stopButton}
          >
            Stop
          </button>
        )}
      </div>
      <div style={styles.cardMeta}>
        {session.session_id} • {session.profiles.join(', ') || 'No profiles'}
      </div>
    </div>
  );
}

function SessionDetailView({
  detail,
  onPermissionResponse,
}: {
  detail: SessionDetail;
  onPermissionResponse: (sessionId: string, requestId: string, action: 'approve' | 'deny' | 'always') => void;
}) {
  return (
    <div>
      <h3 style={styles.detailTitle}>{detail.workspace?.split('/').pop() || 'Session'}</h3>
      <div style={styles.detailMeta}>
        <p><strong>Session ID:</strong> {detail.session_id}</p>
        <p><strong>Status:</strong> {detail.status}</p>
        <p><strong>Profiles:</strong> {detail.profiles.map(p => p.name).join(', ') || 'None'}</p>
        {detail.start_time && (
          <p><strong>Started:</strong> {new Date(detail.start_time).toLocaleString()}</p>
        )}
      </div>

      {Object.entries(detail.credentials).length > 0 && (
        <div style={styles.section}>
          <h4 style={styles.sectionTitle}>Credentials</h4>
          {Object.entries(detail.credentials).map(([profile, cred]) => (
            <div key={profile} style={styles.credentialRow}>
              <span>{profile}</span>
              <span style={{ color: cred.status === 'active' ? '#22c55e' : '#ef4444' }}>
                {cred.status}
                {cred.expires_in_seconds && ` (${Math.floor(cred.expires_in_seconds / 60)}m)`}
              </span>
            </div>
          ))}
        </div>
      )}

      {detail.pending_permissions.length > 0 && (
        <div style={styles.section}>
          <h4 style={styles.sectionTitle}>⚠️ Pending Permission Requests</h4>
          {detail.pending_permissions.map((req) => (
            <PermissionRequestCard
              key={req.id}
              request={req}
              onRespond={(action) => onPermissionResponse(detail.session_id, req.id, action)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function PermissionRequestCard({
  request,
  onRespond,
}: {
  request: PermissionRequestInfo;
  onRespond: (action: 'approve' | 'deny' | 'always') => void;
}) {
  const [loading, setLoading] = useState(false);

  const handleRespond = async (action: 'approve' | 'deny' | 'always') => {
    setLoading(true);
    try {
      await onRespond(action);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={styles.permissionCard}>
      <div style={styles.permissionHeader}>
        <strong>Request #{request.id}</strong>
        <span style={{ color: '#6b7280' }}>Profile: {request.profile}</span>
      </div>
      
      <p style={styles.permissionReason}>{request.reason}</p>
      
      {request.expected_calls.length > 0 && (
        <div style={styles.permissionCalls}>
          <strong>Expected calls:</strong>
          <ul>
            {request.expected_calls.map((call, i) => (
              <li key={i}>{call}</li>
            ))}
          </ul>
        </div>
      )}

      <div style={styles.permissionStatements}>
        <strong>Statements ({request.statements.length}):</strong>
        {request.statements.map((stmt, i) => {
          const actions = Array.isArray(stmt.Action) ? stmt.Action.join(', ') : stmt.Action;
          return (
            <div key={i} style={styles.statement}>
              {actions}
            </div>
          );
        })}
      </div>

      {request.warnings.length > 0 && (
        <div style={styles.warnings}>
          {request.warnings.map((w, i) => (
            <div key={i}>⚠️ {w}</div>
          ))}
        </div>
      )}

      <div style={styles.permissionActions}>
        <button
          onClick={() => handleRespond('approve')}
          disabled={loading}
          style={styles.approveButton}
        >
          Approve
        </button>
        <button
          onClick={() => handleRespond('always')}
          disabled={loading}
          style={styles.alwaysButton}
        >
          Always
        </button>
        <button
          onClick={() => handleRespond('deny')}
          disabled={loading}
          style={styles.denyButton}
        >
          Deny
        </button>
      </div>
    </div>
  );
}

function NewSessionModal({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (sessionId: string) => void;
}) {
  const [workspace, setWorkspace] = useState('');
  const [launchIde, setLaunchIde] = useState(true);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!workspace.trim()) return;

    setLoading(true);
    setError(null);

    try {
      const result = await api.startSession(workspace.trim(), { launchIde });
      onCreated(result.session_id);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to start session');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={styles.modalOverlay} onClick={onClose}>
      <div style={styles.modal} onClick={(e) => e.stopPropagation()}>
        <h3 style={styles.modalTitle}>Start New Session</h3>
        
        <form onSubmit={handleSubmit}>
          <div style={styles.field}>
            <label style={styles.label}>Workspace Path</label>
            <input
              type="text"
              value={workspace}
              onChange={(e) => setWorkspace(e.target.value)}
              placeholder="/path/to/project"
              style={styles.input}
              autoFocus
            />
          </div>

          <div style={styles.field}>
            <label style={styles.checkbox}>
              <input
                type="checkbox"
                checked={launchIde}
                onChange={(e) => setLaunchIde(e.target.checked)}
              />
              Open VS Code in container
            </label>
          </div>

          {error && <div style={styles.error}>{error}</div>}

          <div style={styles.modalActions}>
            <button type="button" onClick={onClose} style={styles.cancelButton}>
              Cancel
            </button>
            <button
              type="submit"
              disabled={loading || !workspace.trim()}
              style={styles.primaryButton}
            >
              {loading ? 'Starting...' : 'Start Session'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

const styles: Record<string, React.CSSProperties> = {
  container: {},
  header: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 24,
  },
  title: {
    fontSize: 24,
    fontWeight: 600,
    margin: 0,
  },
  loading: {
    padding: 40,
    textAlign: 'center',
    color: '#6b7280',
  },
  error: {
    padding: 12,
    backgroundColor: '#fef2f2',
    color: '#dc2626',
    borderRadius: 6,
    marginBottom: 16,
  },
  empty: {
    padding: 40,
    textAlign: 'center',
    color: '#9ca3af',
  },
  grid: {
    display: 'grid',
    gridTemplateColumns: '1fr 1fr',
    gap: 24,
  },
  list: {},
  detail: {
    backgroundColor: '#fff',
    border: '1px solid #e5e7eb',
    borderRadius: 8,
    padding: 20,
    minHeight: 400,
  },
  card: {
    padding: 16,
    border: '1px solid #e5e7eb',
    borderRadius: 8,
    marginBottom: 8,
    cursor: 'pointer',
    transition: 'all 0.15s ease',
  },
  cardHeader: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 4,
  },
  cardTitle: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
    fontWeight: 600,
  },
  cardMeta: {
    fontSize: 12,
    color: '#6b7280',
  },
  statusDot: {
    width: 8,
    height: 8,
    borderRadius: '50%',
  },
  badge: {
    backgroundColor: '#fef3c7',
    color: '#92400e',
    padding: '2px 8px',
    borderRadius: 4,
    fontSize: 11,
    fontWeight: 500,
  },
  stopButton: {
    padding: '4px 12px',
    backgroundColor: '#fee2e2',
    color: '#dc2626',
    border: 'none',
    borderRadius: 4,
    fontSize: 12,
    cursor: 'pointer',
  },
  primaryButton: {
    padding: '10px 20px',
    backgroundColor: '#3b82f6',
    color: '#fff',
    border: 'none',
    borderRadius: 6,
    fontSize: 14,
    fontWeight: 500,
    cursor: 'pointer',
  },
  detailTitle: {
    fontSize: 18,
    fontWeight: 600,
    marginBottom: 12,
  },
  detailMeta: {
    fontSize: 14,
    color: '#4b5563',
    lineHeight: 1.8,
  },
  section: {
    marginTop: 24,
  },
  sectionTitle: {
    fontSize: 14,
    fontWeight: 600,
    marginBottom: 12,
  },
  credentialRow: {
    display: 'flex',
    justifyContent: 'space-between',
    padding: '8px 12px',
    backgroundColor: '#f9fafb',
    borderRadius: 4,
    marginBottom: 4,
    fontSize: 13,
  },
  permissionCard: {
    border: '2px solid #fbbf24',
    borderRadius: 8,
    backgroundColor: '#fffbeb',
    padding: 16,
    marginBottom: 12,
  },
  permissionHeader: {
    display: 'flex',
    justifyContent: 'space-between',
    marginBottom: 8,
  },
  permissionReason: {
    marginBottom: 12,
    fontSize: 14,
  },
  permissionCalls: {
    fontSize: 13,
    marginBottom: 12,
  },
  permissionStatements: {
    fontSize: 13,
    marginBottom: 12,
  },
  statement: {
    backgroundColor: '#fff',
    padding: '4px 8px',
    borderRadius: 4,
    marginTop: 4,
    fontSize: 12,
    fontFamily: 'monospace',
  },
  warnings: {
    backgroundColor: '#fef2f2',
    padding: 8,
    borderRadius: 4,
    fontSize: 12,
    color: '#dc2626',
    marginBottom: 12,
  },
  permissionActions: {
    display: 'flex',
    gap: 8,
  },
  approveButton: {
    padding: '8px 16px',
    backgroundColor: '#22c55e',
    color: '#fff',
    border: 'none',
    borderRadius: 4,
    cursor: 'pointer',
  },
  alwaysButton: {
    padding: '8px 16px',
    backgroundColor: '#3b82f6',
    color: '#fff',
    border: 'none',
    borderRadius: 4,
    cursor: 'pointer',
  },
  denyButton: {
    padding: '8px 16px',
    backgroundColor: '#ef4444',
    color: '#fff',
    border: 'none',
    borderRadius: 4,
    cursor: 'pointer',
  },
  modalOverlay: {
    position: 'fixed',
    top: 0,
    left: 0,
    right: 0,
    bottom: 0,
    backgroundColor: 'rgba(0, 0, 0, 0.5)',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    zIndex: 100,
  },
  modal: {
    backgroundColor: '#fff',
    borderRadius: 12,
    padding: 24,
    width: 400,
    maxWidth: '90%',
  },
  modalTitle: {
    fontSize: 18,
    fontWeight: 600,
    marginBottom: 20,
  },
  field: {
    marginBottom: 16,
  },
  label: {
    display: 'block',
    fontSize: 14,
    fontWeight: 500,
    marginBottom: 4,
  },
  input: {
    width: '100%',
    padding: '10px 12px',
    border: '1px solid #d1d5db',
    borderRadius: 6,
    fontSize: 14,
  },
  checkbox: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
    fontSize: 14,
    cursor: 'pointer',
  },
  modalActions: {
    display: 'flex',
    justifyContent: 'flex-end',
    gap: 8,
    marginTop: 20,
  },
  cancelButton: {
    padding: '10px 20px',
    backgroundColor: '#f3f4f6',
    color: '#374151',
    border: 'none',
    borderRadius: 6,
    fontSize: 14,
    cursor: 'pointer',
  },
};
