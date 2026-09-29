/**
 * A list of ids as chips: the `fixed` ones (what every container has, or the
 * config's own entries) are shown but cannot be removed; `value` holds the
 * ones the user adds here. Used for VS Code extensions, image tools and the
 * allowlist's hosts.
 *
 * With `onTakeBack`, the fixed entries it names (`takeBack`: the built-in
 * allowlist hosts) show an ✕ on hover, at the top left of their icon:
 * clicking it hands the entry to the caller, which adds it to the deny list.
 * Entries the deny list already covers (`struck`) are shown struck through;
 * removing them from the deny list brings them back. Deny wins over allow.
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
  takeBack,
  onTakeBack,
  struck,
}: {
  fixed: string[];
  fixedTitle?: string;
  /** The fixed entries that can be taken back through the deny list (the built-in ones, not the config's own). */
  takeBack?: string[];
  onTakeBack?: (item: string) => void;
  /** The fixed entries the deny list takes back: struck through. */
  struck?: (item: string) => boolean;
  /** Shown when there is nothing in the list. */
  emptyLabel?: string;
  value: string[];
  onChange: (v: string[]) => void;
  placeholder: string;
  pattern: RegExp;
  hint?: string;
}) {
  const [draft, setDraft] = useState('');
  const [hovered, setHovered] = useState<string | null>(null);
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
        {fixed.map((x) => {
          const denied = !!struck?.(x);
          const canTakeBack = !!onTakeBack && !!takeBack?.includes(x) && !denied;
          return (
            <span key={x} style={{ ...styles.chip, ...styles.chipFixed, ...(denied ? styles.chipStruck : {}) }}
              title={denied ? 'Taken back by the deny list, which wins over allow: remove it there to allow it again'
                : canTakeBack ? `${fixedTitle || 'Always included'}. ✕ adds it to the deny list, which wins over allow.`
                : fixedTitle || 'Always included'}
              onMouseEnter={() => setHovered(x)} onMouseLeave={() => setHovered((h) => (h === x ? null : h))}>
              <span style={styles.icon}>
                <LockIcon />
                {canTakeBack && hovered === x && (
                  <button type="button" aria-label={`Deny ${x}`} onClick={() => onTakeBack?.(x)} style={styles.takeBack}>✕</button>
                )}
              </span>
              {x}
            </span>
          );
        })}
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
  chipStruck: { textDecoration: 'line-through', opacity: 0.6 },
  icon: { position: 'relative', display: 'inline-flex' },
  takeBack: {
    position: 'absolute', top: -7, left: -7, width: 14, height: 14, borderRadius: 7, padding: 0,
    border: `1px solid ${colors.border}`, background: colors.surface, color: colors.danger,
    fontSize: 9, lineHeight: '12px', cursor: 'pointer',
  },
  remove: { background: 'none', border: 'none', color: colors.muted, cursor: 'pointer', padding: 0, fontSize: 11, lineHeight: 1 },
};
