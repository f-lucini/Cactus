/**
 * The agents stopped at their plan's usage limit, and what was scheduled
 * around it (src/limits.py, src/schedule.py): told apart from the security
 * notifications (NotificationBanner), since they ask for a decision, not a
 * review. A local session's limit offers to resume it when the limit resets,
 * at another time, or not at all; one resumed by itself (resume.local) can be
 * moved or cancelled. A resume's or a scheduled continuation's outcome is a
 * line to read and dismiss.
 */

import { useCallback, useEffect, useState, type ReactNode } from 'react';

import * as api from '../api';
import type { NotificationRecord } from '../types';
import { Button, Pill, baseName, colors, s, shortTime } from '../ui';
import { WhenPicker } from './WhenPicker';

const KINDS = new Set(['limit', 'resume', 'schedule']);
const POLL_MS = 20_000;
const AGENTS: Record<string, string> = { 'claude-code': 'Claude Code', codex: 'Codex' };

export function isLimitNotice(n: NotificationRecord): boolean {
  return KINDS.has(n.kind ?? '');
}

export function LimitBanner({ refreshKey = 0, empty = null }: { refreshKey?: number; empty?: ReactNode }) {
  const [notes, setNotes] = useState<NotificationRecord[]>([]);
  const [done, setDone] = useState<Record<string, string>>({});
  const [picking, setPicking] = useState<NotificationRecord | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const list = await api.getNotifications(true);
      setNotes(list.notifications.filter(isLimitNotice));
    } catch {
      // A convenience: the session's details say the same.
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [load, refreshKey]);

  if (notes.length === 0) return <>{empty}</>;

  const dismiss = async (ids: string[]) => {
    try {
      await api.markNotificationsRead(ids);
    } finally {
      void load();
    }
  };

  const resume = async (n: NotificationRecord, action: 'schedule' | 'now' | 'cancel', at?: string | null) => {
    setBusy(true);
    setError(null);
    try {
      const outcome = await api.resumeSession(n.session_id, action, at);
      setDone((d) => ({ ...d, [n.id]: action === 'cancel' ? 'Resume cancelled.' : action === 'now' ? 'Resuming now.'
        : `Resumes at ${outcome.local ?? shortTime(at)}.` }));
      setPicking(null);
      await api.markNotificationsRead([n.id]);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div data-testid="limit-banner" style={{ ...s.card, borderLeft: `4px solid ${colors.info}`, marginBottom: 16, padding: '12px 16px' }}>
      {notes.map((n, i) => {
        const auto = n.actions?.includes('resume-cancel');
        const at = n.details?.resume_at;
        return (
          <div key={n.id} style={{ display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'center', justifyContent: 'space-between',
            padding: '8px 0', borderTop: i ? `1px solid ${colors.border}` : undefined }}>
            <div style={{ minWidth: 0, flex: '1 1 380px' }}>
              <div style={{ ...s.row, flexWrap: 'wrap', gap: 8 }}>
                <Pill tone={n.kind === 'limit' ? 'info' : n.severity === 'info' ? 'success' : 'warning'}>
                  {n.kind === 'limit' ? 'usage limit' : n.kind === 'resume' ? 'resumed' : 'scheduled'}
                </Pill>
                <strong style={{ fontSize: 14 }}>{n.title}</strong>
                {n.workspace && <span style={{ fontSize: 12.5, color: colors.muted }}>{baseName(n.workspace)}</span>}
              </div>
              <div style={{ ...s.hint, marginTop: 4 }}>
                {done[n.id] ?? (n.reasons.filter((r) => !r.startsWith('Resume it at') && !r.includes('Answer in the Web UI')).join(' '))}
              </div>
            </div>
            <div style={{ ...s.row, flexWrap: 'wrap' }}>
              {n.kind === 'limit' && !done[n.id] && (auto ? (
                <>
                  <Button small onClick={() => setPicking(n)}>Move…</Button>
                  <Button small kind="danger" disabled={busy} onClick={() => void resume(n, 'cancel')}>Cancel resume</Button>
                  <Button small kind="primary" onClick={() => void dismiss([n.id])}>Keep {at ? shortTime(at) : ''}</Button>
                </>
              ) : (
                <>
                  <Button small kind="primary" disabled={busy || !at} onClick={() => void resume(n, 'schedule', at)}>
                    Resume at {shortTime(at)}
                  </Button>
                  <Button small onClick={() => setPicking(n)}>Other time…</Button>
                  <Button small kind="link" onClick={() => void dismiss([n.id])}>Not now</Button>
                </>
              ))}
              {(n.kind !== 'limit' || done[n.id]) && <Button small onClick={() => void dismiss([n.id])}>Dismiss</Button>}
            </div>
          </div>
        );
      })}
      {error && <div style={{ ...s.error, marginTop: 8, marginBottom: 0 }}>{error}</div>}
      {picking && (
        <WhenPicker
          title={`Resume ${AGENTS[picking.details?.agent ?? ''] ?? 'the agent'}`}
          intro={<>It resumes in {baseName(picking.workspace)}'s container, in the same conversation, with the instruction of <code style={s.mono}>resume.message</code>. Open the conversation in the editor to see it.</>}
          suggested={picking.details?.resume_at} suggestedLabel="When the limit resets"
          confirmLabel={(when) => `Resume ${when}`} busy={busy} error={error}
          onConfirm={(choice) => void resume(picking, choice.at === null ? 'now' : 'schedule', choice.at)}
          onClose={() => { setPicking(null); setError(null); }}
        />
      )}
    </div>
  );
}
