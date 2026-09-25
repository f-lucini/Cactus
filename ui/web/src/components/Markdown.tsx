/**
 * A small Markdown renderer for the tool's own text: the activity reports and
 * the documentation pages. Headings (with GitHub-style ids, so `#anchor`
 * links work), paragraphs, fenced code, tables, nested bullet and numbered
 * lists, block quotes, rules; bold, italic, code spans and links inline.
 */

import { Fragment, type CSSProperties, type ReactNode } from 'react';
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

type ListItem = { text: string; indent: number; ordered: boolean; number: number };

function renderList(items: ListItem[], key: number): ReactNode {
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
      <li key={i} style={{ marginBottom: 3 }}>
        {inline(item.text)}
        {children.length > 0 && renderList(children, i)}
      </li>
    );
    i = j;
  }
  const style = { marginLeft: 22, marginBottom: base === 0 ? 10 : 2, fontSize: 14, lineHeight: 1.55 };
  // A code block between two items splits the list in two; `start` keeps the
  // second half numbered from where the first left off.
  return items[0].ordered
    ? <ol key={key} start={items[0].number} style={style}>{nodes}</ol>
    : <ul key={key} style={style}>{nodes}</ul>;
}

const LIST_LINE = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const FENCE = /^\s*```/;

/** Where an image is served from; null leaves only its alt text. */
export type ImageResolver = (src: string) => string | null;

const IMAGE_LINE = /^!\[([^\]]*)\]\(([^)\s]+)\)\s*$/;

export function Markdown({ text, resolver, imageResolver }: { text: string; resolver?: LinkResolver; imageResolver?: ImageResolver }) {
  resolveLink = resolver || defaultResolver;
  const lines = text.replace(/\r\n/g, '\n').split('\n');
  const blocks: ReactNode[] = [];
  let i = 0;
  let key = 0;
  while (i < lines.length) {
    const line = lines[i];
    // A fence may be indented, inside a list item; the block is then rendered
    // on its own, with that indentation removed.
    if (FENCE.test(line)) {
      const pad = line.length - line.trimStart().length;
      const code: string[] = [];
      i++;
      while (i < lines.length && !FENCE.test(lines[i])) code.push(lines[i++].slice(pad));
      i++;
      blocks.push(<pre key={key++} style={{ ...s.pre, whiteSpace: 'pre', marginBottom: 12 }}>{code.join('\n')}</pre>);
      continue;
    }
    if (line.startsWith('|')) {
      const rows: string[][] = [];
      while (i < lines.length && lines[i].startsWith('|')) {
        const cells = lines[i].split(/(?<!\\)\|/).slice(1, -1).map((c) => c.trim().replace(/\\\|/g, '|'));
        if (!cells.every((c) => /^:?-+:?$/.test(c))) rows.push(cells);
        i++;
      }
      blocks.push(
        <div key={key++} style={{ overflowX: 'auto', marginBottom: 12 }}>
          {/* Words whole (no break-word from the page): a table too wide scrolls in its box instead. */}
          <table style={{ borderCollapse: 'collapse', fontSize: 13, width: '100%', wordBreak: 'normal' }}>
            <thead>
              <tr>{rows[0]?.map((c, j) => <th key={j} style={styles.th}>{inline(c)}</th>)}</tr>
            </thead>
            <tbody>
              {rows.slice(1).map((r, ri) => (
                <tr key={ri}>{r.map((c, j) => <td key={j} style={styles.td}>{inline(c)}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      );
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
      blocks.push(renderList(items, key++));
      continue;
    }
    if (line.startsWith('>')) {
      const quote: string[] = [];
      while (i < lines.length && lines[i].startsWith('>')) quote.push(lines[i++].replace(/^>\s?/, ''));
      blocks.push(
        <blockquote key={key++} style={styles.quote}>
          <Markdown text={quote.join('\n')} resolver={resolver} />
        </blockquote>
      );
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
      const size = [26, 21, 17, 15, 14, 13][level - 1];
      const title = heading[2].replace(/\s#+$/, '');
      blocks.push(
        <div key={key++} id={slugify(title)} style={{ fontSize: size, fontWeight: 600, marginTop: level === 1 ? 0 : level === 2 ? 26 : 18, marginBottom: 8, scrollMarginTop: 16, lineHeight: 1.3 }}>
          {inline(title)}
        </div>
      );
      i++;
      continue;
    }
    const image = IMAGE_LINE.exec(line);
    if (image) {
      const src = imageResolver ? imageResolver(image[2]) : null;
      blocks.push(src
        ? <img key={key++} src={src} alt={image[1]} style={{ display: 'block', maxWidth: '100%', margin: '8px 0 14px', borderRadius: 8, background: '#fff' }} />
        : <p key={key++} style={{ ...s.muted, marginBottom: 10 }}>[{image[1]}]</p>);
      i++;
      continue;
    }
    if (line.trim()) {
      // A paragraph runs until a blank line or the start of another block.
      const para: string[] = [];
      while (i < lines.length && lines[i].trim() && !/^(\||>|#{1,6} )/.test(lines[i]) && !FENCE.test(lines[i]) && !LIST_LINE.test(lines[i]) && !/^(-{3,}|\*{3,})\s*$/.test(lines[i])) {
        para.push(lines[i++]);
      }
      blocks.push(<p key={key++} style={{ marginBottom: 10, fontSize: 14, lineHeight: 1.6 }}>{para.map((p, j) => <Fragment key={j}>{j > 0 && ' '}{inline(p)}</Fragment>)}</p>);
      continue;
    }
    i++;
  }
  return <div style={{ wordBreak: 'break-word' }}>{blocks}</div>;
}

const styles: Record<string, CSSProperties> = {
  code: { ...s.mono, backgroundColor: colors.bg, padding: '1px 5px', borderRadius: 4, fontSize: '0.9em' },
  link: { color: colors.primary, textDecoration: 'none', borderBottom: `1px solid ${colors.primaryBg}` },
  th: { textAlign: 'left', borderBottom: `2px solid ${colors.border}`, padding: '5px 8px', whiteSpace: 'nowrap' },
  td: { borderBottom: `1px solid ${colors.border}`, padding: '5px 8px', verticalAlign: 'top' },
  quote: { borderLeft: `3px solid ${colors.primary}`, backgroundColor: colors.primaryBg, padding: '8px 12px', borderRadius: 6, margin: '0 0 12px' },
};
