/**
 * Documentation page: the repository's own Markdown (README and docs/*.md),
 * served by the API and rendered here. Three columns: the index grouped by
 * section (with a search: page titles, then the sections whose text holds
 * every word, from the API), the page, and its headings ("On this page", in
 * place of the page's own **Topics** list, which GitHub readers keep). The
 * first page opens with a hero made from its title and first paragraph.
 * Routes: #/docs/<page>#<anchor>. The same page is the static documentation
 * site (src/docs-site), which passes its own `source` in place of the API.
 */

import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import * as api from '../api';
import type { DocHit, DocPage, DocSummary } from '../types';
import { colors, s } from '../ui';
import { InlineMarkdown, Markdown, slugify, type LinkResolver } from '../components/Markdown';
import { Logo } from '../components/Logo';

function joinRepoPath(base: string, relative: string): string {
  const out: string[] = base ? base.split('/') : [];
  for (const part of relative.split('/')) {
    if (part === '..') out.pop();
    else if (part && part !== '.') out.push(part);
  }
  return out.join('/');
}

/** Where the pages come from, and where their links to repository files and images point. */
export type DocSource = {
  getDocs: () => Promise<DocSummary[]>;
  getDoc: (name: string) => Promise<DocPage>;
  searchDocs: (query: string) => Promise<DocHit[]>;
  /** A repository file (`src/cli.py`), anchor included; null when it cannot be opened. */
  fileHref: (path: string, anchor: string) => string | null;
  /** An image a page embeds (`docs/images/…`). */
  imageSrc: (path: string) => string;
};

/** The local server's API, as the Web UI has always read it. */
const apiSource: DocSource = {
  getDocs: api.getDocs,
  getDoc: api.getDoc,
  searchDocs: api.searchDocs,
  fileHref: (path, anchor) => `/api/documentation/file?path=${encodeURIComponent(path)}${anchor ? '#' + anchor : ''}`,
  imageSrc: (path) => `/api/documentation/image?path=${encodeURIComponent(path)}`,
};

function makeResolver(page: DocPage, source: DocSource): LinkResolver {
  return (href) => {
    if (/^https?:\/\//.test(href) || href.startsWith('mailto:')) return { href, external: true };
    if (href.startsWith('#/')) return { href, external: false };
    if (href.startsWith('#')) return { href: `#/docs/${page.name}${href}`, external: false };
    const [path, anchor] = href.split('#');
    const file = source.fileHref(joinRepoPath(page.base, path), anchor || '');
    return file ? { href: file, external: true } : { href: `#/docs/${page.name}`, external: false };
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

type Heading = { id: string; label: string };
type Hero = { title: string; subtitle: string; lead: string };
type Layout = { markdown: string; headings: Heading[]; hero: Hero | null };

/** Heading text without its Markdown: `code`, **bold** and [links](…). */
function plain(text: string): string {
  return text.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/[`*]/g, '');
}

/**
 * What the page shows around the Markdown: its `##` headings for the side
 * column (the **Topics** list they replace is left out) and, on the first
 * page, the title and first paragraph as a hero, a bold first sentence
 * becoming its subtitle.
 */
function layout(markdown: string, first: boolean): Layout {
  let lines = markdown.replace(/\r\n/g, '\n').split('\n');
  const topics = lines.findIndex((l) => l.trim() === '**Topics**');
  if (topics >= 0) {
    let end = topics + 1;
    while (end < lines.length && (!lines[end].trim() || /^\s*([-*+]|\d+[.)])\s/.test(lines[end]))) end++;
    lines = [...lines.slice(0, topics), ...lines.slice(end)];
  }
  const headings: Heading[] = [];
  let fenced = false;
  for (const l of lines) {
    if (/^\s*```/.test(l)) fenced = !fenced;
    else if (!fenced && l.startsWith('## ')) headings.push({ id: slugify(l.slice(3).trim()), label: plain(l.slice(3).trim()) });
  }
  let hero: Hero | null = null;
  if (first && lines[0]?.startsWith('# ')) {
    let i = 1;
    while (i < lines.length && !lines[i].trim()) i++;
    const para: string[] = [];
    while (i < lines.length && lines[i].trim()) para.push(lines[i++].trim());
    const text = para.join(' ');
    const bold = /^\*\*([^*]+)\*\*\s*/.exec(text);
    hero = {
      title: lines[0].slice(2).trim(),
      subtitle: bold ? bold[1].replace(/[.:]$/, '') : '',
      lead: bold ? text.slice(bold[0].length) : text,
    };
    lines = lines.slice(i);
  }
  return { markdown: lines.join('\n'), headings, hero };
}

// The hero's button, and the icons beside it a little smaller, centred on it.
const HERO_ACTION_HEIGHT = 40;
const HERO_ICON_SIZE = 32;

// The project's own pages, beside the hero's first button: the same for a fork's site, which is about this project.
const HERO_LINKS: { href: string; label: string; icon: ReactNode }[] = [
  {
    href: 'https://medium.com/@f.lucini_6695/your-coding-agent-has-your-aws-keys-8a49fb5a065c',
    label: 'The article on Medium: Your Coding Agent Has Your AWS Keys',
    // Medium's icon, the M and a cut-off e in a rounded square: Simple Icons 16.39 (CC0), from Medium's own logos
    // and brand guidelines (https://medium.design/logos-and-brand-guidelines-f1a01a733592).
    icon: (
      <svg width={HERO_ICON_SIZE} height={HERO_ICON_SIZE} viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
        <path d="M4.21 0A4.201 4.201 0 0 0 0 4.21v15.58A4.201 4.201 0 0 0 4.21 24h15.58A4.201 4.201 0 0 0 24 19.79v-1.093c-.137.013-.278.02-.422.02-2.577 0-4.027-2.146-4.09-4.832a7.592 7.592 0 0 1 .022-.708c.093-1.186.475-2.241 1.105-3.022a3.885 3.885 0 0 1 1.395-1.1c.468-.237 1.127-.367 1.664-.367h.023c.101 0 .202.004.303.01V4.211A4.201 4.201 0 0 0 19.79 0Zm.198 5.583h4.165l3.588 8.435 3.59-8.435h3.864v.146l-.019.004c-.705.16-1.063.397-1.063 1.254h-.003l.003 10.274c.06.676.424.885 1.063 1.03l.02.004v.145h-4.923v-.145l.019-.005c.639-.144.994-.353 1.054-1.03V7.267l-4.745 11.15h-.261L6.15 7.569v9.445c0 .857.358 1.094 1.063 1.253l.02.004v.147H4.405v-.147l.019-.004c.705-.16 1.065-.397 1.065-1.253V6.987c0-.857-.358-1.094-1.064-1.254l-.018-.004zm19.25 3.668c-1.086.023-1.733 1.323-1.813 3.124H24V9.298a1.378 1.378 0 0 0-.342-.047Zm-1.862 3.632c-.1 1.756.86 3.239 2.204 3.634v-3.634z" />
      </svg>
    ),
  },
  {
    href: 'https://github.com/f-lucini/Cactus',
    label: 'Cactus on GitHub',
    // GitHub's mark (Octicons, MIT).
    icon: (
      <svg width={HERO_ICON_SIZE} height={HERO_ICON_SIZE} viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
        <path d="M8 0c4.42 0 8 3.58 8 8a8.013 8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38 0-.27.01-1.13.01-2.2 0-.75-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 0-.88-.31-1.59-.82-2.15.08-.2.36-1.02-.08-2.12 0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1.53-1.03-2.2-.82-2.2-.82-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46.21-1.61.55-2.33-.66-.15-.24-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.82 1.13.16.45.68 1.31 2.69.94 0 .67.01 1.3.01 1.49 0 .21-.15.45-.55.38A7.995 7.995 0 0 1 0 8c0-4.42 3.58-8 8-8Z" />
      </svg>
    ),
  },
];

/** `text` with the words of `query` marked where a word starts with them, as the search matches. */
function Highlight({ text, query }: { text: string; query: string }) {
  const words = query.split(/\W+/).filter((w) => w.length > 1).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  if (words.length === 0) return <>{text}</>;
  const parts = text.split(new RegExp(`\\b(${words.join('|')})`, 'gi'));
  return <>{parts.map((part, i) => (i % 2 ? <mark key={i}>{part}</mark> : part))}</>;
}

/** The heading the reader is at: the last one above the top of the window. */
function useCurrentHeading(headings: Heading[]): string {
  const [current, setCurrent] = useState('');
  useEffect(() => {
    let frame = 0;
    const update = () => {
      frame = 0;
      let found = headings[0]?.id || '';
      for (const h of headings) {
        const el = document.getElementById(h.id);
        if (el && el.getBoundingClientRect().top < 120) found = h.id;
      }
      setCurrent(found);
    };
    const onScroll = () => { if (!frame) frame = requestAnimationFrame(update); };
    update();
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      window.removeEventListener('scroll', onScroll);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [headings]);
  return current;
}

/**
 * `source`: where the pages come from (the API by default). The static site
 * also passes `wide` (wider side columns, the page as wide as the window) and
 * a `toolbar` shown beside the search; the Web UI passes neither.
 */
export function DocsPage({ source = apiSource, wide = false, toolbar }: { source?: DocSource; wide?: boolean; toolbar?: ReactNode } = {}) {
  const [pages, setPages] = useState<DocSummary[]>([]);
  const [page, setPage] = useState<DocPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [pageLoading, setPageLoading] = useState(false);
  const [currentName, setCurrentName] = useState('');
  const [anchor, setAnchor] = useState(() => docRoute()[1]);
  const [filter, setFilter] = useState('');
  const [hits, setHits] = useState<DocHit[]>([]);

  // A reply that arrives after the page was left must not touch state.
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  // The index, and the page to show first (from the hash, else the first one).
  useEffect(() => {
    source.getDocs()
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

  // The sections that match the search, once typing pauses; a reply to an
  // earlier query is dropped.
  useEffect(() => {
    const query = filter.trim();
    if (query.length < 2) { setHits([]); return; }
    let stale = false;
    const timer = setTimeout(() => {
      source.searchDocs(query)
        .then((found) => { if (!stale && mountedRef.current) setHits(found); })
        .catch(() => { if (!stale && mountedRef.current) setHits([]); });
    }, 200);
    return () => { stale = true; clearTimeout(timer); };
  }, [filter]);

  // The selected page's Markdown.
  useEffect(() => {
    if (!currentName) return;
    setPageLoading(true);
    setError(null);
    source.getDoc(currentName)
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

  const shown = useMemo(() => (page ? layout(page.markdown, !page.previous) : null), [page]);
  const current = useCurrentHeading(shown?.headings || []);

  const resolver: LinkResolver = (href) => page ? makeResolver(page, source)(href) : { href, external: false };

  if (loading) return <div style={s.empty}>Loading documentation…</div>;
  if (error && pages.length === 0) return <div style={s.error}>{error}</div>;
  if (pages.length === 0) return <div style={s.empty}>No documentation pages found.</div>;

  const query = filter.trim().toLowerCase();
  const index = sections(pages)
    .map(([section, items]) => [section, items.filter((p) => !query || p.title.toLowerCase().includes(query) || section.toLowerCase().includes(query))] as const)
    .filter(([, items]) => items.length > 0);
  const file = page ? [page.base, page.path.split(/[\\/]/).pop()].filter(Boolean).join('/') : '';

  return (
    <div className="docs-grid" style={wide ? { ...styles.grid, ...styles.gridWide } : styles.grid}>
      <nav className="docs-nav" style={styles.nav} aria-label="Documentation pages">
        <div style={toolbar ? { ...styles.filterSticky, ...styles.filterRow } : styles.filterSticky}>
        <div className="docs-filter" style={styles.filterBox}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke={colors.faint} strokeWidth={2} strokeLinecap="round" aria-hidden="true">
            <circle cx="11" cy="11" r="7" /><path d="M20 20l-4-4" />
          </svg>
          <input
            type="search"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="Search the docs"
            aria-label="Search the documentation"
            style={styles.filterInput}
          />
        </div>
        {toolbar}
        </div>
        <div className="docs-nav-list" style={styles.navList}>
        {index.map(([section, items]) => (
          <div key={section} style={{ marginBottom: 16 }}>
            <div style={styles.sectionLabel}>{section}</div>
            {items.map((p) => {
              const active = p.name === currentName;
              return (
                <a
                  key={p.name}
                  href={`#/docs/${p.name}`}
                  aria-current={active ? 'page' : undefined}
                  style={{
                    ...styles.navItem,
                    color: active ? colors.primary : p.available ? colors.text : colors.faint,
                    borderLeftColor: active ? colors.primary : colors.border,
                    backgroundColor: active ? colors.primaryBg : undefined, // unset, so the hover in index.html shows
                    fontWeight: active ? 600 : 450,
                  }}
                >
                  {p.title}
                </a>
              );
            })}
          </div>
        ))}
        {query && hits.length > 0 && (
          <div style={{ marginBottom: 16 }}>
            <div style={styles.sectionLabel}>In the pages</div>
            {hits.map((h) => (
              <a key={`${h.page}#${h.anchor}`} className="docs-hit" href={`#/docs/${h.page}${h.anchor ? '#' + h.anchor : ''}`} style={styles.hit}>
                <span style={styles.hitHeading}>{h.heading}</span>
                {h.heading !== h.title && <span style={styles.hitPage}>{h.title}</span>}
                <span style={styles.hitSnippet}><Highlight text={h.snippet} query={query} /></span>
              </a>
            ))}
          </div>
        )}
        {index.length === 0 && hits.length === 0 && <div style={{ ...s.muted, padding: '4px 10px' }}>Nothing matches.</div>}
        </div>
      </nav>

      <article style={wide ? { ...styles.article, maxWidth: 'none' } : styles.article}>
        {error && <div style={s.error}>{error}</div>}
        {pageLoading && !page ? (
          <div style={s.empty}>Loading page…</div>
        ) : page && shown ? (
          <div style={{ opacity: pageLoading ? 0.5 : 1, transition: 'opacity 0.15s' }}>
            {shown.hero ? (
              <section style={styles.hero}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 16 }}>
                  <Logo size={64} />
                  <div>
                    <h1 id={slugify(shown.hero.title)} style={styles.heroTitle}>{shown.hero.title}</h1>
                    {shown.hero.subtitle && <div style={styles.heroSubtitle}>{shown.hero.subtitle}</div>}
                  </div>
                </div>
                <p style={styles.heroLead}><InlineMarkdown text={shown.hero.lead} resolver={resolver} /></p>
                <div style={styles.heroActions}>
                  {page.next && <a href={`#/docs/${page.next}`} style={styles.heroButton}>{titleOf(pages, page.next)} →</a>}
                  <div style={styles.heroLinks}>
                    {HERO_LINKS.map((link) => (
                      <a key={link.href} className="docs-hero-link" href={link.href} target="_blank" rel="noopener noreferrer"
                        aria-label={link.label} title={link.label} style={styles.heroLink}>
                        {link.icon}
                      </a>
                    ))}
                  </div>
                </div>
              </section>
            ) : (
              <div style={styles.eyebrow}>{page.section}</div>
            )}
            <Markdown
              doc
              text={shown.markdown}
              resolver={resolver}
              imageResolver={(src) => /^[a-z]+:/i.test(src) ? null : source.imageSrc(joinRepoPath(page.base, src))}
            />
            <div style={styles.pager}>
              {page.previous ? (
                <a href={`#/docs/${page.previous}`} style={styles.pagerCard}>
                  <span style={styles.pagerLabel}>Previous</span>
                  <span style={styles.pagerTitle}>← {titleOf(pages, page.previous)}</span>
                </a>
              ) : <span />}
              {page.next ? (
                <a href={`#/docs/${page.next}`} style={{ ...styles.pagerCard, alignItems: 'flex-end', textAlign: 'right' }}>
                  <span style={styles.pagerLabel}>Next</span>
                  <span style={styles.pagerTitle}>{titleOf(pages, page.next)} →</span>
                </a>
              ) : <span />}
            </div>
          </div>
        ) : (
          <div style={s.empty}>Select a page from the menu</div>
        )}
      </article>

      <aside className="docs-rail" style={styles.rail} aria-label="On this page">
        {shown && shown.headings.length > 0 && (
          <>
            <div style={styles.sectionLabel}>On this page</div>
            {shown.headings.map((h) => (
              <a
                key={h.id}
                href={`#/docs/${page!.name}#${h.id}`}
                style={{ ...styles.railItem, color: h.id === current ? colors.primary : colors.muted, fontWeight: h.id === current ? 600 : 400 }}
              >
                {h.label}
              </a>
            ))}
          </>
        )}
        {file && <div style={styles.railFile}>{file}</div>}
      </aside>
    </div>
  );
}

const styles: Record<string, CSSProperties> = {
  // minmax(0, 1fr): a plain 1fr grows to its widest code block or table and
  // pushes the page past the window; this way those scroll inside the page.
  // The narrow-window layouts are in index.html (.docs-grid, .docs-nav, .docs-rail).
  grid: { display: 'grid', gridTemplateColumns: '210px minmax(0, 1fr) 180px', gap: 32, alignItems: 'start' },
  gridWide: { gridTemplateColumns: '280px minmax(0, 1fr) 260px', gap: 40 },
  // The search stays at the top of the column and only the list under it scrolls, its scrollbar starting below the search.
  nav: { position: 'sticky', top: 16, maxHeight: 'calc(100vh - 32px)', display: 'flex', flexDirection: 'column', minHeight: 0, fontSize: 13 },
  navList: { flex: '1 1 auto', minHeight: 0, overflowY: 'auto', overflowX: 'hidden', scrollbarGutter: 'stable', paddingBottom: 16 },
  // Its width is the column's, never more.
  filterSticky: { flex: '0 0 auto', paddingBottom: 14, marginBottom: 4, backgroundColor: colors.bg },
  filterRow: { display: 'flex', alignItems: 'center', gap: 8 },
  filterBox: { display: 'flex', alignItems: 'center', gap: 8, width: '100%', minWidth: 0, height: 36, padding: '0 10px', border: `1px solid ${colors.borderStrong}`, borderRadius: 9, backgroundColor: colors.surface },
  filterInput: { flex: 1, minWidth: 0, border: 'none', outline: 'none', background: 'transparent', color: colors.text, fontSize: 13, padding: '8px 0', fontFamily: 'inherit' },
  sectionLabel: { fontSize: 10.5, fontWeight: 700, letterSpacing: 0.8, textTransform: 'uppercase', color: colors.faint, padding: '0 10px 6px' },
  hit: { display: 'flex', flexDirection: 'column', gap: 1, padding: '7px 10px', borderRadius: 8, textDecoration: 'none', color: colors.text },
  hitHeading: { fontWeight: 550, lineHeight: 1.35 },
  hitPage: { fontSize: 11.5, color: colors.faint },
  hitSnippet: { fontSize: 12, lineHeight: 1.4, color: colors.muted, display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' },
  navItem: { display: 'block', padding: '6px 10px', borderLeft: '2px solid', textDecoration: 'none', lineHeight: 1.35 },
  article: { minWidth: 0, maxWidth: 760, paddingBottom: 48 },
  eyebrow: { fontSize: 12, color: colors.faint, letterSpacing: 0.3, marginBottom: 8 },
  hero: { display: 'flex', flexDirection: 'column', gap: 16, padding: '28px 30px 26px', marginBottom: 28, border: `1px solid ${colors.border}`, borderRadius: 16, backgroundColor: colors.surface },
  heroTitle: { fontSize: 38, lineHeight: 1, fontWeight: 750, letterSpacing: -0.5, margin: 0, scrollMarginTop: 16 },
  heroSubtitle: { fontSize: 11, letterSpacing: 1.2, textTransform: 'uppercase', color: colors.muted, marginTop: 8 },
  // Justified: its lines end at the hero's right edge, where the links below end too, whatever the width.
  heroLead: { fontSize: 16, lineHeight: 1.6, color: colors.text, margin: 0, textAlign: 'justify' },
  heroActions: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 10 },
  // Pushed to the right of the row; on a narrow screen they wrap under the button.
  heroLinks: { display: 'flex', alignItems: 'center', gap: 22, marginLeft: 'auto' },
  heroLink: { display: 'inline-flex', color: colors.muted, textDecoration: 'none', lineHeight: 0 },
  heroButton: { display: 'inline-block', boxSizing: 'border-box', height: HERO_ACTION_HEIGHT, lineHeight: `${HERO_ACTION_HEIGHT - 20}px`, padding: '10px 18px', borderRadius: 8, backgroundColor: colors.primary, color: colors.onPrimary, fontWeight: 650, fontSize: 14, textDecoration: 'none' },
  pager: { display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 12, marginTop: 40, paddingTop: 20, borderTop: `1px solid ${colors.border}` },
  pagerCard: { display: 'flex', flexDirection: 'column', gap: 2, padding: '12px 16px', border: `1px solid ${colors.border}`, borderRadius: 10, textDecoration: 'none', color: colors.text, backgroundColor: colors.surface },
  pagerLabel: { fontSize: 11.5, color: colors.faint },
  pagerTitle: { fontSize: 14.5, fontWeight: 600 },
  rail: { position: 'sticky', top: 16, maxHeight: 'calc(100vh - 32px)', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 2, fontSize: 12.5 },
  railItem: { display: 'block', padding: '4px 10px', textDecoration: 'none', lineHeight: 1.4 },
  railFile: { ...s.mono, fontSize: 11, color: colors.faint, margin: '12px 10px 0', paddingTop: 12, borderTop: `1px solid ${colors.border}`, overflowWrap: 'anywhere' },
};
