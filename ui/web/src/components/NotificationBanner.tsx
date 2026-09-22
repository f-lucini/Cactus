/**
 * What a finished analysis wants you to see.
 *
 * The analysis runs detached, minutes after a session ended, so nobody is
 * watching a terminal when it finishes. It raises a notification ONLY when it
 * found evidence of dangerous actions or a security problem; a clean session
 * writes nothing, so this component renders nothing at all most of the time.
 * That is deliberate: a banner that appears after every session is one nobody
 * reads.
 */

import { useCallback, useEffect, useState } from 'react';
import * as api from '../api';
import type { NotificationRecord } from '../types';
import { Button, colors, formatDate, s } from '../ui';

const POLL_MS = 30_000;

const SEVERITY_COLOR: Record<string, string> = {
  critical: colors.danger,
  high: colors.danger,
  medium: colors.warning,
};

export function NotificationBanner({ onOpenReports }: { onOpenReports?: (sessionId: string) => void }) {
  const [unread, setUnread] = useState<NotificationRecord[]>([]);
  const [expanded, setExpanded] = useState(false);

  const load = useCallback(async () => {
    try {
      const list = await api.getNotifications(true);
      setUnread(list.notifications);
    } catch {
      // The banner is a convenience; a backend hiccup must not break the page.
    }
  }, []);

  useEffect(() => {
    void load();
    const interval = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(interval);
  }, [load]);

  if (unread.length === 0) return null;

  const dismiss = async (ids?: string[]) => {
    try {
      const list = await api.markNotificationsRead(ids);
      setUnread(list.notifications.filter((n) => !n.read));
    } catch {
      // Leave the banner up rather than pretend it was acknowledged.
    }
  };

  const worst = unread.reduce((a, b) => (b.severity === 'critical' ? b : a), unread[0]);
  const accent = SEVERITY_COLOR[worst.severity] ?? colors.primary;

  return (
    <div style={{ ...s.card, borderLeft: `4px solid ${accent}`, marginBottom: 16 }}>
      <div style={{ ...s.row, justifyContent: 'space-between' }}>
        <div style={{ minWidth: 0 }}>
          <strong style={{ color: accent }}>
            {unread.length === 1 ? worst.title : `${unread.length} sessions need a look`}
          </strong>
          <div style={s.muted}>
            {unread.length === 1
              ? `${worst.session_id} · ${formatDate(worst.time)}`
              : 'The activity analysis found dangerous actions or security problems.'}
          </div>
        </div>
        <div style={s.row}>
          <Button onClick={() => setExpanded(!expanded)}>{expanded ? 'Hide' : 'Details'}</Button>
          <Button onClick={() => void dismiss()}>Dismiss all</Button>
        </div>
      </div>

      {expanded && (
        <div style={{ marginTop: 12 }}>
          {unread.map((n) => (
            <div key={n.id} style={{ padding: '8px 0', borderTop: `1px solid ${colors.border}` }}>
              <div style={{ ...s.row, justifyContent: 'space-between' }}>
                <div style={{ minWidth: 0 }}>
                  <div style={s.row}>
                    <span style={{ color: SEVERITY_COLOR[n.severity] ?? colors.primary }}>[{n.severity}]</span>
                    <strong>{n.title}</strong>
                  </div>
                  <div style={{ ...s.muted, ...s.mono }}>
                    {n.session_id} · {formatDate(n.time)} {n.workspace ? `· ${n.workspace}` : ''}
                  </div>
                  <ul style={{ margin: '6px 0 0 18px', padding: 0 }}>
                    {n.reasons.map((reason, i) => (
                      <li key={i} style={s.muted}>{reason}</li>
                    ))}
                  </ul>
                </div>
                <div style={s.row}>
                  {onOpenReports && (
                    <Button onClick={() => onOpenReports(n.session_id)}>Open report</Button>
                  )}
                  <Button onClick={() => void dismiss([n.id])}>Dismiss</Button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
