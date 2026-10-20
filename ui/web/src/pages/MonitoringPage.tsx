/**
 * What the running sessions do and spend: the alerts of the live monitor and
 * of the scans (NotificationBanner, also shown on every page while unread),
 * then each running session's budget, with its timeline.
 */

import { useCallback, useEffect, useState, type CSSProperties } from 'react';
import * as api from '../api';
import type { SessionDetail } from '../types';
import { Button, GroupLabel, Modal, PageHeader, PageTabs, baseName, colors, s, useHashTab } from '../ui';
import { NotificationBanner } from '../components/NotificationBanner';
import { SessionTimeline } from '../components/SessionTimeline';
import { ContextBar } from '../components/ContextBar';
import { ConfigureTab } from '../components/ConfigSections';
import { useConfig } from '../configStore';
import { monitoringBar } from '../bars';

const POLL_MS = 30_000;

export function MonitoringPage({ refreshKey = 0 }: { refreshKey?: number }) {
  const tab = useHashTab(['overview', 'configure'] as const);
  const store = useConfig();
  const [running, setRunning] = useState<SessionDetail[] | null>(null);
  const [timeline, setTimeline] = useState<SessionDetail | null>(null);

  const load = useCallback(async () => {
    try {
      const sessions = (await api.getSessions()).filter((x) => x.status === 'running');
      const details = await Promise.all(sessions.map((x) => api.getSession(x.session_id).catch(() => null)));
      setRunning(details.filter((d): d is SessionDetail => d !== null));
    } catch {
      setRunning([]);
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  const monitorMinutes = store.config?.analysis.monitor_minutes ?? 0;

  return (
    <div>
      <PageHeader title="Monitoring" subtitle="What the running sessions do in AWS, and what they spend." />

      {store.config && <ContextBar page="monitoring" label="Monitoring settings" items={monitoringBar(store.config)} />}
      <PageTabs page="monitoring" label="Monitoring views" current={tab}
        tabs={[{ id: 'overview', label: 'Overview' }, { id: 'configure', label: 'Configure' }]} />

      {tab === 'configure' ? <ConfigureTab sections={['monitoring']} /> : <>
        <GroupLabel>Alerts</GroupLabel>
        <NotificationBanner open refreshKey={refreshKey} onOpenReports={(id) => { window.location.hash = `#/reports/${id}`; }}
          empty={<div style={{ ...s.card, ...s.empty, padding: 20 }}>No alerts.</div>} />

        <GroupLabel hint={monitorMinutes ? `live checks every ${monitorMinutes} min` : 'live checks off'}>Running sessions</GroupLabel>
        {running === null ? <div style={s.empty}>Loading…</div> : running.length === 0
          ? <div style={{ ...s.card, ...s.empty, padding: 20 }}>No session is running.</div> : (
            <div style={{ ...s.card, padding: 0, overflowX: 'auto' }}>
              <table style={styles.table}>
                <thead>
                  <tr>
                    <th style={styles.th}>Session</th><th style={styles.th}>Agent tokens</th><th style={styles.th}>AWS spend (estimate)</th>
                    <th style={styles.th}><span className="sr-only">Actions</span></th>
                  </tr>
                </thead>
                <tbody>
                  {running.map((d) => {
                    const tokens = d.budget?.agent_tokens;
                    const aws = d.budget?.aws_usd;
                    return (
                      <tr key={d.session_id} style={styles.tr}>
                        <td style={{ ...styles.td, fontWeight: 650 }}>{baseName(d.workspace)}</td>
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
      </>}

      {timeline && (
        <Modal title={`Timeline · ${baseName(timeline.workspace)}`} onClose={() => setTimeline(null)} width={1100}>
          <SessionTimeline sessionId={timeline.session_id} />
        </Modal>
      )}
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
