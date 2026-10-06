/**
 * The documentation as a static site (GitHub Pages): the Web UI's
 * Documentation page on its own, under a slim header (logo, a link to the
 * repository, the theme), reading the files api/docs_site.py writes instead
 * of the API. Built by vite.docs.config.ts from the same index.html; nothing
 * here runs in the local Web UI.
 */

import React, { useEffect, useMemo, useState, type CSSProperties } from 'react';
import ReactDOM from 'react-dom/client';
import { DocsPage } from '../pages/DocsPage';
import { Logo } from '../components/Logo';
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
    <>
      <header style={styles.header}>
        <a href="#/docs" style={styles.brand}>
          <Logo size={30} />
          <span style={styles.brandTitle}>Cactus</span>
          <span style={styles.brandSub}>Documentation</span>
        </a>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          {site?.repository && <a href={site.repository} target="_blank" rel="noopener" style={styles.repoLink}>GitHub</a>}
          <ThemeToggle />
        </div>
      </header>
      <main style={styles.main}>
        {error ? <div style={s.error}>{error}</div> : source ? <DocsPage source={source} /> : <div style={s.empty}>Loading documentation…</div>}
      </main>
    </>
  );
}

const styles: Record<string, CSSProperties> = {
  // Not sticky: the page's index and headings columns stick to the top of the window.
  header: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 16, height: 56, padding: '0 clamp(16px, 4vw, 36px)', borderBottom: `1px solid ${colors.border}`, backgroundColor: colors.sidebar },
  brand: { display: 'flex', alignItems: 'center', gap: 10, textDecoration: 'none', color: colors.text },
  brandTitle: { fontSize: 18, fontWeight: 700, letterSpacing: 0.2 },
  brandSub: { fontSize: 13, color: colors.muted },
  repoLink: { fontSize: 13, fontWeight: 600, color: colors.muted, textDecoration: 'none' },
  iconButton: { display: 'flex', alignItems: 'center', justifyContent: 'center', width: 32, height: 30, border: `1px solid ${colors.border}`, borderRadius: 8, backgroundColor: colors.surface, color: colors.muted, cursor: 'pointer' },
  // The Web UI's main column, without the sidebar.
  main: { maxWidth: 1320, margin: '0 auto', padding: '28px clamp(16px, 4vw, 36px)', width: '100%' },
};

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <DocsSite />
  </React.StrictMode>
);
