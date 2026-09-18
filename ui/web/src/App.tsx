/**
 * Main App component for the claude-session Web UI.
 */

import React, { useCallback, useEffect, useState } from 'react';
import { Routes, Route, Link, useLocation } from 'react-router-dom';
import { SessionsPage } from './pages/SessionsPage';
import { ReportsPage } from './pages/ReportsPage';
import { useWebSocket, useNotifications } from './hooks';
import type { WSEvent, PermissionRequestInfo } from './types';

export function App() {
  const location = useLocation();
  const [serverStatus, setServerStatus] = useState<'checking' | 'online' | 'offline'>('checking');
  const [pendingCount, setPendingCount] = useState(0);
  const { permission, requestPermission, showNotification } = useNotifications();

  // Check server health
  useEffect(() => {
    const checkHealth = async () => {
      try {
        const response = await fetch('/api/health');
        if (response.ok) {
          setServerStatus('online');
        } else {
          setServerStatus('offline');
        }
      } catch {
        setServerStatus('offline');
      }
    };

    checkHealth();
    const interval = setInterval(checkHealth, 10000);
    return () => clearInterval(interval);
  }, []);

  // Handle WebSocket events
  const handleEvent = useCallback((event: WSEvent) => {
    if (event.type === 'permission_request') {
      setPendingCount((c) => c + 1);
      const request = event.data as unknown as PermissionRequestInfo;
      showNotification(
        'Permission Request',
        request.reason.slice(0, 100),
        () => window.focus()
      );
    } else if (event.type === 'permission_responded') {
      setPendingCount((c) => Math.max(0, c - 1));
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
        <h2>Server Offline</h2>
        <p style={{ marginTop: 8, color: '#6b7280' }}>
          The claude-session API server is not running.
        </p>
        <p style={{ marginTop: 16, fontSize: 14, color: '#9ca3af' }}>
          Start it with: <code style={styles.code}>claude-session-ui</code>
        </p>
      </div>
    );
  }

  return (
    <div style={styles.container}>
      <header style={styles.header}>
        <div style={styles.headerContent}>
          <h1 style={styles.title}>claude-session</h1>
          <nav style={styles.nav}>
            <NavLink to="/" current={location.pathname}>
              Sessions
              {pendingCount > 0 && (
                <span style={styles.badge}>{pendingCount}</span>
              )}
            </NavLink>
            <NavLink to="/reports" current={location.pathname}>
              Reports
            </NavLink>
          </nav>
          <div style={styles.status}>
            <span
              style={{
                ...styles.statusDot,
                backgroundColor: isConnected ? '#22c55e' : '#ef4444',
              }}
            />
            {isConnected ? 'Connected' : 'Disconnected'}
          </div>
        </div>
      </header>

      <main style={styles.main}>
        <Routes>
          <Route path="/" element={<SessionsPage />} />
          <Route path="/reports" element={<ReportsPage />} />
        </Routes>
      </main>

      <footer style={styles.footer}>
        <p>
          claude-session Web UI •{' '}
          <a href="/api/docs" target="_blank" rel="noopener" style={styles.link}>
            API Docs
          </a>
        </p>
      </footer>
    </div>
  );
}

function NavLink({
  to,
  current,
  children,
}: {
  to: string;
  current: string;
  children: React.ReactNode;
}) {
  const isActive = current === to || (to !== '/' && current.startsWith(to));
  return (
    <Link
      to={to}
      style={{
        ...styles.navLink,
        ...(isActive ? styles.navLinkActive : {}),
      }}
    >
      {children}
    </Link>
  );
}

const styles: Record<string, React.CSSProperties> = {
  container: {
    minHeight: '100vh',
    display: 'flex',
    flexDirection: 'column',
  },
  loading: {
    display: 'flex',
    flexDirection: 'column',
    alignItems: 'center',
    justifyContent: 'center',
    minHeight: '100vh',
    color: '#374151',
  },
  spinner: {
    width: 40,
    height: 40,
    border: '3px solid #e5e7eb',
    borderTopColor: '#3b82f6',
    borderRadius: '50%',
    animation: 'spin 1s linear infinite',
    marginBottom: 16,
  },
  code: {
    backgroundColor: '#f3f4f6',
    padding: '4px 8px',
    borderRadius: 4,
    fontFamily: 'monospace',
  },
  header: {
    backgroundColor: '#fff',
    borderBottom: '1px solid #e5e7eb',
    padding: '0 24px',
  },
  headerContent: {
    maxWidth: 1200,
    margin: '0 auto',
    display: 'flex',
    alignItems: 'center',
    height: 64,
    gap: 32,
  },
  title: {
    fontSize: 20,
    fontWeight: 600,
    color: '#111827',
    margin: 0,
  },
  nav: {
    display: 'flex',
    gap: 8,
    flex: 1,
  },
  navLink: {
    padding: '8px 16px',
    borderRadius: 6,
    textDecoration: 'none',
    color: '#4b5563',
    fontSize: 14,
    fontWeight: 500,
    display: 'flex',
    alignItems: 'center',
    gap: 8,
  },
  navLinkActive: {
    backgroundColor: '#eff6ff',
    color: '#2563eb',
  },
  badge: {
    backgroundColor: '#fbbf24',
    color: '#78350f',
    padding: '2px 6px',
    borderRadius: 10,
    fontSize: 11,
    fontWeight: 600,
  },
  status: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
    fontSize: 13,
    color: '#6b7280',
  },
  statusDot: {
    width: 8,
    height: 8,
    borderRadius: '50%',
  },
  main: {
    flex: 1,
    maxWidth: 1200,
    margin: '0 auto',
    padding: 24,
    width: '100%',
  },
  footer: {
    borderTop: '1px solid #e5e7eb',
    padding: '16px 24px',
    textAlign: 'center',
    fontSize: 13,
    color: '#9ca3af',
  },
  link: {
    color: '#3b82f6',
    textDecoration: 'none',
  },
};

// Add global styles for spinner animation
const styleSheet = document.createElement('style');
styleSheet.textContent = `
  @keyframes spin {
    to { transform: rotate(360deg); }
  }
`;
document.head.appendChild(styleSheet);
