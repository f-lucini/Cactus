/**
 * When something should happen: an agent resumed after its usage limit, a
 * remote session continued on its instance. The suggested time (the limit's
 * reset) comes first, then a few offsets and a time of day; the server reads
 * the same words the CLI and the phone take (HH:MM, +2h, now, an ISO time:
 * src/limits.py parse_when).
 */

import { useState } from 'react';

import { Button, Modal, colors, s, shortTime } from '../ui';

export interface WhenChoice {
  /** null: now. */
  at: string | null;
  task: string;
}

export function WhenPicker({ title, intro, suggested, suggestedLabel, allowNow = true, withTask, taskPlaceholder, confirmLabel, busy, error, onConfirm, onClose }: {
  title: string;
  intro?: React.ReactNode;
  /** The time to offer first (UTC ISO), e.g. when the limit resets. */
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
  const options: { key: string; label: string; at: string | null }[] = [];
  if (suggested) options.push({ key: 'suggested', label: `${suggestedLabel ?? 'Suggested'} · ${shortTime(suggested)}`, at: suggested });
  if (allowNow) options.push({ key: 'now', label: 'Now', at: null });
  options.push({ key: '+1h', label: 'In 1 hour', at: '+1h' }, { key: '+3h', label: 'In 3 hours', at: '+3h' });
  const [choice, setChoice] = useState(options[0].key);
  const [time, setTime] = useState('');
  const [task, setTask] = useState('');
  const custom = choice === 'time';
  const picked = custom ? (time || null) : options.find((o) => o.key === choice)?.at ?? null;
  const label = custom ? (time ? `at ${time}` : 'at a time') : choice === 'now' ? 'now' : choice === 'suggested' ? `at ${shortTime(suggested)}` : choice.replace('+', 'in ');
  return (
    <Modal title={title} onClose={onClose} width={540}>
      {intro && <div style={{ ...s.muted, marginBottom: 12 }}>{intro}</div>}
      <div role="radiogroup" aria-label="When" style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 12 }}>
        {options.map((o) => (
          <button key={o.key} type="button" role="radio" aria-checked={choice === o.key} onClick={() => setChoice(o.key)}
            style={{ ...chip, ...(choice === o.key ? chipOn : {}) }}>{o.label}</button>
        ))}
        <button type="button" role="radio" aria-checked={custom} onClick={() => setChoice('time')}
          style={{ ...chip, ...(custom ? chipOn : {}) }}>At a time…</button>
      </div>
      {custom && (
        <label style={{ ...s.row, gap: 10, marginBottom: 12, fontSize: 13 }}>
          <span style={{ color: colors.muted }}>Time of day</span>
          <input type="time" aria-label="Time of day" value={time} onChange={(e) => setTime(e.target.value)}
            style={{ ...s.input, width: 140 }} />
          <span style={s.hint}>today, or tomorrow once it has passed</span>
        </label>
      )}
      {withTask && (
        <textarea aria-label="Instruction" style={{ ...s.input, minHeight: 80, resize: 'vertical', marginBottom: 6 }} value={task}
          placeholder={taskPlaceholder ?? 'Leave empty: carry on where it left off'} onChange={(e) => setTask(e.target.value)} />
      )}
      {error && <div style={{ ...s.error, marginTop: 6 }}>{error}</div>}
      <div style={{ ...s.row, justifyContent: 'flex-end', marginTop: 10 }}>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button kind="primary" disabled={busy || (custom && !time)} onClick={() => onConfirm({ at: picked, task: task.trim() })}>
          {busy ? 'Saving…' : confirmLabel(label)}
        </Button>
      </div>
    </Modal>
  );
}

const chip: React.CSSProperties = {
  padding: '6px 12px', borderRadius: 999, border: `1px solid ${colors.borderStrong}`, background: 'transparent',
  color: colors.text, fontSize: 13, fontWeight: 600, cursor: 'pointer', fontFamily: 'inherit',
};
const chipOn: React.CSSProperties = { borderColor: colors.primary, backgroundColor: colors.primaryBg, color: colors.primary };

/**
 * When, inside a form (a session started later, an instruction for later): a
 * few offsets, or a date and time in this computer's zone, up to the
 * schedule's horizon (8 days, src/schedule.py). `value` is what the server
 * reads (+1h, or 2026-10-20T07:30); '' until a time is picked.
 */
export function WhenField({ value, onChange, label = 'When' }: { value: string; onChange: (at: string) => void; label?: string }) {
  const offsets = [{ at: '+1h', label: 'In 1 hour' }, { at: '+3h', label: 'In 3 hours' }];
  const custom = !offsets.some((o) => o.at === value);
  const local = (d: Date) => new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
  const now = new Date();
  return (
    <div role="radiogroup" aria-label={label} style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
      {offsets.map((o) => (
        <button key={o.at} type="button" role="radio" aria-checked={value === o.at} onClick={() => onChange(o.at)}
          style={{ ...chip, ...(value === o.at ? chipOn : {}) }}>{o.label}</button>
      ))}
      <input type="datetime-local" aria-label="Date and time" value={custom ? value : ''}
        min={local(now)} max={local(new Date(now.getTime() + 8 * 86_400_000))}
        onChange={(e) => onChange(e.target.value)}
        style={{ ...s.input, width: 'auto', minWidth: 200, padding: '5px 10px', ...(custom && value ? { borderColor: colors.primary } : {}) }} />
    </div>
  );
}
