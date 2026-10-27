/**
 * When something should happen: now, or (ticked "Schedule") at a time. An
 * agent resumed after its usage limit, a remote session continued, an
 * instruction to a running session, a new session started later. The
 * suggested time (the limit's reset) comes first, then a few offsets and a
 * date and time; the server reads the same words the CLI and the phone take
 * (HH:MM, +2h, now, an ISO time: src/limits.py parse_when).
 */

import { useState } from 'react';

import { Button, Modal, colors, s, shortTime } from '../ui';

export interface WhenChoice {
  /** null: now. */
  at: string | null;
  task: string;
}

/** What a picked time reads as on a button: "now", "in 3h", "at 14:30". */
export function whenLabel(at: string | null): string {
  if (!at) return 'now';
  return at.startsWith('+') ? at.replace('+', 'in ') : `at ${shortTime(at)}`;
}

export function WhenPicker({ title, intro, suggested, suggestedLabel, allowNow = true, withTask, taskPlaceholder, confirmLabel, busy, error, onConfirm, onClose }: {
  title: string;
  intro?: React.ReactNode;
  /** The time to offer first (UTC ISO), e.g. when the limit resets: the tick starts on, with it picked. */
  suggested?: string | null;
  suggestedLabel?: string;
  allowNow?: boolean;
  /** Ask for an instruction too (a remote session continued). */
  withTask?: boolean;
  taskPlaceholder?: string;
  confirmLabel: (choice: string) => string;
  busy?: boolean;
  error?: string | null;
  onConfirm: (choice: WhenChoice) => void;
  onClose: () => void;
}) {
  const [later, setLater] = useState(!allowNow || !!suggested);
  const [at, setAt] = useState(suggested || '+1h');
  const [task, setTask] = useState('');
  const picked = later ? at || null : null;
  return (
    <Modal title={title} onClose={onClose} width={540}>
      {intro && <div style={{ ...s.muted, marginBottom: 12 }}>{intro}</div>}
      {withTask && (
        <textarea aria-label="Instruction" style={{ ...s.input, minHeight: 72, resize: 'vertical', marginBottom: 10 }} value={task}
          placeholder={taskPlaceholder ?? 'Leave empty: carry on where it left off'} onChange={(e) => setTask(e.target.value)} />
      )}
      <ScheduleToggle on={later} onToggle={allowNow ? setLater : undefined} value={at} onChange={setAt}
        suggested={suggested} suggestedLabel={suggestedLabel} />
      {error && <div style={{ ...s.error, marginTop: 10 }}>{error}</div>}
      <div style={{ ...s.row, justifyContent: 'flex-end', marginTop: 14 }}>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button kind="primary" disabled={busy || (later && !at)} onClick={() => onConfirm({ at: picked, task: task.trim() })}>
          {busy ? 'Saving…' : confirmLabel(whenLabel(picked))}
        </Button>
      </div>
    </Modal>
  );
}

/**
 * A "Schedule" tick, and the time once it is ticked (WhenField), on one line.
 * Without `onToggle` the time is always asked (nothing to do now).
 */
export function ScheduleToggle({ on, onToggle, value, onChange, suggested, suggestedLabel, label = 'Schedule' }: {
  on: boolean;
  onToggle?: (on: boolean) => void;
  value: string;
  onChange: (at: string) => void;
  suggested?: string | null;
  suggestedLabel?: string;
  label?: string;
}) {
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 12px', minHeight: 34 }}>
      {onToggle ? (
        <label style={{ ...s.row, gap: 6, cursor: 'pointer', fontSize: 13, fontWeight: 600 }}>
          <input type="checkbox" checked={on} onChange={(e) => onToggle(e.target.checked)} />
          <span>{label}</span>
        </label>
      ) : <span style={{ fontSize: 13, fontWeight: 600, color: colors.muted }}>When</span>}
      {on && <WhenField value={value} onChange={onChange} label={label} suggested={suggested} suggestedLabel={suggestedLabel} />}
    </div>
  );
}

const chip: React.CSSProperties = {
  padding: '4px 10px', borderRadius: 999, border: `1px solid ${colors.borderStrong}`, background: 'transparent',
  color: colors.text, fontSize: 12.5, fontWeight: 600, cursor: 'pointer', fontFamily: 'inherit', whiteSpace: 'nowrap',
};
const chipOn: React.CSSProperties = { borderColor: colors.primary, backgroundColor: colors.primaryBg, color: colors.primary };

/**
 * When, inside a form: the suggested time, a few offsets, or a date and time
 * in this computer's zone, up to the schedule's horizon (8 days,
 * src/schedule.py). `value` is what the server reads (+1h, an ISO time, or
 * 2026-10-20T07:30); '' until a time is picked.
 */
export function WhenField({ value, onChange, label = 'When', suggested, suggestedLabel }: {
  value: string;
  onChange: (at: string) => void;
  label?: string;
  suggested?: string | null;
  suggestedLabel?: string;
}) {
  const offsets = [
    ...(suggested ? [{ at: suggested, label: `${suggestedLabel ?? 'Suggested'} · ${shortTime(suggested)}` }] : []),
    { at: '+1h', label: 'In 1 hour' }, { at: '+3h', label: 'In 3 hours' },
  ];
  const custom = !offsets.some((o) => o.at === value);
  const local = (d: Date) => new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
  const now = new Date();
  return (
    <div role="radiogroup" aria-label={label} style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 }}>
      {offsets.map((o) => (
        <button key={o.at} type="button" role="radio" aria-checked={value === o.at} onClick={() => onChange(o.at)}
          style={{ ...chip, ...(value === o.at ? chipOn : {}) }}>{o.label}</button>
      ))}
      <input type="datetime-local" aria-label="Date and time" value={custom ? value : ''}
        min={local(now)} max={local(new Date(now.getTime() + 8 * 86_400_000))}
        onChange={(e) => onChange(e.target.value)}
        style={{ ...s.input, width: 'auto', padding: '3px 8px', fontSize: 12.5, ...(custom && value ? { borderColor: colors.primary } : {}) }} />
    </div>
  );
}
