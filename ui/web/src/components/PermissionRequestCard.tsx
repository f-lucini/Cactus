/**
 * One pending `cactus-perm` request: what the agent asked, the tool's
 * warnings, and the four answers (grant once, keep, edit, deny). A `network`
 * request lists hosts for the egress allowlist and has nothing to edit.
 */

import { useState } from 'react';
import type { PermissionAction, PermissionRequestInfo, PermissionStatement } from '../types';
import { Button, colors, describeStatement, s } from '../ui';

export function PermissionRequestCard({
  request,
  onRespond,
  disabled = false,
  allowAlways = true,
}: {
  request: PermissionRequestInfo;
  onRespond: (action: PermissionAction, edited?: PermissionStatement[]) => Promise<void>;
  disabled?: boolean;
  /** "Always" saves the grant for the workspace: not offered for a remote session, whose saves stay on its instance. */
  allowAlways?: boolean;
}) {
  const [loading, setLoading] = useState(false);
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(() => JSON.stringify(request.statements, null, 2));
  const [error, setError] = useState<string | null>(null);
  const network = request.type === 'network';
  const push = request.type === 'git-push';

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
    <div data-testid="permission-request" style={{ border: `2px solid ${colors.warning}`, borderRadius: 8, backgroundColor: colors.warningBg, padding: 14, marginBottom: 12 }}>
      <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 8 }}>
        <strong>
          {network ? 'Network request' : push ? 'Push request' : 'Request'} #{request.id}
          {request.remove.length > 0 && <span style={{ fontWeight: 500, color: colors.muted }}> · new permissions, and gives back {request.remove.map((g) => `#${g.id}`).join(', ')}</span>}
        </strong>
        <span style={s.muted}>{network ? 'egress allowlist' : push ? `branch ${request.branch} → your repository` : `profile ${request.profile}`} · {new Date(request.received_at).toLocaleTimeString()}</span>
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

      {request.remove.length > 0 && (
        <div style={{ fontSize: 13, marginBottom: 10 }}>
          <strong>It also gives back</strong>
          <span style={s.muted}> · permissions granted earlier, taken away if you approve this request (a request that only gives back
            is applied at once, without asking); earlier copies of the credentials keep them until they expire</span>
          <ul style={{ margin: '4px 0 0 20px' }}>
            {request.remove.map((g) => (
              <li key={g.id} style={s.mono}>#{g.id} ({g.scope === 'workspace' ? 'saved for the workspace' : 'this session'}): {g.statements.map(describeStatement).join('; ')}</li>
            ))}
          </ul>
        </div>
      )}

      {request.analysis.status === 'running' && (
        <div style={{ ...s.muted, marginBottom: 10 }}>⏳ Analysis in progress (AI review against the user's request, IAM Access Analyzer)… the findings appear here when ready.</div>
      )}
      {request.analysis.status === 'done' && (request.analysis.lines?.length || request.analysis.fixed_statements) ? (
        <div style={{ fontSize: 13, marginBottom: 10, padding: 10, borderRadius: 6, border: `1px solid ${colors.border}`, backgroundColor: colors.bg }}>
          <strong>Analysis (AI review, IAM Access Analyzer)</strong>
          <ul style={{ margin: '4px 0 0 20px' }}>
            {(request.analysis.lines || []).map((line, i) => (
              // A review the model refused, wholly or in part, is never shown like the other lines.
              /^AI REVIEW (REFUSED|PARTIAL):/.test(line)
                ? <li key={i} style={{ color: colors.danger, fontWeight: 600 }}><span aria-hidden>⚠️ </span>{line}</li>
                : <li key={i}>{line}</li>
            ))}
          </ul>
          {request.analysis.fixed_statements && (
            <div style={{ ...s.row, marginTop: 6 }}>
              <span style={s.muted}>It suggests a corrected version of the statements.</span>
              <Button small onClick={() => { setText(JSON.stringify(request.analysis.fixed_statements, null, 2)); setEditing(true); }}>
                Use the suggestion
              </Button>
            </div>
          )}
        </div>
      ) : null}

      {network && (
        <div style={{ fontSize: 13, marginBottom: 10 }}>
          <strong>Hosts to allow</strong>
          <span style={s.muted}> · HTTPS on port 443, reachable at once through the session's proxy</span>
          <ul style={{ margin: '4px 0 0 20px' }}>
            {(request.hosts || []).map((h) => <li key={h} style={s.mono}>{h}</li>)}
          </ul>
        </div>
      )}

      {push && (
        <div style={{ fontSize: 13, marginBottom: 10 }}>
          <strong>Commits ({(request.commits || []).length})</strong>
          <ul style={{ margin: '4px 0 8px 20px' }}>
            {(request.commits || []).map((c, i) => <li key={i} style={s.mono}>{c}</li>)}
          </ul>
          <strong>Diff</strong>
          <pre style={{ ...s.pre, maxHeight: 400, overflow: 'auto' }}>{request.diff}</pre>
        </div>
      )}

      {request.statements.length > 0 && <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 4 }}>
        <strong style={{ fontSize: 13 }}>Statements ({request.statements.length})</strong>
        <Button kind="link" small onClick={() => setEditing((v) => !v)}>
          {editing ? 'Cancel edit' : 'Edit before approving (e)'}
        </Button>
      </div>}
      {request.statements.length === 0 ? null : editing ? (
        <textarea
          aria-label="Statements (JSON)"
          style={{ ...s.input, ...s.mono, minHeight: 160, resize: 'vertical' }}
          value={text}
          onChange={(e) => setText(e.target.value)}
          spellCheck={false}
        />
      ) : (
        <pre style={s.pre}>{JSON.stringify(request.statements, null, 2)}</pre>
      )}
      {editing && <div style={s.hint}>Same limits as a request (up to 10 statements); the agent is told what you changed.</div>}

      {error && <div style={{ ...s.error, marginTop: 8 }}>{error}</div>}

      <div style={{ ...s.row, marginTop: 10 }}>
        <Button kind="success" onClick={() => respond('approve')} disabled={loading || disabled}>
          {push ? `Push ${request.branch}` : editing ? 'Approve edited (this session)' : 'Approve (this session)'}
        </Button>
        {!push && allowAlways && <Button kind="primary" onClick={() => respond('always')} disabled={loading || disabled}>
          {editing ? 'Always (edited)' : 'Always (this workspace)'}
        </Button>}
        <Button kind="danger" onClick={() => respond('deny')} disabled={loading || disabled}>
          Deny
        </Button>
      </div>
    </div>
  );
}
