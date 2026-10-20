/**
 * Main App component for the Cactus Web UI.
 *
 * Pages behind a hash, `#/<page>/<tab>` (#/sessions, #/remote/configure...):
 * no router dependency, and any path the API serves the SPA on lands here.
 * Layout is a fixed sidebar (logo, the configuration file the pages edit, the
 * pages in groups, connection status, theme switch, the help assistant) plus
 * the page. The configuration is loaded once (ConfigProvider) and shared.
 */

import { Component, useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { SessionsPage } from './pages/SessionsPage';
import { RemotePage } from './pages/RemotePage';
import { SchedulePage } from './pages/SchedulePage';
import { PermissionsPage } from './pages/PermissionsPage';
import { GuardrailsPage } from './pages/GuardrailsPage';
import { MonitoringPage } from './pages/MonitoringPage';
import { ReportsPage } from './pages/ReportsPage';
import { MobilePage } from './pages/MobilePage';
import { SettingsPage } from './pages/SettingsPage';
import { DocsPage } from './pages/DocsPage';
import { UpdatesPage } from './pages/UpdatesPage';
import { NotificationBanner } from './components/NotificationBanner';
import { isLimitNotice } from './components/LimitBanner';
import { UpdateBanner } from './components/UpdateBanner';
import { ConfigProvider, useConfig } from './configStore';
import { AssistantButton } from './components/AssistantPanel';
import { Logo } from './components/Logo';
import { useNotifications, useWebSocket } from './hooks';
import { getNotifications, getPreferences, getSession, getSessions, savePreferences } from './api';
import { authHeaders } from './auth';
import { applyTheme, colors, loadThemeMode, resolveTheme, s, saveThemeMode, type ThemeMode } from './ui';
import type { NotificationRecord, PermissionRequestInfo, WSEvent } from './types';

const PAGES = ['sessions', 'remote', 'schedule', 'permissions', 'guardrails', 'monitoring', 'reports', 'mobile',
  'settings', 'docs', 'updates'] as const;
type Page = typeof PAGES[number];

// The API revision this build relies on (api/main.py API_REVISION). A server
// started before an upgrade reports a lower one: the page asks for a restart
// instead of failing on a field that server does not send. The same number is
// in index.html, for the other way round: a server newer than this build.
const REQUIRED_API_REVISION = 10;

// The pages by what they are for: running sessions, what holds them in, what they did; then the rest.
const NAV: { group?: string; items: { to: Page; label: string; icon: ReactNode }[] }[] = [
  { group: 'Sessions', items: [
    { to: 'sessions', label: 'Local', icon: <IconGrid /> },
    { to: 'remote', label: 'Remote', icon: <IconCloud /> },
    { to: 'schedule', label: 'Schedule', icon: <IconClock /> },
  ] },
  { group: 'Governance', items: [
    { to: 'permissions', label: 'Permissions', icon: <IconShield /> },
    { to: 'guardrails', label: 'Guardrails', icon: <IconLock /> },
  ] },
  { group: 'Observability', items: [
    { to: 'monitoring', label: 'Monitoring', icon: <IconPulse /> },
    { to: 'reports', label: 'Reports', icon: <IconDoc /> },
    { to: 'mobile', label: 'Mobile', icon: <IconPhone /> },
  ] },
  { items: [
    { to: 'settings', label: 'Settings', icon: <IconGear /> },
    { to: 'docs', label: 'Documentation', icon: <IconBook /> },
  ] },
];

// The name is an acronym, spelled out under the title.
// Break after "Cloud" so "Temporary User Sessions" wraps to the second line
const ACRONYM_LINE1 = 'Coding Agents Cloud';
const ACRONYM_LINE2 = 'Temporary User Sessions';

function pageFromHash(): Page {
  const h = window.location.hash.replace(/^#\/?/, '').split(/[/?#]/)[0] as Page;
  return PAGES.includes(h) ? h : 'sessions';
}

export function App() {
  const [page, setPage] = useState<Page>(pageFromHash);
  const [serverStatus, setServerStatus] = useState<'checking' | 'online' | 'offline' | 'signed-out'>('checking');
  const [apiRevision, setApiRevision] = useState<number | null>(null);
  const [pendingCount, setPendingCount] = useState(0);
  // Unread notices: the alerts (Monitoring) and the usage limits and what was scheduled (Schedule).
  const [notices, setNotices] = useState({ alerts: 0, limits: 0 });
  // Bumped by a live-monitor alert, so the banner reloads at once instead of at its next poll.
  const [alertsVersion, setAlertsVersion] = useState(0);
  const [themeMode, setThemeMode] = useState<ThemeMode>(loadThemeMode);
  const { permission, requestPermission, showNotification } = useNotifications();

  useEffect(() => {
    const onHash = () => setPage(pageFromHash());
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  // Theme: persist the choice; without one the UI is dark (see resolveTheme).
  // It is kept on the host too, since this origin is new at every server start.
  const [theme, setTheme] = useState(() => resolveTheme(loadThemeMode()));
  useEffect(() => {
    saveThemeMode(themeMode);
    applyTheme(themeMode);
    setTheme(resolveTheme(themeMode));
  }, [themeMode]);
  const chooseTheme = useCallback((mode: ThemeMode) => {
    setThemeMode(mode);
    savePreferences({ theme: mode }).catch(() => undefined);
  }, []);

  // Check server health, and recount the requests waiting for an answer so the
  // badge is right after a reload too (the events below only count changes).
  useEffect(() => {
    const checkHealth = async () => {
      try {
        const response = await fetch('/api/health', { headers: authHeaders() });
        if (!response.ok) {
          setServerStatus('offline');
          return;
        }
        const health = await response.json();
        setApiRevision(typeof health.api_revision === 'number' ? health.api_revision : 0);
        // An older server has no token to ask for (and no `authenticated` field).
        if (health.authenticated === false) {
          setServerStatus('signed-out');
          return;
        }
        setServerStatus((previous) => {
          if (previous !== 'online') {
            getPreferences().then((p) => setThemeMode(p.theme)).catch(() => undefined);
          }
          return 'online';
        });
        setPendingCount(await countPending());
      } catch {
        setServerStatus('offline');
      }
    };

    checkHealth();
    const interval = setInterval(checkHealth, 10000);
    return () => clearInterval(interval);
  }, []);

  useEffect(() => {
    if (serverStatus !== 'online') return;
    const count = () => getNotifications(true).then((list) => setNotices({
      alerts: list.notifications.filter((n) => !isLimitNotice(n)).length,
      limits: list.notifications.filter(isLimitNotice).length,
    })).catch(() => undefined);
    void count();
    const interval = setInterval(count, 20000);
    return () => clearInterval(interval);
  }, [serverStatus, alertsVersion, page]);

  // Live events: the badge counts the requests waiting for an answer and each
  // new one raises a desktop notification.
  const handleEvent = useCallback((event: WSEvent) => {
    if (event.type === 'permission_request') {
      setPendingCount((c) => c + 1);
      const request = event.data as unknown as PermissionRequestInfo;
      showNotification('Permission Request', request.reason.slice(0, 100), () => window.focus());
    } else if (event.type === 'permission_responded') {
      setPendingCount((c) => Math.max(0, c - 1));
    } else if (event.type === 'monitor_alert') {
      const alert = event.data as unknown as NotificationRecord;
      showNotification(alert.title, (alert.reasons[0] || '').slice(0, 120), () => window.focus());
      setAlertsVersion((v) => v + 1);
    }
  }, [showNotification]);

  // Only once the health check says this page is signed in: the server refuses
  // a socket without its token, and a signed-out page would retry forever.
  const { isConnected } = useWebSocket({ onEvent: handleEvent, enabled: serverStatus === 'online' });

  // Request notification permission on first interaction
  useEffect(() => {
    if (permission === 'default') {
      const handleClick = () => {
        requestPermission();
        document.removeEventListener('click', handleClick);
      };
      document.addEventListener('click', handleClick);
      return () => document.removeEventListener('click', handleClick);
    }
  }, [permission, requestPermission]);

  if (serverStatus === 'checking') {
    return (
      <div style={styles.loading}>
        <div style={styles.spinner} />
        <p>Connecting to server...</p>
      </div>
    );
  }

  if (serverStatus === 'offline') {
    return (
      <div style={styles.loading}>
        <Logo size={40} />
        <h2 style={{ marginTop: 16, color: colors.text }}>Server offline</h2>
        <p style={{ marginTop: 8, color: colors.muted }}>
          The Cactus API server is not running.
        </p>
        <p style={{ marginTop: 16, fontSize: 14, color: colors.faint }}>
          Start it with: <code style={styles.code}>cactus-ui</code>
        </p>
      </div>
    );
  }

  if (serverStatus === 'signed-out') {
    return (
      <div style={styles.loading}>
        <Logo size={40} />
        <h2 style={{ marginTop: 16, color: colors.text }}>Open Cactus from its shortcut</h2>
        <p style={{ marginTop: 8, color: colors.muted, maxWidth: 520, textAlign: 'center' }}>
          This browser is not signed in to the Cactus API. The desktop shortcut, <code style={styles.code}>cactus-ui</code>{' '}
          and <em>Cactus: Open Web UI</em> in VS Code open this page signed in, with nothing to type.
        </p>
      </div>
    );
  }

  const badges: Partial<Record<Page, { n: number; tone: 'warning' | 'danger' | 'info' }>> = {
    permissions: { n: pendingCount, tone: 'warning' },
    monitoring: { n: notices.alerts, tone: 'danger' },
    schedule: { n: notices.limits, tone: 'info' },
  };

  return (
    <ConfigProvider>
    <ReloadConfig page={page} />
    <div style={styles.container}>
      <aside style={styles.sidebar}>
        <Brand />
        <ConfigSwitcher />

        <nav className="app-nav" aria-label="Pages" style={styles.nav}>
          {NAV.map((g, i) => (
            <div key={g.group ?? i} role="group" aria-label={g.group} style={{ ...styles.navGroup, ...(g.group ? {} : styles.navGroupPlain) }}>
              {g.group && <div style={styles.navGroupTitle} aria-hidden>{g.group}</div>}
              {g.items.map((item) => (
                <NavLink key={item.to} to={item.to} current={page} icon={item.icon} badge={badges[item.to]}>
                  {item.label}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>

        <div style={styles.sidebarFooter}>
          <div style={styles.footerRow}>
            <div style={{ ...styles.statusPill, color: isConnected ? colors.muted : colors.danger }}>
              <span style={{ ...styles.statusDot, ...(isConnected ? styles.statusDotOk : styles.statusDotOff) }} />
              {isConnected ? 'Connected' : 'Disconnected'}
            </div>
            <ThemeSwitch current={theme} onChange={chooseTheme} />
          </div>
          <AssistantButton />
          <div style={styles.footerRow}>
            <a href="#/updates" style={styles.link}>Updates</a>
            <a href="/api/openapi.json" target="_blank" rel="noopener" style={styles.link}>API schema</a>
          </div>
        </div>
      </aside>

      <main style={styles.main}>
        {apiRevision !== null && apiRevision < REQUIRED_API_REVISION && (
          <div style={styles.outdated}>
            The Cactus API server is older than this Web UI (it was started before the last update).
            Restart it — stop it from the VS Code extension or with <code>kill</code> on its pid, then run{' '}
            <code>cactus-ui</code> again — and reload this page.
          </div>
        )}
        {/* Shows only when an alert is unread; Monitoring lists them itself. */}
        {page !== 'monitoring' && (
          <NotificationBanner refreshKey={alertsVersion} onOpenReports={(id) => { window.location.hash = `#/reports/${id}`; }} />
        )}
        {/* Shows only when a newer release is known and not dismissed. */}
        {page !== 'updates' && <UpdateBanner />}
        <ErrorBoundary key={page}>
          {page === 'sessions' && <SessionsPage />}
          {page === 'remote' && <RemotePage />}
          {page === 'schedule' && <SchedulePage />}
          {page === 'permissions' && <PermissionsPage />}
          {page === 'guardrails' && <GuardrailsPage />}
          {page === 'monitoring' && <MonitoringPage refreshKey={alertsVersion} />}
          {page === 'reports' && <ReportsPage />}
          {page === 'mobile' && <MobilePage />}
          {page === 'settings' && <SettingsPage />}
          {page === 'docs' && <DocsPage />}
          {page === 'updates' && <UpdatesPage />}
        </ErrorBoundary>
      </main>
    </div>
    </ConfigProvider>
  );
}

/** The file is read again on each page, unless a change is not saved yet: a CLI or an editor may have changed it. */
function ReloadConfig({ page }: { page: Page }) {
  const { reload, reloadOrgs, dirty } = useConfig();
  const first = useRef(true);
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    void reloadOrgs();
    if (!dirty) void reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- on a page change only
  }, [page]);
  return null;
}

/**
 * The configuration file every page edits: the main one or an organization's.
 * It starts as the one new sessions use; another is marked as not in use.
 */
function ConfigSwitcher() {
  const store = useConfig();
  const { orgs, target } = store;
  if (!orgs || orgs.orgs.length === 0) return null;
  const inUse = (name: string | null) => (name === orgs.active ? ' (in use)' : '');
  return (
    <div style={styles.switcher}>
      <label htmlFor="config-file" style={styles.switcherLabel}>Configuration</label>
      <select id="config-file" style={{ ...s.input, padding: '5px 8px', fontSize: 13 }} value={target ?? ''}
        onChange={(e) => store.setTarget(e.target.value || null)}>
        <option value="">cactus.yaml{inUse(null)}</option>
        {orgs.orgs.map((o) => <option key={o.name} value={o.name}>{o.name}{inUse(o.name)}{o.valid ? '' : ' · invalid'}</option>)}
      </select>
      {target !== orgs.active && (
        <a href="#/settings" style={{ fontSize: 11.5, color: colors.warning }}>Not used by new sessions</a>
      )}
    </div>
  );
}

async function countPending(): Promise<number> {
  const sessions = await getSessions();
  const waiting = sessions.filter((x) => x.status === 'running' && x.has_pending_permissions);
  const details = await Promise.all(waiting.map((x) => getSession(x.session_id).catch(() => null)));
  return details.reduce((n, d) => n + (d ? d.pending_permissions.length : 0), 0);
}

/** A page that fails shows why, instead of leaving an empty (black) window. */
class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div style={styles.outdated}>
        <strong>This page failed to render:</strong> {this.state.error.message}
        <div style={{ marginTop: 6 }}>
          If the API server was started before the last update, restart <code>cactus-ui</code> and reload.
        </div>
      </div>
    );
  }
}

const THEME_OPTIONS: { mode: 'light' | 'dark'; label: string; icon: ReactNode }[] = [
  { mode: 'light', label: 'Light theme', icon: <IconSun /> },
  { mode: 'dark', label: 'Dark theme', icon: <IconMoon /> },
];

/**
 * Sun / moon toggle. Until the user picks one the theme is dark (or the
 * VS Code theme, via the URL hint) and the matching icon is lit.
 */
function ThemeSwitch({ current, onChange }: { current: 'light' | 'dark'; onChange: (m: ThemeMode) => void }) {
  return (
    <div style={styles.themeSwitch} role="radiogroup" aria-label="Theme">
      {THEME_OPTIONS.map((o) => (
        <button
          key={o.mode}
          type="button"
          role="radio"
          aria-checked={current === o.mode}
          title={o.label}
          onClick={() => onChange(o.mode)}
          style={{ ...styles.themeBtn, ...(current === o.mode ? styles.themeBtnActive : {}) }}
        >
          {o.icon}
        </button>
      ))}
    </div>
  );
}

const BADGE_TONES = {
  warning: { backgroundColor: colors.warning, color: colors.onWarning },
  danger: { backgroundColor: colors.danger, color: colors.onDanger },
  info: { backgroundColor: colors.infoBg, color: colors.info },
};

function NavLink({ to, current, icon, badge, children }: { to: Page; current: Page; icon: ReactNode; badge?: { n: number; tone: keyof typeof BADGE_TONES }; children: ReactNode }) {
  const isActive = current === to;
  return (
    <a href={`#/${to}`} aria-current={isActive ? 'page' : undefined} style={{ ...styles.navLink, ...(isActive ? styles.navLinkActive : {}) }}>
      {icon}
      <span style={styles.navLabel}>
        {children}
        {/* A little space after the label, centred on its line. */}
        {badge && badge.n > 0 && <span style={{ ...styles.badge, ...BADGE_TONES[badge.tone] }}>{badge.n}</span>}
      </span>
    </a>
  );
}

// The logo is about as tall as the title + subtitle block it sits beside,
// a little short of it, so the brand reads as one line.
const LOGO_SCALE = 0.95;

/**
 * Logo + title + the acronym spelled out. The logo is sized from the text
 * block next to it: the block's rendered height is measured (and re-measured
 * when it wraps differently), scaled down slightly, and the two are centred
 * against each other.
 */
function Brand() {
  const textRef = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState(48);
  useLayoutEffect(() => {
    const el = textRef.current;
    if (!el) return;
    const measure = () => setHeight(Math.round(el.getBoundingClientRect().height));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return (
    <div style={styles.brand}>
      <Logo size={Math.round(height * LOGO_SCALE)} />
      <div ref={textRef} style={{ minWidth: 0 }}>
        <div style={styles.brandTitle}>Cactus</div>
        <div style={styles.brandSubtitle}>
          <span>{ACRONYM_LINE1}</span>
          <br />
          <span>{ACRONYM_LINE2}</span>
        </div>
      </div>
    </div>
  );
}

function IconBook() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
      <path d="M2 3.2A1.2 1.2 0 0 1 3.2 2H7a1.5 1.5 0 0 1 1 .4A1.5 1.5 0 0 1 9 2h3.8A1.2 1.2 0 0 1 14 3.2v9.3a1 1 0 0 1-1 1H9.3a1.3 1.3 0 0 0-1.3.8 1.3 1.3 0 0 0-1.3-.8H3a1 1 0 0 1-1-1V3.2Z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
      <path d="M8 3.5v10" stroke="currentColor" strokeWidth="1.4" />
    </svg>
  );
}

function IconGrid() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
      <rect x="1.5" y="1.5" width="5.5" height="5.5" rx="1.2" stroke="currentColor" strokeWidth="1.4" />
      <rect x="9" y="1.5" width="5.5" height="5.5" rx="1.2" stroke="currentColor" strokeWidth="1.4" />
      <rect x="1.5" y="9" width="5.5" height="5.5" rx="1.2" stroke="currentColor" strokeWidth="1.4" />
      <rect x="9" y="9" width="5.5" height="5.5" rx="1.2" stroke="currentColor" strokeWidth="1.4" />
    </svg>
  );
}

function IconDoc() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
      <path d="M3.5 1.5h6l3 3v10a1 1 0 0 1-1 1h-8a1 1 0 0 1-1-1v-12a1 1 0 0 1 1-1Z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
      <path d="M6 8.5h4M6 11h4" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

function IconGear() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
      <circle cx="8" cy="8" r="2.4" stroke="currentColor" strokeWidth="1.4" />
      <path
        d="M8 1.8v1.6M8 12.6v1.6M14.2 8h-1.6M3.4 8H1.8M12.24 3.76l-1.13 1.13M4.89 11.11l-1.13 1.13M12.24 12.24l-1.13-1.13M4.89 4.89 3.76 3.76"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
    </svg>
  );
}

function IconShield() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
      <path d="M8 1.5L2.5 4v4.5c0 3.5 2.5 5.5 5.5 6 3-0.5 5.5-2.5 5.5-6V4L8 1.5Z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
      <path d="M6 8l1.5 1.5L10.5 6" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function IconCloud() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
      <path d="M4.5 12.5h7.2a2.8 2.8 0 0 0 .4-5.6A4 4 0 0 0 4.4 6a3.2 3.2 0 0 0 .1 6.5Z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
    </svg>
  );
}

function IconClock() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
      <circle cx="8" cy="8" r="6" stroke="currentColor" strokeWidth="1.4" />
      <path d="M8 4.8V8l2.2 1.6" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

function IconLock() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
      <rect x="3" y="7" width="10" height="7.5" rx="1.5" stroke="currentColor" strokeWidth="1.4" />
      <path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" stroke="currentColor" strokeWidth="1.4" />
    </svg>
  );
}

function IconPulse() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
      <path d="M1.5 8.5h3l2-5 3 9 2-4h3" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function IconPhone() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
      <rect x="4" y="1.5" width="8" height="13" rx="1.6" stroke="currentColor" strokeWidth="1.4" />
      <path d="M7 12h2" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

function IconSun() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
      <circle cx="8" cy="8" r="3" stroke="currentColor" strokeWidth="1.4" />
      <path d="M8 1.5v1.8M8 12.7v1.8M14.5 8h-1.8M3.3 8H1.5M12.6 3.4l-1.3 1.3M4.7 11.3l-1.3 1.3M12.6 12.6l-1.3-1.3M4.7 4.7 3.4 3.4" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

function IconMoon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
      <path d="M13.5 10.2A6 6 0 0 1 5.8 2.5a6 6 0 1 0 7.7 7.7Z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
    </svg>
  );
}

const styles: Record<string, CSSProperties> = {
  container: { minHeight: '100vh', display: 'flex' },
  loading: { display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', minHeight: '100vh', color: colors.text, backgroundColor: colors.bg, width: '100%' },
  spinner: { width: 40, height: 40, border: `3px solid ${colors.border}`, borderTopColor: colors.primary, borderRadius: '50%', animation: 'spin 1s linear infinite', marginBottom: 16 },
  code: { backgroundColor: colors.surfaceRaised, padding: '4px 8px', borderRadius: 4, fontFamily: 'monospace' },

  sidebar: { width: 232, flexShrink: 0, backgroundColor: colors.sidebar, borderRight: `1px solid ${colors.border}`, display: 'flex', flexDirection: 'column', padding: '18px 12px', position: 'sticky', top: 0, height: '100vh' },
  // The logo is about as tall as the title plus the two-line subtitle, and
  // centred on it (see LOGO_SCALE).
  brand: { display: 'flex', alignItems: 'center', gap: 10, padding: '2px 4px 18px' },
  brandTitle: { fontSize: 20, fontWeight: 700, color: colors.text, letterSpacing: 0.2, lineHeight: 1.1 },
  // The acronym spelled out: tiny caps with wide tracking, muted (two lines)
  brandSubtitle: { fontSize: 9.5, lineHeight: 1.35, color: colors.faint, textTransform: 'uppercase', letterSpacing: 0.5, marginTop: 3 },

  nav: { display: 'flex', flexDirection: 'column', gap: 14, overflowY: 'auto', minHeight: 0, paddingBottom: 12 },
  navGroup: { display: 'flex', flexDirection: 'column', gap: 2 },
  navGroupPlain: { borderTop: `1px solid ${colors.border}`, paddingTop: 12 },
  navGroupTitle: { fontSize: 10.5, fontWeight: 700, letterSpacing: 0.9, textTransform: 'uppercase', color: colors.faint, padding: '0 10px 4px' },
  switcher: { display: 'flex', flexDirection: 'column', gap: 4, padding: '0 4px 16px' },
  switcherLabel: { fontSize: 11, fontWeight: 600, color: colors.muted },
  navLink: { minHeight: 36, padding: '7px 10px', borderRadius: 8, textDecoration: 'none', color: colors.muted, fontSize: 14, fontWeight: 500, display: 'flex', alignItems: 'center', gap: 10 },
  navLinkActive: { backgroundColor: colors.surfaceRaised, color: colors.primary, fontWeight: 600, boxShadow: `inset 0 0 0 1px ${colors.border}` },
  navLabel: { flex: 1, display: 'inline-flex', alignItems: 'center', justifyContent: 'space-between' },
  badge: { display: 'inline-flex', alignItems: 'center', justifyContent: 'center', marginLeft: 10, minWidth: 20, height: 20, padding: '0 6px', borderRadius: 10, backgroundColor: colors.warning, color: colors.onWarning, fontSize: 11, fontWeight: 700, lineHeight: 1 },

  // Connection and theme, the assistant, the API schema: one quiet card at the bottom.
  sidebarFooter: { marginTop: 'auto', padding: 12, fontSize: 12, display: 'flex', flexDirection: 'column', gap: 10, alignItems: 'stretch', border: `1px solid ${colors.border}`, borderRadius: 12, backgroundColor: colors.bg },
  link: { color: colors.faint, textDecoration: 'none', fontSize: 12 },
  footerRow: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },

  statusPill: { display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: 12.5, fontWeight: 500 },
  statusDot: { width: 8, height: 8, borderRadius: '50%' },
  statusDotOk: { backgroundColor: colors.success, boxShadow: `0 0 0 3px ${colors.primaryRing}` },
  statusDotOff: { backgroundColor: colors.danger, boxShadow: `0 0 0 3px ${colors.dangerBg}` },

  themeSwitch: { display: 'inline-flex', padding: 2, gap: 2, borderRadius: 8, backgroundColor: colors.surfaceRaised },
  themeBtn: { display: 'flex', alignItems: 'center', justifyContent: 'center', width: 30, height: 26, border: 'none', borderRadius: 6, backgroundColor: 'transparent', color: colors.faint, cursor: 'pointer' },
  themeBtnActive: { backgroundColor: colors.surface, color: colors.primary, boxShadow: colors.shadow },

  outdated: { padding: 12, marginBottom: 16, borderRadius: 8, backgroundColor: colors.warningBg, color: colors.warning, border: `1px solid ${colors.warning}`, fontSize: 13 },
  main: { flex: 1, minWidth: 0, maxWidth: 1320, padding: '28px 36px', width: '100%' },
};

// Global styles for the spinner animation
const styleSheet = document.createElement('style');
styleSheet.textContent = `
  @keyframes spin {
    to { transform: rotate(360deg); }
  }
`;
document.head.appendChild(styleSheet);
