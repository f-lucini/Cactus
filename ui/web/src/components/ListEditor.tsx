/**
 * A list of ids as chips: the `fixed` ones (what every container has, or the
 * config's own entries) are shown but cannot be removed; `value` holds the
 * ones the user adds here. Used for VS Code extensions, image tools and the
 * allowlist's hosts.
 *
 * With `onTakeBack`, the fixed entries it names (`takeBack`: the built-in
 * ones) show an ✕ on hover, at the top left of their icon: clicking it hands
 * the entry to the caller, which takes it back (a built-in allowlist host
 * goes on the deny list; a built-in deny entry on `egress.undeny`). Entries
 * taken back (`struck`) are shown struck through; those the caller can give
 * back (`onRestore`, when `restorable`) show ↺ on hover.
 *
 * With `foldAfter`, a long fixed list shows its first entries (and any
 * taken back) and a "+N more" chip that unfolds the rest.
 *
 * `BuiltInList` is the same for `extensions` and `tools`, whose removable
 * built-in entries are left out by a `-<id>` entry in the same list.
 */

import { useState, type CSSProperties } from 'react';
import { addedOnly, LEAVE_OUT_TITLE, leftOut, LEFT_OUT_TITLE } from '../defaults';
import { Button, colors, s } from '../ui';

export function ListEditor({
  id,
  fixed,
  fixedTitle,
  value,
  onChange,
  placeholder,
  pattern,
  hint,
  emptyLabel = 'none',
  split = true,
  foldAfter,
  takeBack,
  onTakeBack,
  takeBackTitle = 'adds it to the deny list, which wins over allow',
  struck,
  struckTitle = 'Taken back by the deny list, which wins over allow',
  restorable,
  onRestore,
}: {
  /** The id of the input that adds entries: the field's label names it. */
  id?: string;
  fixed: string[];
  fixedTitle?: string;
  /** The fixed entries that can be taken back through the deny list (the built-in ones, not the config's own). */
  takeBack?: string[];
  onTakeBack?: (item: string) => void;
  /** What ✕ does, after "✕ ". */
  takeBackTitle?: string;
  /** The fixed entries taken back: struck through. */
  struck?: (item: string) => boolean;
  struckTitle?: string;
  /** The struck entries ↺ gives back (taken back here, not by the config), and what gives them back. */
  restorable?: (item: string) => boolean;
  onRestore?: (item: string) => void;
  /** Shown when there is nothing in the list. */
  emptyLabel?: string;
  value: string[];
  onChange: (v: string[]) => void;
  placeholder: string;
  pattern: RegExp;
  hint?: string;
  /** false: what is typed is one entry, spaces and commas included (a KEY=VALUE whose value is a list). */
  split?: boolean;
  /** Fold the fixed entries after this many (those taken back stay shown). */
  foldAfter?: number;
}) {
  const [draft, setDraft] = useState('');
  const [unfolded, setUnfolded] = useState(false);
  const folds = foldAfter !== undefined && fixed.length > foldAfter + 1;
  const shownFixed = folds && !unfolded ? fixed.filter((x, i) => i < foldAfter || !!struck?.(x)) : fixed;
  const [hovered, setHovered] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const add = () => {
    const items = (split ? draft.split(/[\s,]+/) : [draft]).map((x) => x.trim()).filter(Boolean);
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
        {shownFixed.map((x) => {
          const denied = !!struck?.(x);
          const canTakeBack = !!onTakeBack && !!takeBack?.includes(x) && !denied;
          const canRestore = denied && !!onRestore && !!restorable?.(x);
          return (
            <span key={x} style={{ ...styles.chip, ...styles.chipFixed, ...(denied ? styles.chipStruck : {}) }}
              title={canRestore ? `${struckTitle}. ↺ gives it back.`
                : denied ? `${struckTitle}.`
                : canTakeBack ? `${fixedTitle || 'Always included'}. ✕ ${takeBackTitle}.`
                : fixedTitle || 'Always included'}
              onMouseEnter={() => setHovered(x)} onMouseLeave={() => setHovered((h) => (h === x ? null : h))}>
              <span style={styles.icon}>
                <LockIcon />
                {hovered === x && canTakeBack && (
                  <button type="button" aria-label={`Take back ${x}`} onClick={() => onTakeBack?.(x)} style={styles.takeBack}>✕</button>
                )}
                {hovered === x && canRestore && (
                  <button type="button" aria-label={`Give back ${x}`} onClick={() => onRestore?.(x)}
                    style={{ ...styles.takeBack, color: colors.text }}>↺</button>
                )}
              </span>
              <span style={denied ? styles.struckText : undefined}>{x}</span>
            </span>
          );
        })}
        {folds && (
          <button type="button" aria-expanded={unfolded} onClick={() => setUnfolded((u) => !u)} style={styles.more}>
            {unfolded ? 'Fewer' : `+${fixed.length - shownFixed.length} more`}
          </button>
        )}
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
          id={id}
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

/**
 * `extensions` or `tools`: the built-in entries (`fixed`), those of them that
 * can be left out (`removable`: ✕ adds `-<id>` to `list`, ↺ takes it away),
 * and the entries the list adds. `leftOutElsewhere`: left out by the config
 * under a session's own list, struck without ↺.
 */
export function BuiltInList({ id, fixed, fixedTitle, removable, list, onChange, leftOutElsewhere = [], placeholder, pattern, hint }: {
  id?: string;
  fixed: string[];
  fixedTitle: string;
  removable: string[];
  list: string[];
  onChange: (v: string[]) => void;
  leftOutElsewhere?: string[];
  placeholder: string;
  pattern: RegExp;
  hint: string;
}) {
  const gone = leftOut(list);
  return (
    <ListEditor id={id} fixed={fixed} fixedTitle={fixedTitle}
      takeBack={removable} takeBackTitle={LEAVE_OUT_TITLE} onTakeBack={(x) => onChange([...list, `-${x}`])}
      struck={(x) => gone.includes(x) || leftOutElsewhere.includes(x)} struckTitle={LEFT_OUT_TITLE}
      restorable={(x) => gone.includes(x)} onRestore={(x) => onChange(list.filter((v) => v !== `-${x}`))}
      value={addedOnly(list)} onChange={(v) => onChange([...list.filter((x) => x.startsWith('-')), ...v])}
      placeholder={placeholder} pattern={pattern} hint={hint} />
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
  // The chip dimmed and its text struck, not the ↺ over it.
  chipStruck: { opacity: 0.75 },
  struckText: { textDecoration: 'line-through', opacity: 0.8 },
  icon: { position: 'relative', display: 'inline-flex' },
  takeBack: {
    position: 'absolute', top: -7, left: -7, width: 14, height: 14, borderRadius: 7, padding: 0,
    border: `1px solid ${colors.border}`, background: colors.surface, color: colors.danger,
    fontSize: 9, lineHeight: '12px', cursor: 'pointer',
  },
  more: {
    padding: '3px 9px', borderRadius: 14, fontSize: 12, fontWeight: 600, cursor: 'pointer', fontFamily: 'inherit',
    border: `1px dashed ${colors.borderStrong}`, background: 'transparent', color: colors.muted,
  },
  remove: { background: 'none', border: 'none', color: colors.muted, cursor: 'pointer', padding: 0, fontSize: 11, lineHeight: 1 },
};
