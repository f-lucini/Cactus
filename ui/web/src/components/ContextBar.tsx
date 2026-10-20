/**
 * The bar under a page's title: the few settings of that page changed most
 * often, each a button showing its value. A choice is saved at once to the
 * file being edited (configStore's quickSet), and the note that says so
 * offers to undo it. Everything else is in the page's Configure tab.
 */

import { useEffect, useId, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import { useConfig } from '../configStore';
import { setPath, type Data } from '../configData';
import { colors, s } from '../ui';

export interface BarOption { value: string; label: string }

export interface BarItem {
  key: string;
  label: string;
  /** The value that applies: one option's, or several (multi). */
  value: string | string[];
  options: BarOption[];
  /** Several options at once (the agents): each ticked or not. */
  multi?: boolean;
  /** The file's mapping with the choice written in. */
  apply: (data: Data, value: string | string[]) => Data;
}

/** An item that writes its value at `path`, turned into the key's own type by `parse`. */
export function pathItem(key: string, label: string, path: string[], value: unknown, options: BarOption[],
                         parse: (v: string) => unknown = (v) => v): BarItem {
  const current = value == null ? '' : String(value);
  // A value the presets do not have (a number set in the file) is listed too, so the bar shows it.
  const all = current && !options.some((o) => o.value === current) ? [...options, { value: current, label: current }] : options;
  return { key, label, value: current, options: all, apply: (d, v) => setPath(d, path, parse(String(v))) };
}

export const ON_OFF: BarOption[] = [{ value: 'true', label: 'On' }, { value: 'false', label: 'Off' }];
export const toBool = (v: string) => v === 'true';
export const toNumber = (v: string) => (v === '' ? undefined : Number(v));

export function ContextBar({ items, label }: { items: BarItem[]; label: string }) {
  const store = useConfig();
  const [open, setOpen] = useState<string | null>(null);
  const [note, setNote] = useState<{ text: string; before: Data | null; error?: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const bar = useRef<HTMLDivElement>(null);
  const file = store.target ? `${store.target}.yaml` : 'cactus.yaml';
  const baseId = useId();
  const chipId = (key: string) => `${baseId}-${key}`;

  // A click elsewhere or Escape closes the open list.
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => { if (!bar.current?.contains(e.target as Node)) setOpen(null); };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      e.preventDefault();
      document.getElementById(chipId(open))?.focus();
      setOpen(null);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey); };
  });

  // The note goes after a while; an error stays until the next change.
  useEffect(() => {
    if (!note || note.error) return;
    const timer = window.setTimeout(() => setNote(null), 10_000);
    return () => window.clearTimeout(timer);
  }, [note]);

  const choose = async (item: BarItem, value: string | string[]) => {
    if (!item.multi) setOpen(null);
    setBusy(true);
    try {
      const before = await store.quickSet((d) => item.apply(d, value));
      setNote({ text: `${item.label} saved to ${file}`, before });
    } catch (e) {
      setNote({ text: e instanceof Error ? e.message : String(e), before: null, error: true });
    } finally {
      setBusy(false);
    }
  };

  const undo = async () => {
    if (!note?.before) return;
    setBusy(true);
    try {
      await store.restore(note.before);
      setNote(null);
    } catch (e) {
      setNote({ text: e instanceof Error ? e.message : String(e), before: null, error: true });
    } finally {
      setBusy(false);
    }
  };

  if (!store.config || items.length === 0) return null;

  // Arrow keys move between a list's options, Home and End to its ends.
  const moveFocus = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    const options = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>('[role=option]'));
    const at = options.indexOf(document.activeElement as HTMLButtonElement);
    const next = e.key === 'ArrowDown' ? at + 1 : e.key === 'ArrowUp' ? at - 1 : e.key === 'Home' ? 0 : e.key === 'End' ? options.length - 1 : null;
    if (next === null) return;
    e.preventDefault();
    options[(next + options.length) % options.length]?.focus();
  };

  return (
    <div ref={bar} role="group" aria-label={label} style={styles.bar}>
      {items.map((item) => {
        const values = Array.isArray(item.value) ? item.value : [item.value];
        const shown = values.length === 0 ? 'None'
          : values.map((v) => item.options.find((o) => o.value === v)?.label ?? v).join(', ');
        const isOpen = open === item.key;
        return (
          <div key={item.key} style={{ position: 'relative' }}>
            <button id={chipId(item.key)} type="button" aria-haspopup="listbox" aria-expanded={isOpen} disabled={busy}
              onClick={() => setOpen(isOpen ? null : item.key)} style={{ ...styles.chip, ...(isOpen ? styles.chipOpen : {}) }}>
              <span style={styles.chipLabel}>{item.label}</span>
              <span style={styles.chipValue}>{shown}<span aria-hidden style={styles.caret}>▾</span></span>
            </button>
            {isOpen && (
              <div role="listbox" aria-label={item.label} aria-multiselectable={item.multi || undefined} style={styles.list}
                onKeyDown={moveFocus}>
                {item.options.map((o, i) => {
                  const on = values.includes(o.value);
                  // Focus starts on the value chosen (the first of several), else on the first option.
                  const first = values.length ? o.value === values[0] : i === 0;
                  return (
                    <button key={o.value} type="button" role="option" aria-selected={on} autoFocus={first}
                      style={{ ...styles.option, ...(on ? styles.optionOn : {}) }}
                      onClick={() => {
                        if (!item.multi) { if (!on) void choose(item, o.value); else setOpen(null); return; }
                        void choose(item, on ? values.filter((v) => v !== o.value) : [...values, o.value]);
                      }}>
                      <span aria-hidden style={{ width: 14, display: 'inline-block' }}>{on ? '✓' : ''}</span>{o.label}
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        );
      })}
      <div style={styles.end}>
        {note && (
          <div role="status" style={{ ...styles.note, ...(note.error ? styles.noteError : {}) }}>
            <span>{note.error ? note.text : `✓ ${note.text}`}</span>
            {note.before && <button type="button" onClick={() => void undo()} disabled={busy} style={styles.undo}>Undo</button>}
          </div>
        )}
      </div>
    </div>
  );
}

const styles: Record<string, CSSProperties> = {
  bar: {
    display: 'flex', flexWrap: 'wrap', alignItems: 'stretch', gap: 6, padding: 8, marginBottom: 16,
    backgroundColor: colors.surface, border: `1px solid ${colors.border}`, borderRadius: 12, boxShadow: colors.shadow,
  },
  chip: {
    display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 1, minHeight: 44, padding: '5px 12px',
    borderRadius: 8, border: '1px solid transparent', backgroundColor: colors.bg, color: colors.text, cursor: 'pointer',
    fontFamily: 'inherit', textAlign: 'left',
  },
  chipOpen: { border: `1px solid ${colors.primary}`, backgroundColor: colors.primaryBg },
  chipLabel: { fontSize: 11, fontWeight: 600, color: colors.muted, whiteSpace: 'nowrap' },
  chipValue: { display: 'flex', alignItems: 'center', gap: 6, fontSize: 13.5, fontWeight: 600, whiteSpace: 'nowrap' },
  caret: { fontSize: 10, color: colors.faint },
  list: {
    position: 'absolute', top: 'calc(100% + 6px)', left: 0, zIndex: 20, minWidth: 200, display: 'flex', flexDirection: 'column',
    padding: 4, backgroundColor: colors.surfaceRaised, border: `1px solid ${colors.borderStrong}`, borderRadius: 10,
    boxShadow: colors.shadowRaised,
  },
  option: {
    display: 'flex', alignItems: 'center', gap: 6, minHeight: 36, padding: '6px 10px', border: 'none', borderRadius: 6,
    backgroundColor: 'transparent', color: colors.text, fontFamily: 'inherit', fontSize: 13.5, textAlign: 'left', cursor: 'pointer',
    whiteSpace: 'nowrap',
  },
  optionOn: { color: colors.primary, fontWeight: 600, backgroundColor: colors.primaryBg },
  end: { flex: '1 1 160px', display: 'flex', alignItems: 'center', justifyContent: 'flex-end', minWidth: 0 },
  note: {
    display: 'flex', alignItems: 'center', gap: 8, padding: '4px 4px 4px 10px', borderRadius: 8, fontSize: 12.5,
    fontWeight: 600, color: colors.success, backgroundColor: colors.primaryBg,
  },
  noteError: { ...s.error, margin: 0, padding: '6px 10px', fontWeight: 500 },
  undo: {
    border: 'none', borderRadius: 6, padding: '4px 10px', backgroundColor: colors.surface, color: colors.primary,
    fontFamily: 'inherit', fontSize: 12.5, fontWeight: 700, cursor: 'pointer',
  },
};
