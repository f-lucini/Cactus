/**
 * The documentation as a static site (GitHub Pages): the Web UI's
 * Documentation page on its own, as wide as the window, with the theme
 * beside its search in place of a header; it reads the files
 * api/docs_site.py writes instead of the API. Built by vite.docs.config.ts from the same index.html; nothing
 * here runs in the local Web UI.
 */

import React, { useEffect, useMemo, useState, type CSSProperties } from 'react';
import ReactDOM from 'react-dom/client';
import { DocsPage } from '../pages/DocsPage';
import { applyTheme, colors, loadThemeMode, resolveTheme, s, saveThemeMode } from '../ui';
import { load, staticSource, type Site } from './source';

function ThemeToggle() {
  const [theme, setTheme] = useState(() => resolveTheme(loadThemeMode()));
  const next = theme === 'dark' ? 'light' : 'dark';
  const choose = () => {
    saveThemeMode(next);
    applyTheme(next);
    setTheme(next);
  };
  return (
    <button type="button" onClick={choose} title={`${next === 'light' ? 'Light' : 'Dark'} theme`} aria-label={`Switch to the ${next} theme`} style={styles.iconButton}>
      {theme === 'dark' ? (
        <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <circle cx="8" cy="8" r="3" stroke="currentColor" strokeWidth="1.4" />
          <path d="M8 1.5v1.8M8 12.7v1.8M14.5 8h-1.8M3.3 8H1.5M12.6 3.4l-1.3 1.3M4.7 11.3l-1.3 1.3M12.6 12.6l-1.3-1.3M4.7 4.7 3.4 3.4" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
      ) : (
        <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path d="M13.5 10.2A6 6 0 0 1 5.8 2.5a6 6 0 1 0 7.7 7.7Z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
        </svg>
      )}
    </button>
  );
}

function DocsSite() {
  const [site, setSite] = useState<Site | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    load<Site>('site.json').then(setSite).catch((e: Error) => setError(e.message));
  }, []);
  const source = useMemo(() => (site ? staticSource(site) : null), [site]);
  return (
    <main style={styles.main}>
      {error ? <div style={s.error}>{error}</div> : source ? <DocsPage source={source} wide toolbar={<ThemeToggle />} /> : <div style={s.empty}>Loading documentation…</div>}
    </main>
  );
}

const styles: Record<string, CSSProperties> = {
  iconButton: { display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0, width: 36, height: 36, border: `1px solid ${colors.borderStrong}`, borderRadius: 9, backgroundColor: colors.surface, color: colors.muted, cursor: 'pointer', textDecoration: 'none' },
  // The Web UI's main column without the sidebar, as wide as the window.
  main: { padding: '24px clamp(16px, 2vw, 32px)', width: '100%' },
};

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <DocsSite />
  </React.StrictMode>
);
