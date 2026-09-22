/**
 * One pending `cactus-perm` request: what the agent asked, the tool's
 * warnings, and the answers of the terminal prompt (y / a / e / n).
 */

import { useState } from 'react';
import type { PermissionAction, PermissionRequestInfo, PermissionStatement } from '../types';
import { Button, colors, s } from '../ui';

export function PermissionRequestCard({
  request,
  onRespond,
  disabled = false,
}: {
  request: PermissionRequestInfo;
  onRespond: (action: PermissionAction, edited?: PermissionStatement[]) => Promise<void>;
  disabled?: boolean;
}) {
  const [loading, setLoading] = useState(false);
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(() => JSON.stringify(request.statements, null, 2));
  const [error, setError] = useState<string | null>(null);

  const parseEdited = (): PermissionStatement[] | null => {
    try {
      const parsed = JSON.parse(text);
      if (!Array.isArray(parsed)) throw new Error('the statements must be a JSON array');
      return parsed as PermissionStatement[];
    } catch (e) {
      setError(e instanceof Error ? `Not valid JSON: ${e.message}` : 'Not valid JSON');
      return null;
    }
  };

  const respond = async (action: PermissionAction) => {
    setError(null);
    let edited: PermissionStatement[] | undefined;
    if (editing && action !== 'deny') {
      const parsed = parseEdited();
      if (!parsed) return;
      edited = parsed;
    }
    setLoading(true);
    try {
      await onRespond(action, edited);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to respond');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={{ border: `2px solid ${colors.warning}`, borderRadius: 8, backgroundColor: colors.warningBg, padding: 14, marginBottom: 12 }}>
      <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 8 }}>
        <strong>Request #{request.id}</strong>
        <span style={s.muted}>profile {request.profile} · {new Date(request.received_at).toLocaleTimeString()}</span>
      </div>

      <p style={{ marginBottom: 10, fontSize: 14, whiteSpace: 'pre-wrap' }}>{request.reason}</p>

      {request.expected_calls.length > 0 && (
        <div style={{ fontSize: 13, marginBottom: 10 }}>
          <strong>Expected calls</strong>
          <ul style={{ margin: '4px 0 0 20px' }}>
            {request.expected_calls.map((call, i) => (
              <li key={i} style={s.mono}>{call}</li>
            ))}
          </ul>
        </div>
      )}

      {request.warnings.length > 0 && (
        <div style={{ ...s.error, marginBottom: 10 }}>
          {request.warnings.map((w, i) => (
            <div key={i}>⚠️ {w}</div>
          ))}
        </div>
      )}

      <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 4 }}>
        <strong style={{ fontSize: 13 }}>Statements ({request.statements.length})</strong>
        <Button kind="link" small onClick={() => setEditing((v) => !v)}>
          {editing ? 'Cancel edit' : 'Edit before approving (e)'}
        </Button>
      </div>
      {editing ? (
        <textarea
          style={{ ...s.input, ...s.mono, minHeight: 160, resize: 'vertical' }}
          value={text}
          onChange={(e) => setText(e.target.value)}
          spellCheck={false}
        />
      ) : (
        <pre style={s.pre}>{JSON.stringify(request.statements, null, 2)}</pre>
      )}
      {editing && <div style={s.hint}>Allow statements only, same limits as a request; the agent is told what you changed.</div>}

      {error && <div style={{ ...s.error, marginTop: 8 }}>{error}</div>}

      <div style={{ ...s.row, marginTop: 10 }}>
        <Button kind="success" onClick={() => respond('approve')} disabled={loading || disabled}>
          {editing ? 'Approve edited (this session)' : 'Approve (this session)'}
        </Button>
        <Button kind="primary" onClick={() => respond('always')} disabled={loading || disabled}>
          {editing ? 'Always (edited)' : 'Always (this workspace)'}
        </Button>
        <Button kind="danger" onClick={() => respond('deny')} disabled={loading || disabled}>
          Deny
        </Button>
      </div>
    </div>
  );
}
