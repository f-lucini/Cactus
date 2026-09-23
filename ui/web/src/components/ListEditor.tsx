/**
 * A list of ids as chips: the `fixed` ones (what every container has, or the
 * config's own entries) are shown but cannot be removed; `value` holds the
 * ones the user adds here. Used for VS Code extensions and image tools.
 */

import { useState, type CSSProperties } from 'react';
import { Button, colors, s } from '../ui';

export function ListEditor({
  fixed,
  fixedTitle,
  value,
  onChange,
  placeholder,
  pattern,
  hint,
  emptyLabel = 'none',
}: {
  fixed: string[];
  fixedTitle?: string;
  /** Shown when there is nothing in the list. */
  emptyLabel?: string;
  value: string[];
  onChange: (v: string[]) => void;
  placeholder: string;
  pattern: RegExp;
  hint?: string;
}) {
  const [draft, setDraft] = useState('');
  const [error, setError] = useState<string | null>(null);

  const add = () => {
    const items = draft.split(/[\s,]+/).map((x) => x.trim()).filter(Boolean);
    if (items.length === 0) return;
    const bad = items.find((x) => !pattern.test(x));
    if (bad) {
      setError(`"${bad}" is not valid here (${hint || 'see the placeholder'})`);
      return;
    }
    const next = [...value];
    for (const item of items) if (!fixed.includes(item) && !next.includes(item)) next.push(item);
    onChange(next);
    setDraft('');
    setError(null);
  };

  return (
    <div>
      <div style={styles.chips}>
        {fixed.map((x) => (
          <span key={x} style={{ ...styles.chip, ...styles.chipFixed }} title={fixedTitle || 'Always included'}>
            <LockIcon /> {x}
          </span>
        ))}
        {value.map((x) => (
          <span key={x} style={styles.chip}>
            {x}
            <button type="button" aria-label={`Remove ${x}`} onClick={() => onChange(value.filter((v) => v !== x))} style={styles.remove}>
              ✕
            </button>
          </span>
        ))}
        {fixed.length === 0 && value.length === 0 && <span style={s.muted}>{emptyLabel}</span>}
      </div>
      <div style={{ ...s.row, marginTop: 6 }}>
        <input
          style={{ ...s.input, ...s.mono }}
          placeholder={placeholder}
          value={draft}
          onChange={(e) => { setDraft(e.target.value); setError(null); }}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              add();
            }
          }}
        />
        <Button small onClick={add} disabled={!draft.trim()}>Add</Button>
      </div>
      {error && <div style={{ fontSize: 12, color: colors.danger, marginTop: 4 }}>{error}</div>}
    </div>
  );
}

function LockIcon() {
  return (
    <svg width="10" height="10" viewBox="0 0 16 16" fill="none" style={{ opacity: 0.7 }}>
      <rect x="3" y="7" width="10" height="7" rx="1.5" stroke="currentColor" strokeWidth="1.6" />
      <path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" stroke="currentColor" strokeWidth="1.6" />
    </svg>
  );
}

const styles: Record<string, CSSProperties> = {
  chips: { display: 'flex', flexWrap: 'wrap', gap: 6, minHeight: 26, alignItems: 'center' },
  chip: {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 6,
    padding: '3px 8px',
    borderRadius: 14,
    fontSize: 12,
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
    backgroundColor: colors.primaryBg,
    color: colors.text,
    border: `1px solid ${colors.border}`,
  },
  chipFixed: { backgroundColor: colors.bg, color: colors.muted },
  remove: { background: 'none', border: 'none', color: colors.muted, cursor: 'pointer', padding: 0, fontSize: 11, lineHeight: 1 },
};
