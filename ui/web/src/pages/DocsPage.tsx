/**
 * Documentation page: the repository's own Markdown (README and docs/*.md),
 * served by the API and rendered here, with the index grouped by section and
 * links to the previous and next page. Routes: #/docs/<page>#<anchor>.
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

/** The index grouped by section, in reading order. */
function sections(pages: DocSummary[]): [string, DocSummary[]][] {
  const groups = new Map<string, DocSummary[]>();
  for (const p of pages) groups.set(p.section, [...(groups.get(p.section) || []), p]);
  return [...groups.entries()];
}

function titleOf(pages: DocSummary[], name: string): string {
  return pages.find((p) => p.name === name)?.title || name;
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
  const [anchor, setAnchor] = useState(() => docRoute()[1]);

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
      const [name, target] = docRoute();
      if (name) setCurrentName(name);
      setAnchor(target);
      // Same page, another heading: the effect below would not see a change.
      if (target) document.getElementById(target)?.scrollIntoView({ block: 'start' });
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

  // Scroll to the heading the route names, once the page that holds it is rendered.
  useEffect(() => {
    if (!page) return;
    if (anchor) document.getElementById(anchor)?.scrollIntoView({ block: 'start' });
    else window.scrollTo({ top: 0 });
  }, [page, anchor]);

  const resolver: LinkResolver = (href) => page ? makeResolver(page)(href) : { href, external: false };

  if (loading) return <div style={s.empty}>Loading documentation…</div>;
  if (error && pages.length === 0) return <div style={s.error}>{error}</div>;
  if (pages.length === 0) return <div style={s.empty}>No documentation pages found.</div>;

  return (
    <div>
      <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 16, gap: 12 }}>
        <h2 style={s.h2}>Documentation</h2>
        {page && <span style={{ ...s.muted, ...s.mono, minWidth: 0, overflowWrap: 'anywhere' }}>{page.path}</span>}
      </div>
      {error && <div style={s.error}>{error}</div>}
      {/* minmax(0, 1fr): a plain 1fr grows to its widest code block or table and
          pushes the page past the window; this way those scroll inside the page. */}
      <div style={{ display: 'grid', gridTemplateColumns: '220px minmax(0, 1fr)', gap: 16, alignItems: 'start' }}>
        <nav style={{ ...s.card, padding: 8, position: 'sticky', top: 16 }}>
          {sections(pages).map(([section, items]) => (
            <div key={section} style={{ marginBottom: 6 }}>
              <div style={{ ...s.muted, fontSize: 11, fontWeight: 600, textTransform: 'uppercase', letterSpacing: 0.4, padding: '8px 10px 4px' }}>
                {section}
              </div>
              {items.map((p) => (
                <a
                  key={p.name}
                  href={`#/docs/${p.name}`}
                  style={{
                    display: 'block',
                    padding: '6px 10px',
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
            </div>
          ))}
        </nav>
        <div style={{ ...s.card, minHeight: 400, minWidth: 0, padding: '20px 24px' }}>
          {pageLoading ? (
            <div style={s.empty}>Loading page…</div>
          ) : page ? (
            <>
              <Markdown
                text={page.markdown}
                resolver={resolver}
                imageResolver={(src) => /^[a-z]+:/i.test(src) ? null : `/api/documentation/image?path=${encodeURIComponent(joinRepoPath(page.base, src))}`}
              />
              <div style={{ ...s.row, justifyContent: 'space-between', marginTop: 32, paddingTop: 16, borderTop: `1px solid ${colors.border}` }}>
                {page.previous ? <a href={`#/docs/${page.previous}`} style={{ color: colors.primary }}>← {titleOf(pages, page.previous)}</a> : <span />}
                {page.next ? <a href={`#/docs/${page.next}`} style={{ color: colors.primary }}>{titleOf(pages, page.next)} →</a> : <span />}
              </div>
            </>
          ) : (
            <div style={s.empty}>Select a page from the menu</div>
          )}
        </div>
      </div>
    </div>
  );
}
