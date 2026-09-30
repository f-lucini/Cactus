/**
 * Main App component for the Cactus Web UI.
 *
 * Four pages behind a hash (#/sessions, #/reports, #/settings, #/docs): no
 * router dependency, and any path the API serves the SPA on lands here.
 * Layout is a fixed sidebar (logo, nav, connection status, theme switch, and
 * at its bottom right the help assistant) plus the page.
 */

import { Component, useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { SessionsPage } from './pages/SessionsPage';
import { PermissionsPage } from './pages/PermissionsPage';
import { ReportsPage } from './pages/ReportsPage';
import { SettingsPage } from './pages/SettingsPage';
import { DocsPage } from './pages/DocsPage';
import { NotificationBanner } from './components/NotificationBanner';
import { AssistantButton } from './components/AssistantPanel';
import { useNotifications, useWebSocket } from './hooks';
import { getPreferences, getSession, getSessions, savePreferences } from './api';
import { authHeaders } from './auth';
import { applyTheme, colors, loadThemeMode, resolveTheme, saveThemeMode, type ThemeMode } from './ui';
import type { NotificationRecord, PermissionRequestInfo, WSEvent } from './types';

type Page = 'sessions' | 'permissions' | 'reports' | 'settings' | 'docs';

// The API revision this build relies on (api/main.py API_REVISION). A server
// started before an upgrade reports a lower one: the page asks for a restart
// instead of failing on a field that server does not send. The same number is
// in index.html, for the other way round: a server newer than this build.
const REQUIRED_API_REVISION = 8;

const NAV: { to: Page; label: string; icon: ReactNode }[] = [
  { to: 'sessions', label: 'Sessions', icon: <IconGrid /> },
  { to: 'permissions', label: 'Permissions', icon: <IconShield /> },
  { to: 'reports', label: 'Reports', icon: <IconDoc /> },
  { to: 'settings', label: 'Settings', icon: <IconGear /> },
  { to: 'docs', label: 'Documentation', icon: <IconBook /> },
];

// The name is an acronym, spelled out under the title.
// Break after "Cloud" so "Temporary User Sessions" wraps to the second line
const ACRONYM_LINE1 = 'Coding Agents Cloud';
const ACRONYM_LINE2 = 'Temporary User Sessions';

function pageFromHash(): Page {
  const h = window.location.hash.replace(/^#\/?/, '').split(/[/?#]/)[0];
  return h === 'permissions' || h === 'reports' || h === 'settings' || h === 'docs' ? h : 'sessions';
}

export function App() {
  const [page, setPage] = useState<Page>(pageFromHash);
  const [serverStatus, setServerStatus] = useState<'checking' | 'online' | 'offline' | 'signed-out'>('checking');
  const [apiRevision, setApiRevision] = useState<number | null>(null);
  const [pendingCount, setPendingCount] = useState(0);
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

  const { isConnected } = useWebSocket({ onEvent: handleEvent });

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

  return (
    <div style={styles.container}>
      <aside style={styles.sidebar}>
        <Brand />

        <nav style={styles.nav}>
          {NAV.map((item) => (
            <NavLink key={item.to} to={item.to} current={page} icon={item.icon}
              badge={item.to === 'permissions' && pendingCount > 0 ? pendingCount : undefined}>
              {item.label}
            </NavLink>
          ))}
        </nav>

        <div style={styles.sidebarFooter}>
          <div style={{ ...styles.statusPill, ...(isConnected ? styles.statusPillOk : styles.statusPillOff) }}>
            <span style={{ ...styles.statusDot, backgroundColor: isConnected ? colors.success : colors.danger }} />
            {isConnected ? 'Connected' : 'Disconnected'}
          </div>
          <ThemeSwitch current={theme} onChange={chooseTheme} />
          <div style={styles.footerRow}>
            <a href="/api/openapi.json" target="_blank" rel="noopener" style={styles.link}>API schema</a>
            <AssistantButton refreshKey={page === 'settings' ? 0 : 1} />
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
        {/* Shows only when a finished analysis found something dangerous. */}
        <NotificationBanner refreshKey={alertsVersion} onOpenReports={() => { window.location.hash = '#/reports'; }} />
        <ErrorBoundary key={page}>
          {page === 'sessions' && <SessionsPage />}
          {page === 'permissions' && <PermissionsPage />}
          {page === 'reports' && <ReportsPage />}
          {page === 'settings' && <SettingsPage />}
          {page === 'docs' && <DocsPage />}
        </ErrorBoundary>
      </main>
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

function NavLink({ to, current, icon, badge, children }: { to: Page; current: Page; icon: ReactNode; badge?: number; children: ReactNode }) {
  const isActive = current === to;
  return (
    <a href={`#/${to}`} style={{ ...styles.navLink, ...(isActive ? styles.navLinkActive : {}) }}>
      {icon}
      <span style={styles.navLabel}>
        {children}
        {/* A little space after the label, centred on its line. */}
        {badge !== undefined && <span style={styles.badge}>{badge}</span>}
      </span>
    </a>
  );
}

// The logo is a little shorter than the title + subtitle block it sits beside,
// so it reads as an icon rather than a second column of the same weight.
const LOGO_SCALE = 0.82;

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

/**
 * The cactus logo - exact copy of cactus_tracciato_fedele.svg without white background.
 * ViewBox cropped to show only the cactus (removing empty space above/below).
 */
function Logo({ size = 24 }: { size?: number }) {
  // ViewBox: x=280, y=275, width=700, height=780
  // Aspect ratio: 700/780 = 0.897
  // Given height=size, width = size * 0.897
  const width = Math.round(size * (700 / 780));
  return (
    <svg width={width} height={size} viewBox="280 275 700 780" aria-hidden="true" style={{ display: 'block', flexShrink: 0 }}>
      <path d="M 627 295 L 608 296 L 588 300 L 566 308 L 552 316 L 532 333 L 546 349 L 545 360 L 538 365 L 531 364 L 518 350 L 508 373 L 504 392 L 504 438 L 527 458 L 528 467 L 523 473 L 514 474 L 504 466 L 506 769 L 504 776 L 478 770 L 465 764 L 447 752 L 423 727 L 406 695 L 400 676 L 396 647 L 396 500 L 378 501 L 385 515 L 385 522 L 379 528 L 369 527 L 357 509 L 341 518 L 322 540 L 310 570 L 308 590 L 328 607 L 333 615 L 332 621 L 327 626 L 317 626 L 307 617 L 307 668 L 310 693 L 318 723 L 331 751 L 345 771 L 366 792 L 390 808 L 420 820 L 446 825 L 506 826 L 506 854 L 525 869 L 529 875 L 529 881 L 523 888 L 515 888 L 506 881 L 507 934 L 541 925 L 576 919 L 627 916 L 628 912 Z" fill="#14643F"/>
      <path d="M 871 386 L 851 388 L 827 399 L 811 414 L 798 436 L 793 457 L 793 532 L 790 549 L 777 576 L 764 589 L 748 597 L 748 677 L 764 676 L 791 670 L 820 656 L 831 648 L 847 632 L 856 620 L 866 599 L 871 579 Z" fill="#14643F"/>
      <path d="M 628 295 L 629 908 L 627 917 L 617 917 L 651 916 L 695 919 L 747 930 L 747 787 L 742 791 L 733 794 L 728 792 L 724 786 L 725 778 L 747 762 L 747 718 L 824 718 L 856 713 L 879 705 L 899 694 L 914 683 L 933 663 L 948 638 L 957 610 L 946 619 L 939 619 L 931 612 L 931 606 L 936 600 L 960 583 L 960 532 L 958 489 L 944 500 L 935 500 L 929 494 L 929 487 L 934 481 L 956 464 L 955 454 L 950 437 L 944 425 L 927 405 L 906 393 L 891 412 L 884 412 L 877 406 L 877 399 L 885 387 L 872 386 L 872 579 L 867 599 L 857 620 L 848 632 L 831 649 L 820 657 L 791 671 L 764 677 L 748 678 L 747 597 L 749 596 L 747 595 L 747 480 L 749 405 L 745 379 L 739 366 L 721 382 L 717 384 L 711 383 L 705 377 L 705 371 L 730 347 L 710 326 L 681 308 L 662 328 L 654 329 L 647 323 L 647 316 L 660 300 Z" fill="#54A242"/>
      <path d="M 397 500 L 397 647 L 401 676 L 407 695 L 424 727 L 447 751 L 465 763 L 478 769 L 504 775 L 505 650 L 505 691 L 501 692 L 483 677 L 471 656 L 466 632 L 465 563 L 460 544 L 455 534 L 439 515 L 425 506 L 410 501 Z" fill="#54A242"/>
      <path d="M 628 918 L 588 920 L 544 927 L 502 938 L 482 946 L 451 962 L 424 982 L 414 992 L 405 1004 L 402 1010 L 402 1018 L 407 1023 L 422 1029 L 449 1035 L 477 1039 L 551 1045 L 627 1046 Z" fill="#FDB51D"/>
      <path d="M 687 284 L 683 282 L 676 284 L 649 316 L 649 322 L 652 326 L 661 327 L 689 296 L 690 288 Z" fill="#FDB51D"/>
      <path d="M 712 668 L 704 667 L 673 696 L 672 704 L 678 709 L 683 709 L 689 705 L 714 681 L 716 674 Z" fill="#FDB51D"/>
      <path d="M 695 819 L 688 818 L 657 848 L 656 854 L 660 859 L 670 859 L 699 830 L 699 823 Z" fill="#FDB51D"/>
      <path d="M 506 319 L 503 325 L 504 330 L 532 362 L 540 362 L 544 357 L 543 349 L 517 319 Z" fill="#FDB51D"/>
      <path d="M 724 468 L 720 466 L 715 466 L 684 497 L 684 505 L 688 509 L 695 509 L 725 479 L 726 472 Z" fill="#FDB51D"/>
      <path d="M 750 346 L 745 342 L 737 343 L 708 369 L 708 378 L 714 382 L 720 381 L 749 356 L 751 352 Z" fill="#FDB51D"/>
      <path d="M 973 464 L 968 461 L 961 462 L 932 485 L 931 494 L 938 499 L 945 497 L 974 474 L 975 467 Z" fill="#FDB51D"/>
      <path d="M 912 366 L 904 365 L 897 372 L 878 401 L 882 409 L 887 411 L 891 410 L 895 406 L 915 376 L 915 370 Z" fill="#FDB51D"/>
      <path d="M 459 628 L 454 624 L 446 626 L 418 653 L 418 659 L 423 664 L 429 664 L 434 661 L 458 638 L 460 634 Z" fill="#FDB51D"/>
      <path d="M 484 438 L 484 447 L 511 469 L 516 472 L 520 472 L 525 468 L 525 459 L 497 435 L 489 434 Z" fill="#FDB51D"/>
      <path d="M 976 585 L 971 581 L 964 582 L 934 604 L 934 613 L 938 617 L 947 616 L 955 609 L 975 596 L 977 593 Z" fill="#FDB51D"/>
      <path d="M 552 556 L 549 560 L 549 567 L 578 594 L 584 595 L 588 593 L 590 590 L 589 581 L 563 557 L 558 554 Z" fill="#FDB51D"/>
      <path d="M 352 483 L 350 487 L 350 492 L 354 497 L 364 517 L 370 525 L 380 525 L 383 521 L 383 515 L 373 499 L 366 484 L 359 480 Z" fill="#FDB51D"/>
      <path d="M 290 591 L 290 600 L 317 623 L 323 625 L 329 622 L 331 618 L 330 612 L 303 588 L 295 587 Z" fill="#FDB51D"/>
      <path d="M 551 729 L 547 735 L 548 741 L 577 767 L 584 767 L 589 761 L 587 754 L 560 729 Z" fill="#FDB51D"/>
      <path d="M 768 759 L 764 756 L 759 756 L 749 762 L 726 780 L 727 789 L 733 792 L 739 791 L 764 773 L 769 768 Z" fill="#FDB51D"/>
      <path d="M 487 852 L 485 860 L 490 866 L 514 885 L 522 886 L 525 884 L 527 880 L 527 875 L 523 870 L 498 850 L 492 849 Z" fill="#FDB51D"/>
      <path d="M 345 712 L 342 717 L 345 725 L 370 748 L 377 749 L 383 744 L 383 739 L 381 735 L 360 715 L 353 710 Z" fill="#FDB51D"/>
      <path d="M 820 448 L 817 452 L 817 458 L 841 481 L 847 484 L 851 484 L 856 480 L 856 472 L 835 452 L 826 446 Z" fill="#FDB51D"/>
      <path d="M 818 579 L 817 587 L 819 590 L 846 612 L 851 612 L 856 608 L 856 600 L 829 576 L 822 576 Z" fill="#FDB51D"/>
      <path d="M 629 918 L 628 1046 L 728 1043 L 791 1037 L 828 1031 L 854 1023 L 862 1015 L 861 1007 L 855 997 L 847 987 L 833 974 L 810 958 L 777 942 L 741 930 L 703 922 L 658 918 Z" fill="#FD9122"/>
    </svg>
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

  sidebar: { width: 244, flexShrink: 0, backgroundColor: colors.surface, borderRight: `1px solid ${colors.border}`, display: 'flex', flexDirection: 'column', padding: '20px 14px', position: 'sticky', top: 0, height: '100vh' },
  // The logo is a touch shorter than the title plus the two-line subtitle, and
  // centred on it (see LOGO_SCALE).
  brand: { display: 'flex', alignItems: 'center', gap: 12, padding: '4px 2px 20px' },
  brandTitle: { fontSize: 22, fontWeight: 700, color: colors.text, letterSpacing: 0.3, lineHeight: 1.1 },
  // The acronym spelled out: tiny caps with wide tracking, muted (two lines)
  brandSubtitle: { fontSize: 9.5, lineHeight: 1.35, color: colors.faint, textTransform: 'uppercase', letterSpacing: 0.5, marginTop: 3 },

  nav: { display: 'flex', flexDirection: 'column', gap: 2 },
  navLink: { padding: '9px 10px', borderRadius: 8, textDecoration: 'none', color: colors.muted, fontSize: 14, fontWeight: 500, display: 'flex', alignItems: 'center', gap: 10 },
  navLinkActive: { backgroundColor: colors.primaryBg, color: colors.primary },
  navLabel: { flex: 1, display: 'inline-flex', alignItems: 'center' },
  badge: { display: 'inline-flex', alignItems: 'center', justifyContent: 'center', marginLeft: 10, minWidth: 18, height: 18, padding: '0 6px', borderRadius: 9, backgroundColor: colors.warning, color: colors.onWarning, fontSize: 11, fontWeight: 700, lineHeight: 1 },

  sidebarFooter: { marginTop: 'auto', padding: '10px 8px 0', fontSize: 12, display: 'flex', flexDirection: 'column', gap: 10, alignItems: 'flex-start' },
  link: { color: colors.muted, textDecoration: 'none' },
  // The last row: the API schema link, and the assistant's button in the corner.
  footerRow: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', alignSelf: 'stretch' },

  statusPill: { display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: 12, fontWeight: 500, padding: '5px 10px', borderRadius: 20 },
  statusPillOk: { color: colors.success, backgroundColor: colors.primaryBg },
  statusPillOff: { color: colors.danger, backgroundColor: colors.dangerBg },
  statusDot: { width: 7, height: 7, borderRadius: '50%' },

  themeSwitch: { display: 'inline-flex', padding: 2, gap: 2, borderRadius: 8, border: `1px solid ${colors.border}`, backgroundColor: colors.bg },
  themeBtn: { display: 'flex', alignItems: 'center', justifyContent: 'center', width: 28, height: 24, border: 'none', borderRadius: 6, backgroundColor: 'transparent', color: colors.muted, cursor: 'pointer' },
  themeBtnActive: { backgroundColor: colors.primaryBg, color: colors.primary },

  outdated: { padding: 12, marginBottom: 16, borderRadius: 8, backgroundColor: colors.warningBg, color: colors.warning, border: `1px solid ${colors.warning}`, fontSize: 13 },
  main: { flex: 1, minWidth: 0, maxWidth: 1200, padding: '24px 28px', width: '100%' },
};

// Global styles for the spinner animation
const styleSheet = document.createElement('style');
styleSheet.textContent = `
  @keyframes spin {
    to { transform: rotate(360deg); }
  }
`;
document.head.appendChild(styleSheet);
