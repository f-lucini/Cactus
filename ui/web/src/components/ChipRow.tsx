/**
 * A start panel's summary of what the page's bar holds (the agents, the
 * editor, the instance...): one compact line of chips, each its value, each a
 * list to change it for this session only. The same choices as the bar
 * (ContextBar), in less room: the panel opens with what the bar chose.
 */

import { useEffect, useId, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import type { BarOption } from './ContextBar';
import { colors } from '../ui';

export interface Chip {
  key: string;
  label: string;
  value: string | string[];
  options: BarOption[];
  /** Several options at once (the agents). */
  multi?: boolean;
  /** Differs from the config: marked. */
  changed?: boolean;
  /** What a multi choice shows when nothing is ticked. */
  none?: string;
  /** The option the config gives, tagged in the list. */
  configValue?: string;
  /** Why it cannot change (Kiro attaches over SSH only): shown, not a list. */
  fixed?: string;
  onChoose: (value: string | string[]) => void;
}

export function ChipRow({ chips, label }: { chips: Chip[]; label: string }) {
  const [open, setOpen] = useState<string | null>(null);
  const row = useRef<HTMLDivElement>(null);
  const baseId = useId();
  const chipId = (key: string) => `${baseId}-${key}`;

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => { if (!row.current?.contains(e.target as Node)) setOpen(null); };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  });

  // Escape closes the list only: handled here, before the panel's own listener on the document sees it.
  const onEscape = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key !== 'Escape' || !open) return;
    e.preventDefault();
    document.getElementById(chipId(open))?.focus();
    setOpen(null);
  };

  const moveFocus = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    const options = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>('[role=option]'));
    const at = options.indexOf(document.activeElement as HTMLButtonElement);
    const next = e.key === 'ArrowDown' ? at + 1 : e.key === 'ArrowUp' ? at - 1 : e.key === 'Home' ? 0 : e.key === 'End' ? options.length - 1 : null;
    if (next === null) return;
    e.preventDefault();
    options[(next + options.length) % options.length]?.focus();
  };

  return (
    <div ref={row} role="group" aria-label={label} className="chip-row" style={styles.row} onKeyDown={onEscape}>
      {chips.map((chip) => {
        const values = Array.isArray(chip.value) ? chip.value : [chip.value];
        const shown = values.length === 0 ? (chip.none ?? 'None')
          : values.map((v) => chip.options.find((o) => o.value === v)?.label ?? v).join(', ');
        const isOpen = open === chip.key;
        return (
          <div key={chip.key} style={{ position: 'relative', minWidth: 0 }}>
            <button id={chipId(chip.key)} type="button" aria-haspopup={chip.fixed ? undefined : 'listbox'}
              aria-expanded={chip.fixed ? undefined : isOpen} title={chip.fixed ?? (chip.changed ? 'Not the config\'s value' : undefined)}
              onClick={() => !chip.fixed && setOpen(isOpen ? null : chip.key)}
              className="chip" style={{ ...styles.chip, ...(isOpen ? styles.chipOpen : {}), ...(chip.fixed ? styles.chipFixed : {}) }}>
              <span style={styles.label}>{chip.label}</span>
              <span style={styles.value}>
                {shown}
                {chip.changed && <span style={styles.dot}><span className="sr-only">(changed)</span></span>}
                {!chip.fixed && <span aria-hidden style={styles.caret}>▾</span>}
              </span>
            </button>
            {isOpen && (
              <div role="listbox" aria-label={chip.label} aria-multiselectable={chip.multi || undefined} style={styles.list} onKeyDown={moveFocus}>
                {chip.options.map((o, i) => {
                  const on = values.includes(o.value);
                  const first = values.length ? o.value === values[0] : i === 0;
                  return (
                    <button key={o.value} type="button" role="option" aria-selected={on} autoFocus={first}
                      style={{ ...styles.option, ...(on ? styles.optionOn : {}) }}
                      onClick={() => {
                        if (!chip.multi) { setOpen(null); if (!on) chip.onChoose(o.value); return; }
                        chip.onChoose(on ? values.filter((v) => v !== o.value) : [...values, o.value]);
                      }}>
                      <span aria-hidden style={{ width: 14, display: 'inline-block' }}>{on ? '✓' : ''}</span>{o.label}
                      {o.value === chip.configValue && <span style={styles.tag}>config</span>}
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

const styles: Record<string, CSSProperties> = {
  row: {
    display: 'flex', flexWrap: 'wrap', gap: 4, padding: 4, borderRadius: 10,
    backgroundColor: colors.bg, border: `1px solid ${colors.border}`,
  },
  chip: {
    display: 'inline-flex', alignItems: 'baseline', gap: 6, maxWidth: '100%', minHeight: 32, padding: '5px 10px',
    borderRadius: 7, border: '1px solid transparent', backgroundColor: 'transparent', color: colors.text,
    fontFamily: 'inherit', fontSize: 13, cursor: 'pointer', whiteSpace: 'nowrap',
  },
  chipOpen: { border: `1px solid ${colors.primary}`, backgroundColor: colors.primaryBg },
  chipFixed: { cursor: 'default' },
  label: { fontSize: 11.5, fontWeight: 600, color: colors.faint },
  value: { display: 'inline-flex', alignItems: 'center', gap: 5, fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis' },
  dot: { width: 6, height: 6, borderRadius: 999, backgroundColor: colors.warning, flexShrink: 0 },
  caret: { fontSize: 9, color: colors.faint },
  list: {
    position: 'absolute', top: 'calc(100% + 4px)', left: 0, zIndex: 20, minWidth: 190, display: 'flex', flexDirection: 'column',
    padding: 4, backgroundColor: colors.surfaceRaised, border: `1px solid ${colors.borderStrong}`, borderRadius: 10,
    boxShadow: colors.shadowRaised,
  },
  option: {
    display: 'flex', alignItems: 'center', gap: 6, minHeight: 34, padding: '6px 10px', border: 'none', borderRadius: 6,
    backgroundColor: 'transparent', color: colors.text, fontFamily: 'inherit', fontSize: 13.5, textAlign: 'left', cursor: 'pointer',
    whiteSpace: 'nowrap',
  },
  optionOn: { color: colors.primary, fontWeight: 600, backgroundColor: colors.primaryBg },
  tag: { marginLeft: 'auto', paddingLeft: 12, fontSize: 11, fontWeight: 600, color: colors.faint },
};
