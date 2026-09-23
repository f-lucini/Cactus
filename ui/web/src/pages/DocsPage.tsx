/**
 * Documentation page: the repository's own Markdown (README and docs/*.md),
 * served by the API and rendered here. Routes: #/docs/<page>#<anchor>.
 */

import { useEffect, useRef, useState } from 'react';
import * as api from '../api';
import type { DocPage, DocSummary } from '../types';
import { colors, s } from '../ui';
import { Markdown, type LinkResolver } from '../components/Markdown';

function joinRepoPath(base: string, relative: string): string {
  const out: string[] = base ? base.split('/') : [];
  for (const part of relative.split('/')) {
    if (part === '..') out.pop();
    else if (part && part !== '.') out.push(part);
  }
  return out.join('/');
}

function makeResolver(page: DocPage): LinkResolver {
  return (href) => {
    if (/^https?:\/\//.test(href) || href.startsWith('mailto:')) return { href, external: true };
    if (href.startsWith('#/')) return { href, external: false };
    if (href.startsWith('#')) return { href: `#/docs/${page.name}${href}`, external: false };
    const [path, anchor] = href.split('#');
    return { href: `/api/documentation/file?path=${encodeURIComponent(joinRepoPath(page.base, path))}${anchor ? '#' + anchor : ''}`, external: true };
  };
}

function docRoute(): [string, string] {
  const hash = window.location.hash.replace(/^#\/?/, '');
  const [path, anchor = ''] = hash.split('#');
  const name = path.split('/')[1] || '';
  return [name, anchor];
}

export function DocsPage() {
  const [pages, setPages] = useState<DocSummary[]>([]);
  const [page, setPage] = useState<DocPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [pageLoading, setPageLoading] = useState(false);
  const [currentName, setCurrentName] = useState('');

  // A reply that arrives after the page was left must not touch state.
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  // The index, and the page to show first (from the hash, else the first one).
  useEffect(() => {
    api.getDocs()
      .then((data) => {
        if (!mountedRef.current) return;
        setPages(data);
        const [name] = docRoute();
        const target = name || data[0]?.name || '';
        if (target) setCurrentName(target);
      })
      .catch((e: Error) => { if (mountedRef.current) setError(e.message); })
      .finally(() => { if (mountedRef.current) setLoading(false); });
  }, []);

  useEffect(() => {
    const onHash = () => {
      const [name] = docRoute();
      if (name) setCurrentName(name);
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  // The selected page's Markdown.
  useEffect(() => {
    if (!currentName) return;
    setPageLoading(true);
    setError(null);
    api.getDoc(currentName)
      .then((data) => { if (mountedRef.current) setPage(data); })
      .catch((e: Error) => { if (mountedRef.current) setError(e.message); })
      .finally(() => { if (mountedRef.current) setPageLoading(false); });
  }, [currentName]);

  // Scroll to anchor
  useEffect(() => {
    if (!page) return;
    const [, anchor] = docRoute();
    if (anchor) document.getElementById(anchor)?.scrollIntoView({ block: 'start' });
    else window.scrollTo({ top: 0 });
  }, [page]);

  const resolver: LinkResolver = (href) => page ? makeResolver(page)(href) : { href, external: false };

  if (loading) return <div style={s.empty}>Loading documentation…</div>;
  if (error && pages.length === 0) return <div style={s.error}>{error}</div>;
  if (pages.length === 0) return <div style={s.empty}>No documentation pages found.</div>;

  return (
    <div>
      <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 16 }}>
        <h2 style={s.h2}>Documentation</h2>
        {page && <span style={{ ...s.muted, ...s.mono }}>{page.path}</span>}
      </div>
      {error && <div style={s.error}>{error}</div>}
      <div style={{ display: 'grid', gridTemplateColumns: '220px 1fr', gap: 16, alignItems: 'start' }}>
        <nav style={{ ...s.card, padding: 8, position: 'sticky', top: 16 }}>
          {pages.map((p) => (
            <a
              key={p.name}
              href={`#/docs/${p.name}`}
              style={{
                display: 'block',
                padding: '8px 10px',
                borderRadius: 6,
                fontSize: 13,
                textDecoration: 'none',
                color: p.name === currentName ? colors.primary : p.available ? colors.text : colors.faint,
                backgroundColor: p.name === currentName ? colors.primaryBg : 'transparent',
                fontWeight: p.name === currentName ? 600 : 500,
              }}
            >
              {p.title}
            </a>
          ))}
        </nav>
        <div style={{ ...s.card, minHeight: 400, padding: '20px 24px' }}>
          {pageLoading ? (
            <div style={s.empty}>Loading page…</div>
          ) : page ? (
            <Markdown
              text={page.markdown}
              resolver={resolver}
              imageResolver={(src) => /^[a-z]+:/i.test(src) ? null : `/api/documentation/image?path=${encodeURIComponent(joinRepoPath(page.base, src))}`}
            />
          ) : (
            <div style={s.empty}>Select a page from the menu</div>
          )}
        </div>
      </div>
    </div>
  );
}
