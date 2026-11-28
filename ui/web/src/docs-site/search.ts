/**
 * The documentation search of api/routes/docs.py (`search`), in the browser:
 * the static site has no server to ask. Same rules, same order: the sections
 * that hold every word of the query, each as the start of a word, a word in
 * the heading counting most and a rare word more than a common one. The
 * sections and the stop words come from the site's data (api/docs_site.py),
 * cut by the same code as the API's. One difference: `\w` and `\b` are
 * ASCII-only here, which the English pages do not notice.
 */

import type { DocHit } from '../types';

export type SearchSection = { page: string; title: string; heading: string; anchor: string; text: string };
export type SearchIndex = { stopwords: string[]; sections: SearchSection[] };

const MAX_HITS = 8;
const SNIPPET_CHARS = 140;
const MARKUP = /!?\[([^\]]*)\]\([^)]*\)|[`*_>|#]/g;

/** A line that is an HTML comment and nothing else (`<!-- cards -->`): left out, as the page leaves it out. */
function isComment(line: string): boolean {
  const t = line.trim();
  return t.startsWith('<!--') && t.endsWith('-->');
}

function words(query: string, stopwords: Set<string>): string[] {
  return (query.toLowerCase().match(/\w+/g) || []).filter((w) => w.length > 1 && !stopwords.has(w));
}

/** `word` at the start of a word, in any case. */
function wordStart(word: string, flags = 'i'): RegExp {
  // Every special character escaped: the word matches as plain text.
  // nosemgrep: detect-non-literal-regexp
  return new RegExp('\\b' + word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), flags);
}

function count(word: string, text: string): number {
  return (text.match(wordStart(word, 'gi')) || []).length;
}

/** The section's lines without their Markdown, code blocks last. */
function prose(text: string): string[] {
  const plain: string[] = [];
  const code: string[] = [];
  let fenced = false;
  for (const line of text.split(/\r?\n/)) {
    if (line.trimStart().startsWith('```')) {
      fenced = !fenced;
      continue;
    }
    if (isComment(line)) continue;
    const stripped = line.replace(MARKUP, (_m, label?: string) => label || '').split(/\s+/).filter(Boolean).join(' ');
    if (stripped) (fenced ? code : plain).push(stripped);
  }
  return [...plain, ...code];
}

/** The first line that holds a word of the query, cut around it. */
function snippet(text: string, query: string[]): string {
  const lines = prose(text);
  const line = lines.find((x) => query.some((w) => wordStart(w).test(x.toLowerCase()))) ?? lines[0] ?? '';
  const found = query.map((w) => line.toLowerCase().search(wordStart(w))).filter((i) => i >= 0);
  const start = Math.max(0, Math.min(...(found.length ? found : [0])) - Math.floor(SNIPPET_CHARS / 3));
  return (start ? '…' : '') + line.slice(start, start + SNIPPET_CHARS) + (start + SNIPPET_CHARS < line.length ? '…' : '');
}

export function search(index: SearchIndex, query: string, limit = MAX_HITS): DocHit[] {
  const ws = words(query, new Set(index.stopwords));
  if (ws.length === 0) return [];
  const { sections } = index;
  const counts = sections.map((s) => Object.fromEntries(ws.map((w) => [w, [count(w, s.heading), count(w, s.text)]])));
  const df = Object.fromEntries(ws.map((w) => [w, counts.filter((c) => c[w][0] + c[w][1] > 0).length]));
  const scored: [number, SearchSection][] = [];
  sections.forEach((s, i) => {
    const c = counts[i];
    if (!ws.every((w) => c[w][0] + c[w][1] > 0)) return;
    const score = ws.reduce((sum, w) => sum + Math.log(1 + sections.length / df[w]) * (4 * c[w][0] + Math.log(1 + c[w][1])), 0);
    scored.push([score, s]);
  });
  scored.sort((a, b) => b[0] - a[0]);
  return scored.slice(0, limit).map(([, s]) => ({
    page: s.page,
    title: s.title,
    heading: s.anchor ? s.heading : s.title,
    anchor: s.anchor,
    snippet: snippet(s.text, ws),
  }));
}
