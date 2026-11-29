/**
 * The Analysis page's Monitoring tab: what the running sessions do and spend.
 * The alerts of the live monitor and of the scans (NotificationBanner, also
 * shown on every page while unread), then each running session's live
 * monitoring and budget, with its timeline. A remote session is monitored on
 * its instance: listed here with where its alerts go, its records come back
 * with the work.
 */

import { useCallback, useEffect, useState, type CSSProperties } from 'react';
import * as api from '../api';
import type { MonitorStatus, RemoteRow, SessionDetail } from '../types';
import { Button, GroupLabel, Modal, baseName, colors, s } from '../ui';
import { NotificationBanner } from './NotificationBanner';
import { SessionTimeline } from './SessionTimeline';

const POLL_MS = 30_000;

export function MonitoringTab({ refreshKey = 0, onOpenReport }: { refreshKey?: number; onOpenReport: (id: string) => void }) {
  const [running, setRunning] = useState<SessionDetail[] | null>(null);
  const [remote, setRemote] = useState<RemoteRow[]>([]);
  const [timeline, setTimeline] = useState<SessionDetail | null>(null);

  const load = useCallback(async () => {
    try {
      const sessions = (await api.getSessions()).filter((x) => x.status === 'running');
      const details = await Promise.all(sessions.map((x) => api.getSession(x.session_id).catch(() => null)));
      setRunning(details.filter((d): d is SessionDetail => d !== null));
    } catch {
      setRunning([]);
    }
    try {
      setRemote((await api.getRemoteSessions()).filter((r) => r.status === 'launching' || r.status === 'launched'));
    } catch {
      setRemote([]);
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  return (
    <>
      <GroupLabel>Alerts</GroupLabel>
      <NotificationBanner open refreshKey={refreshKey} onOpenReports={onOpenReport}
        empty={<div style={{ ...s.card, ...s.empty, padding: 20 }}>No alerts.</div>} />

      <GroupLabel>Running sessions</GroupLabel>
      {running === null ? <div style={s.empty}>Loading…</div> : running.length + remote.length === 0
        ? <div style={{ ...s.card, ...s.empty, padding: 20 }}>No session is running.</div> : (
          <div style={{ ...s.card, padding: 0, overflowX: 'auto' }}>
            <table style={styles.table}>
              <thead>
                <tr>
                  <th style={styles.th}>Session</th><th style={styles.th}>Live monitoring</th>
                  <th style={styles.th}>Agent tokens</th><th style={styles.th}>AWS spend (estimate)</th>
                  <th style={styles.th}><span className="sr-only">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {remote.map((r) => (
                  <tr key={r.id} style={styles.tr}>
                    <td style={{ ...styles.td, fontWeight: 650 }}>{baseName(r.workspace)} <span style={s.muted}>(remote)</span></td>
                    <td style={{ ...styles.td, ...s.muted }} colSpan={4}>
                      {remoteMonitoring(r)}
                    </td>
                  </tr>
                ))}
                {running.map((d) => {
                  const tokens = d.budget?.agent_tokens;
                  const aws = d.budget?.aws_usd;
                  return (
                    <tr key={d.session_id} style={styles.tr}>
                      <td style={{ ...styles.td, fontWeight: 650 }}>{baseName(d.workspace)}</td>
                      <td style={styles.td}><Monitoring status={d.monitor} /></td>
                      <td style={styles.td}>
                        {tokens ? <Meter used={tokens.used} budget={tokens.budget} label={(n) => n.toLocaleString()} over={!!d.budget?.exceeded.agent_tokens} />
                          : <span style={s.muted}>No budget</span>}
                      </td>
                      <td style={styles.td}>
                        {aws?.checked ? <Meter used={aws.estimate} budget={aws.budget} label={(n) => `$${n.toFixed(2)}`} over={!!d.budget?.exceeded.aws_usd} />
                          : <span style={s.muted}>Not checked</span>}
                      </td>
                      <td style={{ ...styles.td, textAlign: 'right' }}>
                        <Button small kind="outline" onClick={() => setTimeline(d)}>Timeline</Button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

      {timeline && (
        <Modal title={`Timeline · ${baseName(timeline.workspace)}`} onClose={() => setTimeline(null)} width={1100}>
          <SessionTimeline sessionId={timeline.session_id} />
        </Modal>
      )}
    </>
  );
}

/** What a remote session's monitoring is, as far as this computer knows: it runs on the instance. */
function remoteMonitoring(r: RemoteRow): string {
  const every = r.start_options?.monitor_every;
  const where = 'Runs on its instance: alerts go to its chat; its card\'s Manage (or /status in the chat) says when it last looked. Its timeline and spend come back with the work.';
  if (every === 0) return 'Live monitoring off. Its timeline and spend come back with the work.';
  return every ? `Every ${every} min. ${where}` : `As your settings say (analysis.monitor_minutes). ${where}`;
}

/** A session's live monitoring: when it last looked, what it reviewed, the last problem. */
export function Monitoring({ status }: { status?: MonitorStatus | null }) {
  if (!status) return <span style={s.muted}>Off</span>;
  const last = status.last_check ? new Date(status.last_check).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : null;
  return (
    <div style={{ fontSize: 12.5 }}>
      <div>Every {status.every_minutes} min{last ? ` · last check ${last}` : ' · no check yet'}</div>
      <div style={s.muted}>
        {status.reviewed} window{status.reviewed === 1 ? '' : 's'} with activity reviewed · {status.alerts ? `${status.alerts} alert(s)` : 'no alert'}
      </div>
      {status.last_error && <div style={{ color: colors.danger }}>{status.last_error}</div>}
    </div>
  );
}

/** Used of budget, as a bar when there is a budget. */
function Meter({ used, budget, label, over }: { used: number; budget: number | null; label: (n: number) => string; over: boolean }) {
  if (budget == null) return <span>{label(used)}</span>;
  const share = Math.min(1, budget > 0 ? used / budget : 1);
  const color = over ? colors.danger : share > 0.75 ? colors.warning : colors.primary;
  return (
    <div style={{ ...s.row, gap: 8 }}>
      <span style={styles.track} role="meter" aria-valuemin={0} aria-valuemax={budget} aria-valuenow={used} aria-label="Budget used">
        <span style={{ display: 'block', height: '100%', width: `${Math.round(share * 100)}%`, backgroundColor: color }} />
      </span>
      <span style={{ whiteSpace: 'nowrap', color: over ? colors.danger : undefined }}>{label(used)} / {label(budget)}</span>
    </div>
  );
}

const styles = {
  table: { width: '100%', borderCollapse: 'collapse', fontSize: 13.5, minWidth: 640 },
  th: { textAlign: 'left', padding: '10px 16px', fontSize: 12, fontWeight: 600, color: colors.muted },
  tr: { borderTop: `1px solid ${colors.border}` },
  td: { padding: '10px 16px', verticalAlign: 'middle' },
  track: { flex: 1, minWidth: 80, height: 6, borderRadius: 3, overflow: 'hidden', backgroundColor: colors.surfaceRaised },
} satisfies Record<string, CSSProperties>;
