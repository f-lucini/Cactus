/**
 * What a finished analysis, or the live monitor of a running session, wants
 * you to see.
 *
 * The analysis runs detached, minutes after a session ended, so nobody is
 * watching a terminal when it finishes. It raises a notification ONLY when it
 * found evidence of dangerous actions or a security problem; a clean session
 * writes nothing, so this component renders nothing at all most of the time.
 * That is deliberate: a banner that appears after every session is one nobody
 * reads. A monitor alert (kind "monitor") comes with the action it may call
 * for: revoking the running session's AWS credentials. A budget alert (kind
 * "budget") offers what it names: stopping the session, revoking its AWS
 * credentials, or nothing when budget.enforce already did it.
 */

import { useCallback, useEffect, useState, type ReactNode } from 'react';
import * as api from '../api';
import type { NotificationRecord } from '../types';
import { Button, colors, formatDate, s } from '../ui';
import { isLimitNotice } from './LimitBanner';

const POLL_MS = 30_000;
// While an AWS sign-in started here waits for its approval: the session takes its reminder down within
// half a minute of the new login, and the banner should follow soon after, not up to 30 s later.
const SIGNIN_POLL_MS = 5_000;
// The device code `aws sso login` prints lasts about ten minutes: no quick polling beyond.
const SIGNIN_WAIT_MS = 15 * 60_000;

const hasSignin = (n: NotificationRecord) => n.kind === 'login' && !!n.actions?.includes('signin');

const SEVERITY_COLOR: Record<string, string> = {
  critical: colors.danger,
  high: colors.danger,
  medium: colors.warning,
};

export function NotificationBanner({ onOpenReports, refreshKey = 0, open = false, empty = null }: {
  onOpenReports?: (sessionId: string) => void;
  refreshKey?: number;
  /** Monitoring's list: the details shown from the start. */
  open?: boolean;
  /** What shows with nothing to see. */
  empty?: ReactNode;
}) {
  const [unread, setUnread] = useState<NotificationRecord[]>([]);
  const [expanded, setExpanded] = useState(open);
  const [revoked, setRevoked] = useState<Record<string, ReactNode>>({});
  // A sign-in started here and not seen through yet: looked at more often (SIGNIN_POLL_MS).
  const [waiting, setWaiting] = useState(false);

  const load = useCallback(async () => {
    try {
      const list = await api.getNotifications(true);
      // An agent's usage limit and what was scheduled are LimitBanner's: a decision, not a review.
      const shown = list.notifications.filter((n) => !isLimitNotice(n));
      setUnread(shown);
      if (!shown.some(hasSignin)) setWaiting(false);
    } catch {
      // The banner is a convenience; a backend hiccup must not break the page.
    }
  }, []);

  useEffect(() => {
    void load();
    const interval = setInterval(() => void load(), waiting ? SIGNIN_POLL_MS : POLL_MS);
    return () => clearInterval(interval);
  }, [load, refreshKey, waiting]);

  useEffect(() => {
    if (!waiting) return;
    const timeout = setTimeout(() => setWaiting(false), SIGNIN_WAIT_MS);
    return () => clearTimeout(timeout);
  }, [waiting]);

  // Back from the sign-in tab: looked at again at once.
  useEffect(() => {
    const back = () => { if (document.visibilityState === 'visible') void load(); };
    window.addEventListener('focus', back);
    document.addEventListener('visibilitychange', back);
    return () => {
      window.removeEventListener('focus', back);
      document.removeEventListener('visibilitychange', back);
    };
  }, [load]);

  if (unread.length === 0) return <>{empty}</>;

  const dismiss = async (ids?: string[]) => {
    try {
      const list = await api.markNotificationsRead(ids);
      setUnread(list.notifications.filter((n) => !n.read && !isLimitNotice(n)));
    } catch {
      // Leave the banner up rather than pretend it was acknowledged.
    }
  };

  // The same action as Permissions → Revoke AWS session: renewal stops, the
  // credential files go; copies issued so far stay valid until they expire.
  const revoke = async (sessionId: string) => {
    if (!window.confirm(`Revoke the AWS credentials of ${sessionId}? The container keeps running without AWS access. Copies already issued stay valid until they expire (30 minutes at most), except on a cactus role, where they are revoked.`)) return;
    try {
      const result = await api.revokeCredentials(sessionId);
      setRevoked({ ...revoked, [sessionId]: result.warnings.length ? `Revoked, with warnings: ${result.warnings.join('; ')}` : 'Revoked.' });
    } catch (e) {
      setRevoked({ ...revoked, [sessionId]: `Not revoked: ${(e as Error).message}` });
    }
  };

  // A session started from the Web UI (or the extension's server) stops from here; one from a terminal, there.
  const stop = async (sessionId: string) => {
    if (!window.confirm(`Stop session ${sessionId}? Its container is removed and its credentials deleted.`)) return;
    try {
      await api.stopSession(sessionId);
      setRevoked({ ...revoked, [sessionId]: 'Stopped.' });
    } catch (e) {
      setRevoked({ ...revoked, [sessionId]: `Not stopped (a session started from a terminal is stopped there, or with cactus stop): ${(e as Error).message}` });
    }
  };

  // An SSO login ending: `aws sso login` on the host, approved in a new tab; the session renews on its
  // own and takes the reminder down, which then leaves this banner (looked at often until then).
  const signin = async (n: NotificationRecord) => {
    const profile = n.details?.profile;
    if (!profile) return;
    try {
      const started = await api.startSignin(profile);
      if (started.url.startsWith('https://')) window.open(started.url, '_blank', 'noopener,noreferrer');
      setWaiting(true);
      setRevoked({
        ...revoked,
        [n.id]: (
          <span data-testid="signin-pending" style={s.muted}>
            {started.code ? 'Approve the sign-in in the new tab with the code ' : 'Approve the sign-in in the new tab'}
            {started.code && (
              <strong data-testid="signin-code" style={{ ...s.mono, fontSize: 18, color: colors.text, letterSpacing: 1 }}>
                {started.code}
              </strong>
            )}
            : this goes once you have signed in.
          </span>
        ),
      });
    } catch (e) {
      setRevoked({ ...revoked, [n.id]: `Not started: ${(e as Error).message}` });
    }
  };

  const worst = unread.reduce((a, b) => (b.severity === 'critical' ? b : a), unread[0]);
  const accent = SEVERITY_COLOR[worst.severity] ?? colors.primary;

  return (
    <div data-testid="notification-banner" style={{ ...s.card, borderLeft: `4px solid ${accent}`, marginBottom: 16 }}>
      <div style={{ ...s.row, justifyContent: 'space-between' }}>
        <div style={{ minWidth: 0 }}>
          <strong style={{ color: accent }}>
            {unread.length === 1 ? worst.title : `${unread.length} sessions need a look`}
          </strong>
          <div style={s.muted}>
            {unread.length === 1
              ? `${worst.session_id} · ${formatDate(worst.time)}`
              : unread.every((n) => (n.kind ?? 'report') === 'report')
                ? 'The activity analysis found dangerous actions or security problems.'
                : 'Alerts and reminders from your sessions: open the details.'}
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
                  {hasSignin(n) ? (
                    revoked[n.id]
                      ? (typeof revoked[n.id] === 'string' ? <span style={s.muted}>{revoked[n.id]}</span> : revoked[n.id])
                      : <Button kind="primary" onClick={() => void signin(n)}>Sign in</Button>
                  ) : n.kind === 'budget' ? (
                    revoked[n.session_id]
                      ? <span style={s.muted}>{revoked[n.session_id]}</span>
                      : <>
                          {n.actions?.includes('stop') && <Button kind="danger" onClick={() => void stop(n.session_id)}>Stop session</Button>}
                          {n.actions?.includes('revoke') && <Button onClick={() => void revoke(n.session_id)}>Revoke AWS session</Button>}
                        </>
                  ) : n.kind === 'monitor' ? (
                    revoked[n.session_id]
                      ? <span style={s.muted}>{revoked[n.session_id]}</span>
                      : <>
                          <Button kind="danger" onClick={() => void revoke(n.session_id)}>Revoke AWS session</Button>
                          <Button onClick={() => { window.location.hash = '#/permissions'; }}>Permissions</Button>
                        </>
                  ) : onOpenReports && (n.kind ?? 'report') === 'report' && (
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
