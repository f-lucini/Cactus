/**
 * A small Markdown renderer for the tool's own text: the activity reports and
 * the documentation pages. Headings (with GitHub-style ids, so `#anchor`
 * links work), paragraphs, fenced code, tables, nested bullet and numbered
 * lists, block quotes, rules; bold, italic, code spans and links inline.
 *
 * With `doc`, the documentation's look on top of that: a lead paragraph under
 * the title, numbered `Step N:` headings, code blocks with a copy button,
 * block quotes as callouts (amber when they start with **Warning** or
 * **Approximate**), images as framed figures (a click opens them at full
 * size, over the page: a click outside or Escape closes them), the README's `<img>` screenshots side by side, and a list after an
 * `<!-- cards -->` comment as a grid of cards. The comment is invisible on
 * GitHub, where the same list reads as a plain list.
 */

import { Fragment, useEffect, useState, type CSSProperties, type ReactNode } from 'react';
import { colors, s } from '../ui';

export function slugify(text: string): string {
  return text
    .toLowerCase()
    .replace(/`/g, '')
    .replace(/[^\w\s-]/g, '')
    .trim()
    .replace(/\s+/g, '-');
}

// Source only: `inline` is recursive, so each call compiles its own matcher.
// A single shared /g regex would have its `lastIndex` reset by the inner call
// and the outer loop would match the same token again, for ever.
const INLINE = /(\\[\\`*_\[\]()#|!]|\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)\s]+\)|(?<![\w*])\*[^*\s][^*]*\*(?!\w)|(?<![\w_])_[^_\s][^_]*_(?![\w_]))/;

/** Where a link goes: the page decides (in-page anchors, repository files, app routes). */
export type LinkResolver = (href: string) => { href: string; external: boolean };

const defaultResolver: LinkResolver = (href) => ({ href, external: /^https?:\/\//.test(href) });

/**
 * Links whose target may be followed: web and mail links, in-page and app
 * routes, relative paths. Reports carry text the container wrote, so any other
 * scheme (javascript:, data:, vbscript:...) is shown as text, never as a link.
 */
function isSafeHref(href: string): boolean {
  // The browser's own URL parser, so what is checked is what a click would open
  // (it drops leading control characters and inner tabs, for one).
  try {
    return ['http:', 'https:', 'mailto:'].includes(new URL(href, window.location.href).protocol);
  } catch {
    return false;
  }
}

// Set per render by <Markdown>; the inline parser is a plain function.
let resolveLink: LinkResolver = defaultResolver;

/**
 * A code span that may wrap after `.`, `/` or `:` (a line break
 * opportunity, nothing copied): long keys and ARNs then fit a table column
 * without being cut in the middle of a word or widening the page.
 */
function breakable(code: string): ReactNode[] {
  return code.split(/(?<=[./:])/).flatMap((part, i) => (i ? [<wbr key={i} />, part] : [part]));
}

function inline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  const re = new RegExp(INLINE.source, 'g');
  let last = 0;
  let m: RegExpExecArray | null;
  let key = 0;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const token = m[0];
    if (token.startsWith('\\')) out.push(token.slice(1)); // an escaped character, as in Markdown: `\[` is a bracket
    else if (token.startsWith('**')) out.push(<strong key={key++}>{inline(token.slice(2, -2))}</strong>);
    else if (token.startsWith('`')) out.push(<code key={key++} style={styles.code}>{breakable(token.slice(1, -1))}</code>);
    else if (token.startsWith('[')) {
      const link = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(token)!;
      const { href, external } = resolveLink(link[2]);
      if (!isSafeHref(link[2]) || !isSafeHref(href)) {
        out.push(token);
        last = m.index + token.length;
        continue;
      }
      out.push(
        <a key={key++} href={href} target={external ? '_blank' : undefined} rel={external ? 'noopener' : undefined} style={styles.link}>
          {inline(link[1])}
        </a>
      );
    } else out.push(<em key={key++}>{inline(token.slice(1, -1))}</em>);
    last = m.index + token.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

/** One line of inline Markdown (bold, code, links), for text a page lays out itself. */
export function InlineMarkdown({ text, resolver }: { text: string; resolver?: LinkResolver }) {
  resolveLink = resolver || defaultResolver;
  return <>{inline(text)}</>;
}

type ListItem = { text: string; indent: number; ordered: boolean; number: number };

function renderList(items: ListItem[], key: number, doc: boolean): ReactNode {
  // Group by indentation: an item deeper than the previous one starts a sublist.
  const base = items[0].indent;
  const nodes: ReactNode[] = [];
  let i = 0;
  while (i < items.length) {
    const item = items[i];
    const children: ListItem[] = [];
    let j = i + 1;
    while (j < items.length && items[j].indent > base) children.push(items[j++]);
    nodes.push(
      <li key={i} style={{ marginBottom: doc ? 5 : 3 }}>
        {inline(item.text)}
        {children.length > 0 && renderList(children, i, doc)}
      </li>
    );
    i = j;
  }
  const style = doc
    ? { marginLeft: 22, marginBottom: base === 0 ? 14 : 2, fontSize: 15, lineHeight: 1.65 }
    : { marginLeft: 22, marginBottom: base === 0 ? 10 : 2, fontSize: 14, lineHeight: 1.55 };
  // A code block between two items splits the list in two; `start` keeps the
  // second half numbered from where the first left off.
  return items[0].ordered
    ? <ol key={key} start={items[0].number} style={style}>{nodes}</ol>
    : <ul key={key} style={style}>{nodes}</ul>;
}

// Line icons for the cards, by the emoji the Markdown puts first (GitHub shows
// the emoji), keyed without the variation selector (U+FE0F) that EMOJI leaves
// out. Every card emoji of the docs needs one: another is shown as it is, and
// stands out from the green line icons.
const CARD_ICONS: Record<string, ReactNode> = {
  // A padlock with its keyhole: the security invariants (🔐 is the session policy's).
  '🔒': <><rect x="4" y="10" width="16" height="11" rx="2" /><path d="M8 10V7a4 4 0 0 1 8 0v3" /><path d="M12 14v3" /></>,
  '🧭': <><circle cx="12" cy="12" r="9" /><path d="M15.5 8.5l-2 5-5 2 2-5z" /></>,
  // A building with columns: data kept in your accounts.
  '🏦': <><path d="M3 10l9-6 9 6" /><path d="M5 10v8" /><path d="M10 10v8" /><path d="M14 10v8" /><path d="M19 10v8" /><path d="M3 21h18" /></>,
  '🔌': <><path d="M9 3v5" /><path d="M15 3v5" /><path d="M6 8h12v3a6 6 0 0 1-12 0z" /><path d="M12 17v4" /></>,
  '📁': <><path d="M3 6a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" /></>,
  '📋': <><rect x="5" y="4" width="14" height="17" rx="2" /><path d="M9 4V3h6v1" /><path d="M9 10h6" /><path d="M9 14h6" /></>,
  '🗓': <><rect x="3" y="5" width="18" height="16" rx="2" /><path d="M3 10h18" /><path d="M8 3v4" /><path d="M16 3v4" /></>,
  '✅': <><circle cx="12" cy="12" r="9" /><path d="M8 12l3 3 5-6" /></>,
  // A bin: deleting resources (the destructive guard).
  '🗑': <><path d="M4 7h16" /><path d="M9 7V4h6v3" /><path d="M6 7l1 13h10l1-13" /><path d="M10 11v6" /><path d="M14 11v6" /></>,
  // Two people, one in front: a role worn on someone's behalf (the cactus role).
  '🎭': <><circle cx="9" cy="8" r="3" /><path d="M3 20a6 6 0 0 1 12 0" /><path d="M15 5a3 3 0 0 1 0 6" /><path d="M17 14a6 6 0 0 1 4 6" /></>,
  '🧱': <><path d="M21 8l-9-5-9 5 9 5 9-5z" /><path d="M3 8v8l9 5 9-5V8" /><path d="M12 13v8" /></>,
  '🔐': <><rect x="5" y="11" width="14" height="10" rx="2" /><path d="M8 11V7a4 4 0 0 1 8 0v4" /></>,
  '🌐': <><circle cx="12" cy="12" r="9" /><path d="M3 12h18" /><path d="M12 3a14 14 0 0 1 0 18a14 14 0 0 1 0-18z" /></>,
  '🛡': <><path d="M12 3l8 3v6c0 5-3.4 8-8 9-4.6-1-8-4-8-9V6l8-3z" /><path d="M9 12l2 2 4-4" /></>,
  '🙋': <><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z" /><path d="M10 9.5a2 2 0 1 1 2.8 1.8c-.5.3-.8.7-.8 1.2V13" /><path d="M12 16h.01" /></>,
  '🔍': <><circle cx="11" cy="11" r="7" /><path d="M20 20l-4-4" /></>,
  '💰': <><circle cx="12" cy="12" r="9" /><path d="M12 7v10" /><path d="M15 9.5c0-1.2-1.3-2-3-2s-3 .8-3 2 1.3 1.8 3 2.3 3 1 3 2.3-1.3 2.2-3 2.2-3-.8-3-2" /></>,
  '🪪': <><rect x="3" y="5" width="18" height="14" rx="2" /><circle cx="9" cy="11" r="2" /><path d="M6 16c.6-1.2 1.7-2 3-2s2.4.8 3 2" /><path d="M15 10h3" /><path d="M15 14h3" /></>,
  '🎯': <><circle cx="12" cy="12" r="9" /><circle cx="12" cy="12" r="5" /><path d="M12 12h.01" /></>,
  '⏱': <><circle cx="12" cy="13" r="8" /><path d="M12 9v4l2.5 2.5" /><path d="M10 2h4" /></>,
  '🚫': <><circle cx="12" cy="12" r="9" /><path d="M5.6 5.6l12.8 12.8" /></>,
  '📜': <><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" /><path d="M14 3v5h5" /><path d="M9 13h6" /><path d="M9 17h6" /></>,
  '🤖': <><rect x="4" y="8" width="16" height="12" rx="2" /><path d="M12 8V4" /><path d="M12 3h.01" /><path d="M9 13v2" /><path d="M15 13v2" /><path d="M2 14h2" /><path d="M20 14h2" /></>,
  '🚨': <><path d="M6 17v-6a6 6 0 0 1 12 0v6" /><path d="M4 17h16" /><path d="M10 21h4" /><path d="M12 2v2" /></>,
  '📊': <><path d="M3 3v18h18" /><path d="M8 16v-4" /><path d="M13 16V8" /><path d="M18 16V9" /></>,
  '🌿': <><path d="M6 3v12" /><circle cx="18" cy="6" r="3" /><circle cx="6" cy="18" r="3" /><path d="M18 9a9 9 0 0 1-9 9" /></>,
  '🧰': <><path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.4-.6-.6-2.4z" /></>,
  '📦': <><path d="M2 4h20v4H2z" /><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8" /><path d="M10 12h4" /></>,
  '☁': <><path d="M7 18a5 5 0 1 1 .9-9.9A6 6 0 0 1 19 10a4 4 0 0 1-1 8z" /></>,
  '🔁': <><path d="M17 2l4 4-4 4" /><path d="M3 11v-1a4 4 0 0 1 4-4h14" /><path d="M7 22l-4-4 4-4" /><path d="M21 13v1a4 4 0 0 1-4 4H3" /></>,
  '📱': <><rect x="7" y="2" width="10" height="20" rx="2" /><path d="M11 18h2" /></>,
  '🖥': <><rect x="2" y="4" width="20" height="13" rx="2" /><path d="M8 21h8" /><path d="M12 17v4" /></>,
  '⌨': <><rect x="2" y="4" width="20" height="16" rx="2" /><path d="M6 9l3 3-3 3" /><path d="M12 15h5" /></>,
  // A star: the repository on GitHub.
  '⭐': <><path d="M12 3l2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3 6.4 20.2l1.1-6.2L3 9.6l6.2-.9z" /></>,
  // A page with a headline and lines: an article.
  '📰': <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M7 8h10" /><path d="M7 12h4" /><path d="M7 16h4" /><path d="M14 12h3v4h-3z" /></>,
  '⚙': <><path d="M4 21v-7" /><path d="M4 10V3" /><path d="M12 21v-9" /><path d="M12 8V3" /><path d="M20 21v-5" /><path d="M20 12V3" /><path d="M1 14h6" /><path d="M9 8h6" /><path d="M17 16h6" /></>,
};

function LineIcon({ children, color = colors.primary, size = 20 }: { children: ReactNode; color?: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={1.8}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" style={{ flexShrink: 0 }}>
      {children}
    </svg>
  );
}

const EMOJI = /^(\p{Extended_Pictographic})️?\s*/u;

/**
 * `- 🧱 **Title**: text` (a feature) or `- [Title](link): text` (where to go),
 * as equal cards in a grid: feature cards three across, link cards two.
 */
function renderCards(items: ListItem[], key: number): ReactNode {
  const cards = items.filter((item) => item.indent === items[0].indent).map((item) => {
    let text = item.text;
    const emoji = EMOJI.exec(text);
    if (emoji) text = text.slice(emoji[0].length);
    const bold = /^\*\*(.+?)\*\*:?\s*(.*)$/.exec(text);
    const link = /^(\[[^\]]+\]\([^)\s]+\)):?\s*(.*)$/.exec(text);
    const [title, body] = bold ? [inline(bold[1]), bold[2]] : link ? [inline(link[1]), link[2]] : [null, text];
    return { icon: emoji?.[1], title, body: body.replace(/^./, (c) => c.toUpperCase()), link: !bold && !!link };
  });
  const links = cards.every((c) => c.link);
  return (
    <div key={key} style={{ display: 'grid', gridTemplateColumns: `repeat(auto-fill, minmax(${links ? 250 : 190}px, 1fr))`, gap: 12, margin: '4px 0 18px' }}>
      {cards.map((c, i) => (
        <div key={i} style={{ ...styles.card, ...(links ? { gap: 6, padding: '14px 16px' } : {}) }}>
          {/* A link card's icon, title and arrow share one line; a feature card's icon stands above. */}
          <div style={links ? styles.cardHead : { display: 'contents' }}>
            {c.icon && (
              <div style={links ? { ...styles.cardIcon, width: 30, height: 30, borderRadius: 8, flexShrink: 0 } : styles.cardIcon}>
                {CARD_ICONS[c.icon] ? <LineIcon>{CARD_ICONS[c.icon]}</LineIcon> : <span style={{ fontSize: links ? 15 : 18 }}>{c.icon}</span>}
              </div>
            )}
            {c.title && (
              <div style={{ fontSize: links ? 14.5 : 15, fontWeight: 650, ...(links ? { whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } : {}) }}>
                {c.title}{links && <span style={{ color: colors.primary }}> →</span>}
              </div>
            )}
          </div>
          <div style={{ fontSize: 13.5, lineHeight: 1.55, color: colors.muted }}>{inline(c.body)}</div>
        </div>
      ))}
    </div>
  );
}

/**
 * An image a click shows at full size over the page, not in another browser
 * window: a click outside it, or Escape, closes it.
 */
function Zoomable({ src, alt, style }: { src: string; alt: string; style: CSSProperties }) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open]);
  return <>
    <img src={src} alt={alt} title="Open at full size" onClick={() => setOpen(true)} style={{ ...style, cursor: 'zoom-in' }} />
    {open && (
      <div role="dialog" aria-modal="true" aria-label={alt || 'Image'} onClick={() => setOpen(false)} style={styles.zoom}>
        <img src={src} alt={alt} onClick={(e) => e.stopPropagation()} style={styles.zoomed} />
      </div>
    )}
  </>;
}

/** A fenced block in the documentation: its language and a copy button above it. */
function CodeBlock({ code, lang }: { code: string; lang: string }) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    navigator.clipboard?.writeText(code).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }).catch(() => undefined);
  };
  return (
    <div style={styles.codeBox}>
      <div style={styles.codeHeader}>
        <span style={{ ...s.mono, fontSize: 11.5, color: colors.faint }}>{lang || 'text'}</span>
        <button type="button" onClick={copy} style={styles.copyButton} aria-label="Copy the code">{copied ? 'Copied' : 'Copy'}</button>
      </div>
      <pre style={{ ...s.pre, whiteSpace: 'pre', border: 'none', borderRadius: 0, margin: 0, padding: '12px 16px', fontSize: 12.5, lineHeight: 1.65, backgroundColor: 'transparent' }}>{code}</pre>
    </div>
  );
}

const LIST_LINE = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const FENCE = /^\s*```/;
const COMMENT = /^\s*<!--\s*(.*?)\s*-->\s*$/;
const WARNING_CALLOUT = /^\*\*(Warning|Approximate|Caution|Important)\b/i;

/** Where an image is served from; null leaves only its alt text. */
export type ImageResolver = (src: string) => string | null;

const IMAGE_LINE = /^!\[([^\]]*)\]\(([^)\s]+)\)\s*$/;
// The README's side-by-side screenshots: `<p>`, `<img src alt width>` tags,
// `</p>` (raw HTML, which GitHub renders and this renderer otherwise shows as text).
const HTML_IMAGES = /^\s*<(p|img)\b/i;
const IMG_TAG = /<img\b[^>]*>/gi;
const IMG_ATTRS = { src: /\bsrc="([^"]*)"/i, alt: /\balt="([^"]*)"/i, width: /\bwidth="(\d+)"/i };
const attr = (tag: string, name: keyof typeof IMG_ATTRS) => IMG_ATTRS[name].exec(tag)?.[1] ?? '';

export function Markdown({ text, resolver, imageResolver, doc = false }: { text: string; resolver?: LinkResolver; imageResolver?: ImageResolver; doc?: boolean }) {
  resolveLink = resolver || defaultResolver;
  const lines = text.replace(/\r\n/g, '\n').split('\n');
  const blocks: ReactNode[] = [];
  let i = 0;
  let key = 0;
  let cards = false;   // an `<!-- cards -->` comment was the last block
  let lead = false;    // the next paragraph is the one under the page title
  while (i < lines.length) {
    const line = lines[i];
    const comment = COMMENT.exec(line);
    if (comment) {
      cards = doc && comment[1] === 'cards';
      i++;
      continue;
    }
    // A fence may be indented, inside a list item; the block is then rendered
    // on its own, with that indentation removed.
    if (FENCE.test(line)) {
      const pad = line.length - line.trimStart().length;
      const lang = line.trim().slice(3).trim();
      const code: string[] = [];
      i++;
      while (i < lines.length && !FENCE.test(lines[i])) code.push(lines[i++].slice(pad));
      i++;
      blocks.push(doc
        ? <CodeBlock key={key++} code={code.join('\n')} lang={lang} />
        : <pre key={key++} style={{ ...s.pre, whiteSpace: 'pre', marginBottom: 12 }}>{code.join('\n')}</pre>);
      lead = false;
      continue;
    }
    if (line.startsWith('|')) {
      const rows: string[][] = [];
      while (i < lines.length && lines[i].startsWith('|')) {
        const cells = lines[i].split(/(?<!\\)\|/).slice(1, -1).map((c) => c.trim().replace(/\\\|/g, '|'));
        if (!cells.every((c) => /^:?-+:?$/.test(c))) rows.push(cells);
        i++;
      }
      // A column of long text (a reason, a description) gets a width of its own, so it reads in a few wide
      // lines instead of a narrow, tall strip: the table then grows past the page and scrolls sideways.
      const widths = (rows[0] || []).map((_, j) => columnWidth(rows.map((r) => r[j] || '')));
      blocks.push(
        <div key={key++} style={{ overflowX: 'auto', marginBottom: doc ? 16 : 12, ...(doc ? styles.tableBox : {}) }}>
          {/* Words whole (no break-word from the page): a table too wide scrolls in its box instead. */}
          <table style={{ borderCollapse: 'collapse', fontSize: 13, width: '100%', wordBreak: 'normal' }}>
            <thead>
              <tr>{rows[0]?.map((c, j) => <th key={j} style={{ ...(doc ? styles.docTh : styles.th), ...widths[j] }}>{inline(c)}</th>)}</tr>
            </thead>
            <tbody>
              {rows.slice(1).map((r, ri) => (
                <tr key={ri}>{r.map((c, j) => <td key={j} style={{ ...(doc ? { ...styles.docTd, ...(ri === rows.length - 2 ? { borderBottom: 'none' } : {}) } : styles.td), ...widths[j] }}>{inline(c)}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      lead = false;
      continue;
    }
    const listMatch = LIST_LINE.exec(line);
    if (listMatch) {
      const items: ListItem[] = [];
      while (i < lines.length) {
        const m = LIST_LINE.exec(lines[i]);
        if (m) {
          items.push({ indent: m[1].length, ordered: /\d/.test(m[2]), number: parseInt(m[2], 10) || 1, text: m[3] });
          i++;
        } else if (FENCE.test(lines[i])) {
          break;  // a code block under an item: its own block, and the list resumes after it
        } else if (lines[i].trim() && /^\s{2,}/.test(lines[i]) && items.length) {
          items[items.length - 1].text += ' ' + lines[i].trim(); // continuation line
          i++;
        } else break;
      }
      blocks.push(cards ? renderCards(items, key++) : renderList(items, key++, doc));
      cards = lead = false;
      continue;
    }
    if (line.startsWith('>')) {
      const quote: string[] = [];
      while (i < lines.length && lines[i].startsWith('>')) quote.push(lines[i++].replace(/^>\s?/, ''));
      const inner = quote.join('\n');
      if (doc) {
        const warning = WARNING_CALLOUT.test(inner.trim());
        const tint = warning ? colors.warning : colors.primary;
        blocks.push(
          <div key={key++} style={{ ...styles.callout, backgroundColor: warning ? colors.warningBg : colors.primaryBg }}>
            <div style={{ marginTop: 2 }}>
              <LineIcon color={tint} size={18}>
                {warning
                  ? <><path d="M12 3l10 18H2L12 3z" /><path d="M12 10v5" /><path d="M12 18h.01" /></>
                  : <><circle cx="12" cy="12" r="9" /><path d="M12 11v5" /><path d="M12 8h.01" /></>}
              </LineIcon>
            </div>
            <div style={{ minWidth: 0, flex: 1 }}>
              <Markdown text={inner} resolver={resolver} doc />
            </div>
          </div>
        );
      } else {
        blocks.push(
          <blockquote key={key++} style={styles.quote}>
            <Markdown text={inner} resolver={resolver} />
          </blockquote>
        );
      }
      lead = false;
      continue;
    }
    if (/^(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      blocks.push(<hr key={key++} style={{ border: 'none', borderTop: `1px solid ${colors.border}`, margin: '18px 0' }} />);
      i++;
      continue;
    }
    const heading = /^(#{1,6}) (.*)$/.exec(line);
    if (heading) {
      const level = heading[1].length;
      const title = heading[2].replace(/\s#+$/, '');
      blocks.push(doc ? docHeading(level, title, key++) : (
        <div key={key++} id={slugify(title)} style={{ fontSize: [26, 21, 17, 15, 14, 13][level - 1], fontWeight: 600, marginTop: level === 1 ? 0 : level === 2 ? 26 : 18, marginBottom: 8, scrollMarginTop: 16, lineHeight: 1.3 }}>
          {inline(title)}
        </div>
      ));
      lead = doc && level === 1;
      i++;
      continue;
    }
    if (doc && HTML_IMAGES.test(line)) {
      const html: string[] = [];
      while (i < lines.length && lines[i].trim()) {
        html.push(lines[i]);
        if (/<\/p>/i.test(lines[i++])) break;
      }
      const images = (html.join(' ').match(IMG_TAG) || []).map((tag) => ({
        src: imageResolver ? imageResolver(attr(tag, 'src')) : null,
        alt: attr(tag, 'alt'),
        width: Math.min(parseInt(attr(tag, 'width'), 10) || 320, 720),
      }));
      blocks.push(
        <div key={key++} style={{ display: 'flex', flexWrap: 'wrap', gap: 16, alignItems: 'flex-start', margin: '8px 0 22px' }}>
          {images.map((im, j) => im.src
            ? <Zoomable key={j} src={im.src} alt={im.alt}
                style={{ width: im.width, maxWidth: '100%', height: 'auto', borderRadius: 12, border: `1px solid ${colors.border}` }} />
            : <span key={j} style={s.muted}>[{im.alt}]</span>)}
        </div>
      );
      lead = false;
      continue;
    }
    const image = IMAGE_LINE.exec(line);
    if (image) {
      const src = imageResolver ? imageResolver(image[2]) : null;
      blocks.push(!src
        ? <p key={key++} style={{ ...s.muted, marginBottom: 10 }}>[{image[1]}]</p>
        : doc
          ? (
            <figure key={key++} style={{ margin: '8px 0 22px' }}>
              {/* A diagram is drawn wider than the page: a click opens it at full size. */}
              <div style={styles.figureFrame}>
                <Zoomable src={src} alt={image[1]} style={{ display: 'block', width: '100%', height: 'auto' }} />
              </div>
              {image[1] && <figcaption style={{ ...s.muted, fontSize: 12.5, textAlign: 'center', marginTop: 8 }}>{image[1]}</figcaption>}
            </figure>
          )
          : <img key={key++} src={src} alt={image[1]} style={{ display: 'block', maxWidth: '100%', margin: '8px 0 14px', borderRadius: 8, background: '#fff' }} />);
      i++;
      continue;
    }
    if (line.trim()) {
      // A paragraph runs until a blank line or the start of another block.
      const para: string[] = [];
      while (i < lines.length && lines[i].trim() && !/^(\||>|#{1,6} )/.test(lines[i]) && !FENCE.test(lines[i]) && !LIST_LINE.test(lines[i]) && !/^(-{3,}|\*{3,})\s*$/.test(lines[i]) && !COMMENT.test(lines[i])) {
        para.push(lines[i++]);
      }
      const style: CSSProperties = !doc
        ? { marginBottom: 10, fontSize: 14, lineHeight: 1.6 }
        : lead
          ? { marginBottom: 16, fontSize: 15.5, lineHeight: 1.6, color: colors.muted }
          : { marginBottom: 14, fontSize: 15, lineHeight: 1.7 };
      blocks.push(<p key={key++} style={style}>{para.map((p, j) => <Fragment key={j}>{j > 0 && ' '}{inline(p)}</Fragment>)}</p>);
      lead = false;
      continue;
    }
    i++;
  }
  return <div style={{ wordBreak: 'break-word' }}>{blocks}</div>;
}

/**
 * The minimum width of a table column whose cells hold long text: about a third of its longest cell's
 * characters per line (so a long cell takes three or four lines), between 260 and 560 pixels. Short
 * columns keep the table's own layout.
 */
export function columnWidth(cells: string[]): CSSProperties {
  const longest = Math.max(0, ...cells.map((c) => c.replace(/\]\([^)]*\)/g, ']').replace(/[`*[\]]/g, '').length));
  if (longest <= 80) return {};
  return { minWidth: Math.min(560, Math.max(260, Math.round((longest / 3) * 7))) };
}

/** A documentation heading: the id GitHub gives it, and a number badge for `Step N: …`. */
function docHeading(level: number, title: string, key: number): ReactNode {
  const id = slugify(title);
  const step = level === 2 ? /^Step (\d+):\s*(.*)$/.exec(title) : null;
  const base: CSSProperties = { scrollMarginTop: 16, lineHeight: 1.25, fontWeight: level === 1 ? 750 : 650 };
  if (level === 1) return <h1 key={key} id={id} style={{ ...base, fontSize: 34, letterSpacing: -0.3, margin: '0 0 12px' }}>{inline(title)}</h1>;
  if (level === 2) {
    return (
      <h2 key={key} id={id} style={{ ...base, fontSize: 22, margin: '36px 0 14px', paddingBottom: 10, borderBottom: `1px solid ${colors.border}`, display: 'flex', alignItems: 'center', gap: 12 }}>
        {step && <span style={styles.stepBadge} aria-hidden="true">{step[1]}</span>}
        <span>{inline(step ? step[2] : title)}</span>
      </h2>
    );
  }
  const size = [17, 15, 14, 13][level - 3];
  return <div key={key} id={id} role="heading" aria-level={level} style={{ ...base, fontSize: size, margin: '24px 0 10px' }}>{inline(title)}</div>;
}

const styles: Record<string, CSSProperties> = {
  code: { ...s.mono, backgroundColor: colors.bg, padding: '1px 5px', borderRadius: 4, fontSize: '0.9em' },
  link: { color: colors.primary, textDecoration: 'none', borderBottom: `1px solid ${colors.primaryBg}` },
  th: { textAlign: 'left', borderBottom: `2px solid ${colors.border}`, padding: '5px 8px', whiteSpace: 'nowrap' },
  td: { borderBottom: `1px solid ${colors.border}`, padding: '5px 8px', verticalAlign: 'top' },
  quote: { borderLeft: `3px solid ${colors.primary}`, backgroundColor: colors.primaryBg, padding: '8px 12px', borderRadius: 6, margin: '0 0 12px' },
  tableBox: { border: `1px solid ${colors.border}`, borderRadius: 10 },
  docTh: { textAlign: 'left', backgroundColor: colors.surfaceRaised, borderBottom: `1px solid ${colors.border}`, padding: '9px 12px', whiteSpace: 'nowrap', fontSize: 12.5, fontWeight: 650, color: colors.muted },
  docTd: { borderBottom: `1px solid ${colors.border}`, padding: '9px 12px', verticalAlign: 'top', lineHeight: 1.55 },
  callout: { display: 'flex', gap: 12, padding: '12px 16px 0', borderRadius: 10, margin: '4px 0 16px', border: `1px solid ${colors.border}` },
  card: { display: 'flex', flexDirection: 'column', gap: 10, padding: 18, border: `1px solid ${colors.border}`, borderRadius: 12, backgroundColor: colors.surface, minWidth: 0 },
  cardHead: { display: 'flex', alignItems: 'center', gap: 10, minWidth: 0 },
  cardIcon: { width: 38, height: 38, borderRadius: 10, backgroundColor: colors.primaryBg, display: 'flex', alignItems: 'center', justifyContent: 'center' },
  codeBox: { border: `1px solid ${colors.border}`, borderRadius: 10, backgroundColor: colors.bg, margin: '4px 0 16px', overflow: 'hidden' },
  codeHeader: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '5px 8px 5px 14px', borderBottom: `1px solid ${colors.border}`, backgroundColor: colors.surface },
  copyButton: { fontSize: 11.5, padding: '3px 10px', borderRadius: 6, border: `1px solid ${colors.border}`, backgroundColor: colors.surfaceRaised, color: colors.muted, cursor: 'pointer', fontFamily: 'inherit' },
  zoom: { position: 'fixed', inset: 0, zIndex: 1000, backgroundColor: 'rgba(0, 0, 0, 0.78)', display: 'flex', alignItems: 'center',
    justifyContent: 'center', padding: 24, cursor: 'zoom-out' },
  zoomed: { maxWidth: '96vw', maxHeight: '92vh', objectFit: 'contain', borderRadius: 10, backgroundColor: '#ffffff', cursor: 'default',
    boxShadow: '0 12px 48px rgba(0, 0, 0, 0.5)' },
  figureFrame: { padding: 14, borderRadius: 14, backgroundColor: '#ffffff', border: `1px solid ${colors.border}` },
  stepBadge: { width: 30, height: 30, borderRadius: 15, flexShrink: 0, backgroundColor: colors.primary, color: colors.onPrimary, fontSize: 14, fontWeight: 750, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' },
};
