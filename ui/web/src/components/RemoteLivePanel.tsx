/**
 * A running remote session, seen and changed from this computer as a local one is (src/remotelive.py): its
 * permission requests and tool calls, answered here or in its chat (the first answer wins, the other side is
 * told), the permissions granted, taken back here, its AWS credentials revoked, its AWS access and allowlist
 * changed with the start form. Each look is one SSH exchange with its instance, so the panel refreshes slowly
 * and on demand.
 */

import { useCallback, useEffect, useState } from 'react';

import * as api from '../api';
import { Monitoring } from './MonitoringTab';
import { NewSessionForm } from './NewSessionForm';
import { PermissionRequestCard } from './PermissionRequestCard';
import type { RemoteLive, RemoteRow, StartSessionOptions } from '../types';
import { Button, GroupLabel, Modal, Pill, baseName, colors, describeStatement, s, shortTime } from '../ui';

const POLL_MS = 20_000;
// What a remote start records beside its options: not what "Change access" sends.
const REMOTE_KEYS = ['remote', 'task', 'template', 'new_folder', 'continue_session'] as const;

function changeOptions(options: Partial<StartSessionOptions> | null | undefined, workspace: string): Partial<StartSessionOptions> {
  const kept: Record<string, unknown> = { ...(options ?? {}) };
  for (const key of REMOTE_KEYS) delete kept[key];
  return { workspace, ...kept } as Partial<StartSessionOptions>;
}

export function RemoteLivePanel({ row, onClose }: { row: RemoteRow; onClose: () => void }) {
  const [view, setView] = useState<RemoteLive | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [changing, setChanging] = useState(false);

  const load = useCallback(async (fresh = false) => {
    setLoading(true);
    try {
      setView(await api.getRemoteLive(row.id, fresh));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'The instance could not be reached');
    } finally {
      setLoading(false);
    }
  }, [row.id]);

  useEffect(() => {
    void load(true);
    const timer = window.setInterval(() => { void load(); }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  const act = async (what: () => Promise<unknown>, said?: (result: unknown) => string) => {
    setError(null);
    setNote(null);
    try {
      const result = await what();
      if (said) setNote(said(result));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    await load(true);
  };
  const warned = (result: unknown) => ((result as { warnings?: string[] })?.warnings ?? []).join(' ');

  const name = baseName(row.workspace) || row.id;
  return (
    <>
      <Modal title={`Running on its instance · ${name}`} side width={820} onClose={onClose}>
        <div style={{ ...s.row, justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, marginBottom: 10 }}>
          <div style={{ ...s.row, gap: 8, flexWrap: 'wrap' }}>
            {view && <Pill tone={view.status === 'running' ? 'success' : 'neutral'} live={view.status === 'running'}>
              {view.status === 'running' ? (view.busy ? 'working on a turn' : 'waiting for a reply') : view.status}
            </Pill>}
            {view?.credentials_revoked && <Pill tone="danger">AWS credentials revoked</Pill>}
            <span style={s.hint}>
              {view ? `${view.turns} turn${view.turns === 1 ? '' : 's'}${view.ends_by ? ` · ends by ${shortTime(view.ends_by)}` : ''}`
                + ` · looked at ${shortTime(view.looked_at)}` : 'Reaching the instance…'}
            </span>
          </div>
          <Button small kind="outline" disabled={loading} onClick={() => void load(true)}>{loading ? 'Looking…' : 'Refresh'}</Button>
        </div>
        <div style={{ ...s.hint, marginBottom: 12 }}>
          What you answer here is applied on the instance at once, as in its chat; the chat is told. A request needs
          no authenticator code here: this computer is yours.
        </div>
        {error && <div style={{ ...s.error, marginBottom: 10 }}>{error}</div>}
        {note && <div style={{ ...s.hint, color: colors.success, marginBottom: 10 }}>{note}</div>}

        {view && (
          <>
            <GroupLabel>Permission requests</GroupLabel>
            {view.pending.length === 0 ? <div style={{ ...s.hint, marginBottom: 12 }}>None waiting.</div>
              : view.pending.map((request) => (
                <div key={`${request.id}-${request.digest}`}>
                  <div style={{ ...s.row, gap: 6, marginBottom: 4 }}>
                    <Pill tone="neutral">{request.alias || `#${request.id}`} in the chat</Pill>
                    {request.tier === 'high' && <Pill tone="danger">high risk</Pill>}
                  </div>
                  <PermissionRequestCard request={request} allowAlways={false}
                    onRespond={async (action, edited) => {
                      await api.answerRemoteRequest(row.id, request.id, action === 'deny' ? 'deny' : 'approve', request.digest, edited);
                      await load(true);
                    }} />
                </div>
              ))}

            {view.asks.length > 0 && (
              <>
                <GroupLabel>Tool calls</GroupLabel>
                {view.asks.map((call) => (
                  <div key={call.number} style={{ ...s.card, padding: 12, marginBottom: 10 }}>
                    <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 6 }}>
                      <strong>t{call.number} · {call.tool}</strong>
                      {call.clipped && <span style={s.hint}>shown cut: allow it in its chat only if you read it there</span>}
                    </div>
                    <pre style={{ ...s.pre, maxHeight: 260, overflow: 'auto' }}>{call.shown}</pre>
                    <div style={{ ...s.row, marginTop: 8 }}>
                      <Button kind="success" small disabled={call.clipped}
                        onClick={() => act(() => api.answerRemoteTool(row.id, call.number, 'allow'))}>Allow</Button>
                      <Button kind="primary" small disabled={call.clipped}
                        title="Every call of this tool for the rest of the session"
                        onClick={() => act(() => api.answerRemoteTool(row.id, call.number, 'always'))}>Always {call.tool}</Button>
                      <Button kind="danger" small onClick={() => act(() => api.answerRemoteTool(row.id, call.number, 'deny'))}>Deny</Button>
                    </div>
                  </div>
                ))}
              </>
            )}

            <GroupLabel>Granted in this session</GroupLabel>
            {view.granted_permissions.length === 0 ? <div style={{ ...s.hint, marginBottom: 12 }}>Nothing beyond its policies.</div> : (
              <div style={{ ...s.card, padding: 0, marginBottom: 12 }}>
                {view.granted_permissions.map((grant) => (
                  <div key={grant.id} style={{ ...s.row, justifyContent: 'space-between', gap: 8, padding: '8px 12px', borderTop: `1px solid ${colors.border}` }}>
                    <div style={{ minWidth: 0, fontSize: 13 }}>
                      <strong>#{grant.id}</strong> <span style={s.muted}>{grant.profile}{grant.scope === 'workspace' ? ' · saved for the workspace' : ''}</span>
                      <div style={{ ...s.mono, fontSize: 12, overflowWrap: 'anywhere' }}>{grant.statements.map(describeStatement).join('; ')}</div>
                    </div>
                    <Button small kind="outline" onClick={() => act(() => api.removeRemoteGrant(row.id, grant.id),
                      (r) => `Taken back. ${warned(r)}`)}>Take back</Button>
                  </div>
                ))}
                <div style={{ padding: '8px 12px', borderTop: `1px solid ${colors.border}`, textAlign: 'right' }}>
                  <Button small kind="danger" onClick={() => act(() => api.removeRemoteGrants(row.id), (r) => `All taken back. ${warned(r)}`)}>
                    Take all back
                  </Button>
                </div>
              </div>
            )}
            {view.given_back.length > 0 && (
              <div style={{ ...s.hint, marginBottom: 12 }}>
                Given back by the agent: {view.given_back.map((g) => `#${g.id} (${g.profile})`).join(', ')}.
              </div>
            )}

            {view.monitor && (
              <>
                <GroupLabel>Live monitoring</GroupLabel>
                <div style={{ marginBottom: 12 }}><Monitoring status={view.monitor} /></div>
              </>
            )}

            <div style={{ ...s.row, justifyContent: 'flex-end', gap: 8, flexWrap: 'wrap', paddingTop: 10, borderTop: `1px solid ${colors.border}` }}>
              <Button kind="danger" disabled={view.credentials_revoked} onClick={() => {
                if (window.confirm('Revoke this session\'s AWS credentials for good? The agent goes on without AWS access.')) {
                  void act(() => api.revokeRemote(row.id), (r) => `AWS credentials revoked. ${warned(r)}`);
                }
              }}>Revoke AWS credentials</Button>
              <Button kind="primary" disabled={view.credentials_revoked || view.status !== 'running'} onClick={() => setChanging(true)}
                title="Its profiles, policies, guards and allowlist, applied on the instance at once">Change access…</Button>
            </div>
          </>
        )}
      </Modal>
      {changing && view && (
        <Modal title={`Change access while it runs · ${name}`} side width={780} onClose={() => setChanging(false)}>
          <NewSessionForm
            where="local"
            onStarted={() => setChanging(false)}
            initialOptions={changeOptions(view.start_options ?? row.start_options, row.workspace)}
            live={{
              sessionId: view.session_id || row.id,
              remoteId: row.id,
              onApplied: ({ warnings, changed, denied }) => {
                setChanging(false);
                const denials = denied.length ? ` Denied, their profile removed: ${denied.join(', ')}.` : '';
                setNote(`${changed ? 'Applied on the instance.' : 'Nothing changed.'}${denials} ${warnings.join(' ')}`.trim());
                void load(true);
              },
            }}
          />
        </Modal>
      )}
    </>
  );
}
