/**
 * Shared styles and small building blocks for the pages.
 */

import React, { useEffect, useId, useRef } from 'react';

/**
 * Palette as CSS variables: the light and dark values live in index.html
 * (`:root` and `[data-theme]`), so switching theme is a data attribute flip.
 */
export const colors = {
  primary: 'var(--c-primary)',
  primaryBg: 'var(--c-primary-bg)',
  onPrimary: 'var(--c-on-primary)',
  text: 'var(--c-text)',
  muted: 'var(--c-muted)',
  faint: 'var(--c-faint)',
  border: 'var(--c-border)',
  bg: 'var(--c-bg)',
  surface: 'var(--c-surface)',
  surfaceRaised: 'var(--c-surface-raised)',
  danger: 'var(--c-danger)',
  dangerBg: 'var(--c-danger-bg)',
  onDanger: 'var(--c-on-danger)',
  success: 'var(--c-success)',
  warning: 'var(--c-warning)',
  warningBg: 'var(--c-warning-bg)',
  onWarning: 'var(--c-on-warning)',
  overlay: 'var(--c-overlay)',
  shadow: 'var(--c-shadow)',
};

export type ThemeMode = 'auto' | 'light' | 'dark';
const THEME_KEY = 'cactus.theme';

export function loadThemeMode(): ThemeMode {
  try {
    const v = localStorage.getItem(THEME_KEY);
    return v === 'light' || v === 'dark' ? v : 'auto';
  } catch {
    return 'auto';
  }
}

export function saveThemeMode(mode: ThemeMode) {
  try {
    if (mode === 'auto') localStorage.removeItem(THEME_KEY);
    else localStorage.setItem(THEME_KEY, mode);
  } catch {
    /* private mode etc. */
  }
}

/**
 * Resolve `auto`: a `?theme=` hint in the URL wins (the VS Code extension
 * passes its own color theme when it opens the Web UI), else dark. Dark is the
 * default; the OS setting is not consulted.
 */
export function resolveTheme(mode: ThemeMode): 'light' | 'dark' {
  if (mode !== 'auto') return mode;
  const hint = new URLSearchParams(window.location.search).get('theme');
  return hint === 'light' ? 'light' : 'dark';
}

export function applyTheme(mode: ThemeMode) {
  document.documentElement.dataset.theme = resolveTheme(mode);
}

export const s: Record<string, React.CSSProperties> = {
  card: {
    backgroundColor: colors.surface,
    border: `1px solid ${colors.border}`,
    borderRadius: 12,
    padding: 16,
    marginBottom: 12,
    boxShadow: colors.shadow,
  },
  h2: { fontSize: 22, fontWeight: 600, margin: 0, color: colors.text },
  h3: { fontSize: 16, fontWeight: 600, margin: '0 0 12px 0', color: colors.text },
  h4: { fontSize: 14, fontWeight: 600, margin: '16px 0 8px 0', color: colors.text },
  label: { display: 'block', fontSize: 13, fontWeight: 500, marginBottom: 4, color: colors.muted },
  hint: { fontSize: 12, color: colors.muted, marginTop: 4 },
  input: {
    width: '100%',
    padding: '8px 10px',
    border: `1px solid ${colors.border}`,
    borderRadius: 6,
    fontSize: 14,
    fontFamily: 'inherit',
    backgroundColor: colors.bg,
    color: colors.text,
  },
  mono: { fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: 12 },
  row: { display: 'flex', gap: 8, alignItems: 'center' },
  field: { marginBottom: 14 },
  checkbox: { display: 'flex', alignItems: 'center', gap: 8, fontSize: 14, cursor: 'pointer' },
  error: {
    padding: 10,
    backgroundColor: colors.dangerBg,
    color: colors.danger,
    borderRadius: 6,
    marginBottom: 12,
    fontSize: 13,
    whiteSpace: 'pre-wrap',
  },
  success: {
    padding: 10,
    backgroundColor: colors.primaryBg,
    color: colors.success,
    borderRadius: 6,
    marginBottom: 12,
    fontSize: 13,
  },
  muted: { color: colors.muted, fontSize: 13 },
  empty: { padding: 32, textAlign: 'center', color: colors.faint },
  pre: {
    backgroundColor: colors.bg,
    border: `1px solid ${colors.border}`,
    padding: 10,
    borderRadius: 6,
    fontSize: 12,
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
    overflow: 'auto',
    whiteSpace: 'pre-wrap',
    wordBreak: 'break-all',
  },
  badge: {
    display: 'inline-block',
    padding: '2px 8px',
    borderRadius: 10,
    fontSize: 11,
    fontWeight: 600,
    backgroundColor: colors.warningBg,
    color: colors.warning,
  },
  modalOverlay: {
    position: 'fixed',
    inset: 0,
    backgroundColor: colors.overlay,
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    zIndex: 100,
  },
  modal: {
    backgroundColor: colors.surfaceRaised,
    border: `1px solid ${colors.border}`,
    borderRadius: 12,
    padding: 20,
    width: 560,
    maxWidth: '95%',
    maxHeight: '85vh',
    display: 'flex',
    flexDirection: 'column',
  },
};

type ButtonKind = 'primary' | 'secondary' | 'danger' | 'success' | 'link';

const buttonStyles: Record<ButtonKind, React.CSSProperties> = {
  primary: { backgroundColor: colors.primary, color: colors.onPrimary },
  secondary: { backgroundColor: colors.surfaceRaised, color: colors.text, border: `1px solid ${colors.border}` },
  danger: { backgroundColor: colors.danger, color: colors.onDanger },
  success: { backgroundColor: colors.success, color: colors.onPrimary },
  link: { backgroundColor: 'transparent', color: colors.primary, padding: '4px 6px' },
};

export function Button({
  kind = 'secondary',
  small,
  style,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { kind?: ButtonKind; small?: boolean }) {
  return (
    <button
      type="button"
      {...props}
      style={{
        padding: small ? '4px 10px' : '8px 16px',
        border: 'none',
        borderRadius: 6,
        fontSize: small ? 12 : 14,
        fontWeight: 500,
        cursor: props.disabled ? 'not-allowed' : 'pointer',
        opacity: props.disabled ? 0.6 : 1,
        ...buttonStyles[kind],
        ...style,
      }}
    />
  );
}

/**
 * A label, its control and a hint. The label must name the control for
 * screen readers and for `getByLabel`: given a function, the field passes it
 * the id to put on its one control, and the label points at it; given
 * anything else (several controls, an editor of a list), the children are a
 * group the label names, and each control inside names itself.
 */
export function Field({ label, hint, children }: {
  label: string;
  hint?: string;
  children: React.ReactNode | ((id: string) => React.ReactNode);
}) {
  const id = useId();
  const labelId = `${id}label`;
  const single = typeof children === 'function';
  return (
    <div style={s.field}>
      <label id={labelId} htmlFor={single ? id : undefined} style={s.label}>{label}</label>
      {single ? children(id) : <div role="group" aria-labelledby={labelId}>{children}</div>}
      {hint && <div style={s.hint}>{hint}</div>}
    </div>
  );
}

/**
 * A select whose empty value means "what the config says": the choice the
 * config makes is listed once, as "<label> (config default)", never as a
 * "From config" entry next to the same choice. A config value that is none
 * of the options (a custom policy) gets an entry of its own. Options with a
 * `group` are shown under it, in the order given.
 */
export function DefaultSelect({ id, value, onChange, options, configValue, configLabel, defaultTag = 'config default', style, title, disabled }: {
  /** The id a Field's label points at. */
  id?: string;
  value: string;
  onChange: (value: string) => void;
  options: { value: string; label: string; group?: string }[];
  configValue?: string | null;
  configLabel?: string;
  /** What the empty value is called: the config's default, or (in Settings) the tool's. */
  defaultTag?: string;
  style?: React.CSSProperties;
  title?: string;
  disabled?: boolean;
}) {
  const known = options.some((o) => o.value === configValue);
  const shown = options.map((o) => (o.value === configValue ? { ...o, value: '', label: `${o.label} (${defaultTag})` } : o));
  const runs: { group?: string; items: typeof shown }[] = [];
  for (const o of shown) {
    const last = runs[runs.length - 1];
    if (last && last.group === o.group) last.items.push(o);
    else runs.push({ group: o.group, items: [o] });
  }
  const render = (o: { value: string; label: string }) => <option key={o.value || '(config)'} value={o.value}>{o.label}</option>;
  return (
    <select id={id} style={style ?? s.input} value={value} onChange={(e) => onChange(e.target.value)} title={title} disabled={disabled}>
      {!known && <option value="">{configLabel ?? configValue ?? 'default'} ({defaultTag})</option>}
      {runs.map((r, i) => (r.group ? <optgroup key={`${r.group}-${i}`} label={r.group}>{r.items.map(render)}</optgroup> : r.items.map(render)))}
    </select>
  );
}

// The modals open now, the innermost last: a form in a modal opens others (its
// confirmation, the file picker), and Escape closes only the innermost.
const openModals: object[] = [];

export function Modal({ title, onClose, children, width }: { title: string; onClose: () => void; children: React.ReactNode; width?: number }) {
  const titleId = useId();
  const dialog = useRef<HTMLDivElement>(null);
  // The latest handler, read when Escape is pressed: callers pass a new one at every render.
  const close = useRef(onClose);
  close.current = onClose;

  useEffect(() => {
    const me = {};
    openModals.push(me);
    // Focus goes into the dialog, so the keyboard and screen readers are in it,
    // and back to what had it (the button that opened it) when it closes.
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (!dialog.current?.contains(document.activeElement)) dialog.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      // A control that handles Escape itself (the profile list) prevents the default.
      if (e.key === 'Escape' && !e.defaultPrevented && openModals[openModals.length - 1] === me) {
        e.preventDefault();
        close.current();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      openModals.splice(openModals.indexOf(me), 1);
      previous?.focus();
    };
  }, []);

  return (
    <div style={s.modalOverlay} onClick={onClose}>
      <div ref={dialog} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1} data-testid="modal"
        style={{ ...s.modal, width: width ?? s.modal.width, outline: 'none' }} onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, flexShrink: 0 }}>
          <h3 id={titleId} style={{ ...s.h3, margin: 0 }}>{title}</h3>
          <Button kind="link" onClick={onClose} aria-label="Close">✕</Button>
        </div>
        <div style={{ overflowY: 'auto', flex: 1 }}>
          {children}
        </div>
      </div>
    </div>
  );
}

/** `actions → resources` for one statement (NotAction / NotResource spelled out). */
export function describeStatement(st: { Effect?: string; Action?: string | string[]; NotAction?: string | string[]; Resource?: string | string[]; NotResource?: string | string[]; Condition?: unknown }): string {
  const list = (v?: string | string[]) => (v === undefined ? '' : (Array.isArray(v) ? v : [v]).join(', '));
  const actions = st.Action !== undefined ? list(st.Action) : `everything except ${list(st.NotAction)}`;
  const resources = st.Resource !== undefined ? list(st.Resource) : `everything except ${list(st.NotResource)}`;
  return `${st.Effect === 'Deny' ? 'DENY ' : ''}${actions} → ${resources}${st.Condition ? ' (with condition)' : ''}`;
}

export function formatDate(value?: string | null): string {
  if (!value) return '';
  const d = new Date(value);
  return isNaN(d.getTime()) ? value : d.toLocaleString();
}

export function baseName(path?: string | null): string {
  return path?.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || 'Unknown';
}
