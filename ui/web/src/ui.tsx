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
  primaryRing: 'var(--c-primary-ring)',
  onPrimary: 'var(--c-on-primary)',
  text: 'var(--c-text)',
  muted: 'var(--c-muted)',
  faint: 'var(--c-faint)',
  border: 'var(--c-border)',
  borderStrong: 'var(--c-border-strong)',
  bg: 'var(--c-bg)',
  surface: 'var(--c-surface)',
  surfaceRaised: 'var(--c-surface-raised)',
  sidebar: 'var(--c-sidebar)',
  danger: 'var(--c-danger)',
  dangerBg: 'var(--c-danger-bg)',
  onDanger: 'var(--c-on-danger)',
  success: 'var(--c-success)',
  warning: 'var(--c-warning)',
  warningBg: 'var(--c-warning-bg)',
  onWarning: 'var(--c-on-warning)',
  info: 'var(--c-info)',
  infoBg: 'var(--c-info-bg)',
  overlay: 'var(--c-overlay)',
  shadow: 'var(--c-shadow)',
  shadowRaised: 'var(--c-shadow-raised)',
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
    padding: '16px 18px',
    marginBottom: 12,
    boxShadow: colors.shadow,
  },
  h2: { fontSize: 24, fontWeight: 700, letterSpacing: -0.2, margin: 0, color: colors.text },
  h3: { fontSize: 16, fontWeight: 600, margin: '0 0 12px 0', color: colors.text },
  h4: { fontSize: 14, fontWeight: 600, margin: '16px 0 8px 0', color: colors.text },
  label: { display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6, color: colors.muted },
  hint: { fontSize: 12.5, lineHeight: 1.45, color: colors.muted, marginTop: 5 },
  // A field's title and its key on one line, the control below (Field's `title`).
  fieldTitle: { fontSize: 13, fontWeight: 600, color: colors.text, marginRight: 8 },
  keyLabel: {
    display: 'inline-block', fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: 11.5,
    color: colors.faint, marginBottom: 6,
  },
  input: {
    width: '100%',
    padding: '8px 11px',
    border: `1px solid ${colors.borderStrong}`,
    borderRadius: 8,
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
  // One of a few choices, side by side (where a session runs, what to schedule): radio buttons.
  segmented: {
    display: 'inline-flex', flexWrap: 'wrap', gap: 2, padding: 3, marginBottom: 14, borderRadius: 9,
    backgroundColor: colors.bg, border: `1px solid ${colors.border}`,
  },
  segment: {
    minHeight: 32, padding: '4px 14px', borderRadius: 7, border: '1px solid transparent', backgroundColor: 'transparent',
    color: colors.muted, fontFamily: 'inherit', fontSize: 13, fontWeight: 600, cursor: 'pointer',
  },
  segmentOn: { color: colors.text, backgroundColor: colors.surfaceRaised, border: `1px solid ${colors.borderStrong}` },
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

type ButtonKind = 'primary' | 'secondary' | 'outline' | 'danger' | 'success' | 'link';

const buttonStyles: Record<ButtonKind, React.CSSProperties> = {
  primary: { backgroundColor: colors.primary, color: colors.onPrimary, border: '1px solid transparent' },
  secondary: { backgroundColor: colors.surface, color: colors.text, border: `1px solid ${colors.borderStrong}` },
  // The main action of a card among many: the primary's colour, without its weight.
  outline: { backgroundColor: 'transparent', color: colors.primary, border: `1px solid ${colors.primaryRing}` },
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
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 6,
        minHeight: kind === 'link' ? undefined : small ? 28 : 36,
        padding: small ? '3px 11px' : '6px 16px',
        border: 'none',
        borderRadius: small ? 7 : 9,
        fontSize: small ? 12.5 : 14,
        fontWeight: 600,
        fontFamily: 'inherit',
        lineHeight: 1.3,
        cursor: props.disabled ? 'not-allowed' : 'pointer',
        opacity: props.disabled ? 0.5 : 1,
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
export function Field({ label, title, hint, children }: {
  label: string;
  /**
   * A plain-English name shown before the label, which then reads as a key
   * (Settings: "Clone mode" before `git.clone`). The label still names the
   * control, so tests and screen readers find it by the key.
   */
  title?: string;
  hint?: string;
  children: React.ReactNode | ((id: string) => React.ReactNode);
}) {
  const id = useId();
  const labelId = `${id}label`;
  const single = typeof children === 'function';
  return (
    <div style={s.field}>
      {title && <span style={s.fieldTitle}>{title}</span>}
      <label id={labelId} htmlFor={single ? id : undefined} style={title ? s.keyLabel : s.label}>{label}</label>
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

/**
 * A dialog over the page: centred, or (`side`) a panel along the right edge,
 * the height of the window, for a long form such as a new session.
 */
export function Modal({ title, onClose, children, width, side }: { title: string; onClose: () => void; children: React.ReactNode; width?: number; side?: boolean }) {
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
    <div className="modal-overlay" style={{ ...s.modalOverlay, ...(side ? { justifyContent: 'flex-end', alignItems: 'stretch' } : {}) }} onClick={onClose}>
      <div ref={dialog} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1} data-testid="modal"
        className={side ? 'panel-in' : 'dialog-in'}
        style={{ ...s.modal, width: width ?? s.modal.width, outline: 'none', ...(side ? styles.side : {}) }} onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, flexShrink: 0 }}>
          <h3 id={titleId} style={{ ...s.h3, margin: 0 }}>{title}</h3>
          <Button kind="link" onClick={onClose} aria-label="Close">✕</Button>
        </div>
        {/* A side panel's body spans its full width (the padding moved inside), so content may bleed to the
            edges (the session form's launch options) without the scrolling box clipping it. */}
        <div style={{ overflowY: 'auto', overscrollBehavior: 'contain', flex: 1, ...(side ? styles.sideBody : {}) }}>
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

/** A page's title, a line on what it is for, and its actions on the right. */
export function PageHeader({ title, subtitle, children }: { title: string; subtitle?: React.ReactNode; children?: React.ReactNode }) {
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'flex-end', justifyContent: 'space-between', gap: 16, marginBottom: 22 }}>
      <div style={{ minWidth: 0 }}>
        <h2 style={s.h2}>{title}</h2>
        {subtitle && <p style={{ margin: '4px 0 0', fontSize: 13.5, color: colors.muted }}>{subtitle}</p>}
      </div>
      {children && <div style={{ ...s.row, flexWrap: 'wrap' }}>{children}</div>}
    </div>
  );
}

/** Small line icons for buttons: a plus, a play triangle, a gear. */
export function IconPlus() {
  return <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d="M8 3v10M3 8h10" /></svg>;
}

export function IconPlay() {
  return <svg width="10" height="10" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M4 2.5v11l9-5.5z" /></svg>;
}

export function IconGear() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" aria-hidden="true">
      <circle cx="8" cy="8" r="2.4" />
      <path d="M8 1.8v1.6M8 12.6v1.6M14.2 8h-1.6M3.4 8H1.8M12.24 3.76l-1.13 1.13M4.89 11.11l-1.13 1.13M12.24 12.24l-1.13-1.13M4.89 4.89 3.76 3.76" />
    </svg>
  );
}

/** A small uppercase label above a group: Active, Recent, In the pages. A heading, so the page's outline has it. */
export function GroupLabel({ children, hint }: { children: React.ReactNode; hint?: React.ReactNode }) {
  return (
    <div role="heading" aria-level={3} style={{ display: 'flex', alignItems: 'baseline', gap: 8, margin: '4px 2px 10px' }}>
      <span style={{ fontSize: 11, fontWeight: 700, letterSpacing: 0.9, textTransform: 'uppercase', color: colors.faint }}>{children}</span>
      {hint && <span style={{ fontSize: 12.5, color: colors.faint }}>{hint}</span>}
    </div>
  );
}

export function formatDate(value?: string | null): string {
  if (!value) return '';
  const d = new Date(value);
  return isNaN(d.getTime()) ? value : d.toLocaleString();
}

export function baseName(path?: string | null): string {
  return path?.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || 'Unknown';
}

export type Tone = 'success' | 'warning' | 'danger' | 'info' | 'neutral' | 'primary';

const TONES: Record<Tone, { fg: string; bg: string }> = {
  success: { fg: colors.success, bg: colors.primaryBg },
  primary: { fg: colors.primary, bg: colors.primaryBg },
  warning: { fg: colors.warning, bg: colors.warningBg },
  danger: { fg: colors.danger, bg: colors.dangerBg },
  info: { fg: colors.info, bg: colors.infoBg },
  neutral: { fg: colors.muted, bg: colors.surfaceRaised },
};

/** A state at a glance: a small rounded label in its tone's colours, with a dot when it is live. */
export function Pill({ tone = 'neutral', live, children, title }: { tone?: Tone; live?: boolean; children: React.ReactNode; title?: string }) {
  const t = TONES[tone];
  return (
    <span title={title} style={{
      display: 'inline-flex', alignItems: 'center', gap: 6, padding: '2px 9px', borderRadius: 999, fontSize: 11.5,
      fontWeight: 650, color: t.fg, backgroundColor: t.bg, whiteSpace: 'nowrap', lineHeight: 1.5,
    }}>
      {live && <span aria-hidden style={{ width: 6, height: 6, borderRadius: '50%', backgroundColor: t.fg }} />}
      {children}
    </span>
  );
}

/** The colour a tone stands for, for a card's edge. */
export function toneColor(tone: Tone): string {
  return TONES[tone].fg;
}

/** A time as the user reads it: today's as 16:52, another day's with its date. */
export function shortTime(value?: string | null): string {
  if (!value) return '';
  const d = new Date(value);
  if (isNaN(d.getTime())) return value;
  const today = new Date();
  const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return d.toDateString() === today.toDateString() ? time : `${d.toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' })} ${time}`;
}

/** The tab in the address, `#/<page>/<tab>`: one of `tabs`, else the first. */
export function useHashTab<T extends string>(tabs: readonly T[]): T {
  const read = () => {
    const part = window.location.hash.replace(/^#\/?[^/]*\/?/, '').split(/[/?#]/)[0] as T;
    return tabs.includes(part) ? part : tabs[0];
  };
  const [tab, setTab] = React.useState<T>(read);
  const key = tabs.join();
  useEffect(() => {
    const onHash = () => setTab(read());
    onHash();
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `read` follows `tabs`, named by `key`
  }, [key]);
  return tab;
}

export interface PageTab { id: string; label: string; count?: number }

/** A page's views, as links: `#/<page>/<tab>`, so a reload or a link keeps the view. */
export function PageTabs({ page, tabs, current, label }: { page: string; tabs: PageTab[]; current: string; label: string }) {
  return (
    <nav aria-label={label} className="page-tabs" style={styles.tabs}>
      {tabs.map((t, i) => {
        const on = t.id === current;
        return (
          <a key={t.id} href={i === 0 ? `#/${page}` : `#/${page}/${t.id}`} aria-current={on ? 'page' : undefined}
            style={{ ...styles.tab, ...(on ? styles.tabOn : {}) }}>
            {t.label}
            {t.count ? <span style={styles.tabCount}>{t.count}</span> : null}
          </a>
        );
      })}
    </nav>
  );
}

const styles: Record<string, React.CSSProperties> = {
  side: { height: '100vh', maxHeight: '100vh', maxWidth: '100vw', borderRadius: 0, borderTop: 'none', borderBottom: 'none', borderRight: 'none', padding: '18px 22px' },
  sideBody: { margin: '0 -22px', padding: '0 22px' },
  tabs: { display: 'flex', flexWrap: 'wrap', gap: 22, borderBottom: `1px solid ${colors.border}`, marginBottom: 16 },
  tab: {
    display: 'inline-flex', alignItems: 'center', gap: 6, padding: '10px 2px', marginBottom: -1, fontSize: 14, fontWeight: 600,
    color: colors.muted, textDecoration: 'none', borderBottom: '2px solid transparent',
  },
  tabOn: { color: colors.text, borderBottom: `2px solid ${colors.primary}` },
  tabCount: {
    minWidth: 18, height: 18, padding: '0 6px', borderRadius: 999, backgroundColor: colors.surfaceRaised, color: colors.muted,
    fontSize: 11, fontWeight: 700, display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
  },
};
