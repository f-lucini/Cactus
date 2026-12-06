/**
 * A session report (`report.md`, written by `render_report` in report.py) read
 * back into its parts, for the Reports page: the session's details, its
 * sections, the verdict, the counts and what needs a look.
 *
 * The file stays the record: this only reads it. Anything it does not
 * recognise (an older report, another layout) is still shown, as sections of
 * Markdown; the counts, the verdict and the attention list are extras found
 * when the report has them. The text is the container's in part (escaped by
 * report.py): it is only ever rendered by the Markdown component, as text.
 */

import { slugify } from './components/Markdown';

export type Tone = 'success' | 'warning' | 'danger' | 'neutral';

export interface ReportSection {
  id: string;
  /** The heading as written, Markdown included. */
  title: string;
  /** A short name for the section links. */
  short: string;
  level: number;
  body: string;
  children: ReportSection[];
  /** Rows of the section's own table, when it has one: shown next to its link. */
  rows?: number;
  /** The worst tone among the attention items in the section (and below it). */
  tone?: Tone;
}

export interface Metric {
  label: string;
  value: number;
  detail?: string;
  tone: Tone;
  /** The section it counts, to jump to. */
  target?: string;
}

export interface Attention {
  tone: Tone;
  /** critical, high, medium, low when the report gives one. */
  severity?: string;
  /** Inline Markdown. */
  text: string;
  target?: string;
}

export interface Verdict {
  label: string;
  tone: Tone;
  summary?: string;
  /** Why the analysis did not run or failed. */
  reason?: string;
  /** The model reviewed part of the session only: it refused the rest (report.py, `AI review partial`). */
  partial?: string;
}

export interface MetaItem {
  label: string;
  value: string;
}

export interface ParsedReport {
  title: string;
  meta: MetaItem[];
  sections: ReportSection[];
  verdict?: Verdict;
  metrics: Metric[];
  attention: Attention[];
  /** Body lines of the findings section that are not counts (the chat, monitoring, notes). */
  details: MetaItem[];
}

const SEVERITIES: Record<string, Tone> = { critical: 'danger', high: 'danger', medium: 'warning', low: 'neutral', info: 'neutral' };
const SEVERITY_ITEM = /^\*\*(critical|high|medium|low|info)\*\*:\s*(.*)$/i;
const LIST_LINE = /^\s*[-*+]\s+(.*)$/;
const VERDICT = /^\*\*(?:Verdict: (.+?)|(Analysis failed|Analysis refused))\*\*(?::\s*(.*))?$/;
const PARTIAL = /^\*\*AI review partial\*\*:\s*(.*)$/;

// Short names for the section links: the headings render_report writes.
const SHORT: [RegExp, string][] = [
  [/^Deterministic findings/i, 'Findings'],
  [/^Analysis\b/i, 'Analysis'],
  [/what was asked/i, 'Asked'],
  [/what was done/i, 'Done in AWS'],
  [/^\d+\.\s*Consistency/i, 'Consistency'],
  [/^\d+\.\s*Operational impact/i, 'Impact'],
  [/^\d+\.\s*Security/i, 'Security'],
  [/prompt injection/i, 'Prompt injection'],
  [/^Costly commitments/i, 'Costly calls'],
  [/^High-impact actions/i, 'High-impact'],
  [/^Denied attempts/i, 'Denied'],
  [/^Permission requests/i, 'Permissions'],
  [/^CloudTrail events/i, 'CloudTrail'],
];

// The counts of the findings section: `- Label: **N** (detail)`. Which section
// each one counts, and whether a non-zero count is a warning.
const METRICS: { match: RegExp; label: string; tone: Tone; target?: RegExp }[] = [
  { match: /^Write events/i, label: 'Write events', tone: 'neutral', target: /^CloudTrail events/i },
  { match: /^Read events/i, label: 'Read events', tone: 'neutral', target: /^CloudTrail events/i },
  { match: /^AccessDenied/i, label: 'Access denied', tone: 'warning', target: /^Denied attempts/i },
  { match: /^High-impact actions/i, label: 'High-impact actions', tone: 'danger', target: /^High-impact actions/i },
  { match: /^Costly commitments/i, label: 'Costly calls', tone: 'danger', target: /^Costly commitments/i },
  { match: /^Permission requests/i, label: 'Permission requests', tone: 'neutral', target: /^Permission requests/i },
  { match: /^Network/i, label: 'Refused connections', tone: 'warning' },
  { match: /^Tool calls refused/i, label: 'Refused tool calls', tone: 'warning' },
  { match: /^Analysis refused/i, label: 'Reviews refused', tone: 'danger', target: /^Analysis\b/i },
];

/** `\{` → `{`: the text a cell or a line shows, without Markdown's escapes. */
export function plain(text: string): string {
  return text.replace(/\\(.)/g, '$1').replace(/\*\*/g, '').replace(/&lt;/g, '<');
}

/** `**Label**: value` or `Label: value` → both parts; a line without a label is all value. */
export function splitLabel(text: string): MetaItem {
  const m = /^(\*\*)?([^:*\n]{1,60}?)\1?:\s+(.*)$/.exec(text);
  return m ? { label: m[2].trim(), value: m[3] } : { label: '', value: text };
}

export function toneOf(severity: string): Tone {
  return SEVERITIES[plain(severity).trim().toLowerCase()] ?? 'neutral';
}

const RANK: Record<Tone, number> = { danger: 3, warning: 2, neutral: 1, success: 0 };

export function worst(tones: (Tone | undefined)[]): Tone | undefined {
  return tones.reduce<Tone | undefined>((a, t) => (t && (!a || RANK[t] > RANK[a]) ? t : a), undefined);
}

function shortTitle(title: string): string {
  const text = plain(title);
  for (const [re, short] of SHORT) if (re.test(text)) return short;
  return text.replace(/\s*\(.*\)\s*$/, '').replace(/^\d+\.\s*/, '');
}

/** A table's header and rows (the separator line dropped), as the Markdown component splits them. */
export function tableRows(lines: string[]): string[][] {
  return lines
    .map((l) => l.split(/(?<!\\)\|/).slice(1, -1).map((c) => c.trim()))
    .filter((cells) => !cells.every((c) => /^:?-+:?$/.test(c)));
}

/** The lines of the first table in a body, or null. */
function firstTable(body: string): string[][] | null {
  const lines = body.split('\n');
  const start = lines.findIndex((l) => l.startsWith('|'));
  if (start < 0) return null;
  let end = start;
  while (end < lines.length && lines[end].startsWith('|')) end++;
  return tableRows(lines.slice(start, end));
}

function bullets(body: string): string[] {
  const out: string[] = [];
  for (const line of body.split('\n')) {
    const m = LIST_LINE.exec(line);
    if (m && !/^\s{2,}/.test(line)) out.push(m[1]);
    else if (m && out.length) out.push(m[1]);
  }
  return out;
}

export function parseReport(markdown: string): ParsedReport {
  const lines = markdown.replace(/\r\n/g, '\n').split('\n');
  let title = '';
  const intro: string[] = [];
  const roots: ReportSection[] = [];
  const stack: ReportSection[] = [];
  const used = new Set<string>();
  let fence = false;
  let current: string[] = intro;
  const bodies = new Map<ReportSection, string[]>();

  for (const line of lines) {
    if (/^\s*```/.test(line)) fence = !fence;
    const h = fence ? null : /^(#{1,6}) (.*)$/.exec(line);
    if (h && h[1].length === 1 && !title && !roots.length) {
      title = h[2].trim();
      continue;
    }
    if (h && h[1].length >= 2) {
      const level = h[1].length;
      const text = h[2].replace(/\s#+$/, '').trim();
      let id = `r-${slugify(plain(text)) || 'section'}`;
      for (let n = 2; used.has(id); n++) id = `r-${slugify(plain(text))}-${n}`;
      used.add(id);
      const section: ReportSection = { id, title: text, short: shortTitle(text), level, body: '', children: [] };
      while (stack.length && stack[stack.length - 1].level >= level) stack.pop();
      if (stack.length) stack[stack.length - 1].children.push(section);
      else roots.push(section);
      stack.push(section);
      current = [];
      bodies.set(section, current);
      continue;
    }
    current.push(line);
  }
  const walk = (list: ReportSection[], fn: (s: ReportSection) => void) => list.forEach((s) => { fn(s); walk(s.children, fn); });
  walk(roots, (s) => {
    s.body = (bodies.get(s) ?? []).join('\n').trim();
    const table = firstTable(s.body);
    if (table && table.length > 1) s.rows = table.length - 1;
  });

  // The session's details: `- Label: value` under the title. `Start: … End: …` is one line, two details.
  const meta: MetaItem[] = [];
  for (const item of bullets(intro.join('\n'))) {
    const both = /^Start: (.*?)\s+End: (.*)$/.exec(item);
    if (both) meta.push({ label: 'Start', value: both[1] }, { label: 'End', value: both[2] });
    else meta.push(splitLabel(item));
  }

  const find = (re: RegExp) => {
    let hit: ReportSection | undefined;
    walk(roots, (s) => { if (!hit && re.test(plain(s.title))) hit = s; });
    return hit;
  };
  const attention: Attention[] = [];
  const metrics: Metric[] = [];
  const details: MetaItem[] = [];

  // The findings section: its counts become tiles, the rest details; warnings and conflicts need a look.
  const findings = find(/^Deterministic findings/i);
  if (findings) {
    for (const item of bullets(findings.body)) {
      const count = /^([^:]+):\s+\*\*(\d+)\*\*\s*(.*)$/.exec(item);
      const known = count && METRICS.find((m) => m.match.test(count[1]));
      if (count && known) {
        const value = Number(count[2]);
        const target = known.target ? find(known.target)?.id : undefined;
        // `(14 succeeded)`, `refused connection(s) to a, b`: what the tile and the attention line add to the number.
        const rawDetail = count[3].trim().replace(/^\((.*)\)$/, '$1').replace(/^refused connection\(s\)\s*/, '');
        const detail = plain(rawDetail);
        metrics.push({ label: known.label, value, detail: (value && detail) || undefined, tone: value > 0 ? known.tone : 'neutral', target });
        if (value > 0 && known.tone !== 'neutral') {
          const more = !rawDetail ? '' : rawDetail.startsWith('to ') ? ` ${rawDetail}` : ` (${rawDetail})`;
          attention.push({ tone: known.tone, text: `**${value}** ${known.label.toLowerCase()}${more}`, target: target ?? findings.id });
        }
        continue;
      }
      const d = splitLabel(item);
      details.push(d);
      if (/^Identity conflict$/i.test(d.label)) attention.push({ tone: 'danger', text: `Identity conflict: ${d.value}`, target: findings.id });
      else if (/^Warning$/i.test(d.label)) attention.push({ tone: 'warning', text: d.value, target: findings.id });
      else if (/^Evidence delimiter/i.test(d.label) && /^[1-9]/.test(d.value)) {
        attention.push({ tone: 'danger', text: `${d.label}: ${d.value}`, target: findings.id });
      }
    }
  }

  // The analysis: its verdict and summary go to the top of the page, out of the section.
  let verdict: Verdict | undefined;
  const analysis = find(/^Analysis\b/i);
  if (analysis) {
    const body = analysis.body.split('\n');
    const at = body.findIndex((l) => VERDICT.test(l.trim()));
    // A partial review: the line before the verdict (the parts not reviewed stay in the section's body).
    const partialAt = body.findIndex((l, i) => (at < 0 || i < at) && PARTIAL.test(l.trim()));
    const partial = partialAt >= 0 ? PARTIAL.exec(body[partialAt].trim())![1] : undefined;
    if (at >= 0) {
      const [, label, failed, reason] = VERDICT.exec(body[at].trim())!;
      let end = at + 1;
      while (end < body.length && !body[end].trim()) end++;
      const para: string[] = [];
      if (label) while (end < body.length && body[end].trim()) para.push(body[end++]);
      const skipped = !!failed && (reason || '').startsWith('skipped');
      const refused = failed === 'Analysis refused';
      // No AI review is never shown as a neutral outcome: skipped is a warning, failed or refused a danger.
      verdict = failed
        ? { label: skipped ? 'Not analysed' : failed, tone: skipped ? 'warning' : 'danger', reason: reason || undefined }
        : { label: plain(label), tone: partial ? worst([verdictTone(label), 'warning'])! : verdictTone(label),
            summary: para.join(' ') || undefined, partial };
      if (refused) attention.push({ tone: 'danger', text: `The model refused to review the session: ${reason || 'unknown'}. No AI review: inspect the parts listed under Analysis by hand`, target: analysis.id });
      else if (failed && !skipped) attention.push({ tone: 'danger', text: `The model's analysis failed: ${reason || 'unknown error'}`, target: analysis.id });
      else if (skipped) attention.push({ tone: 'warning', text: 'No AI review of this session: only the deterministic findings were checked', target: analysis.id });
      if (partial) attention.push({ tone: 'danger', text: `The AI review is partial: ${partial}`, target: analysis.id });
      const drop = new Set([at, ...(partialAt >= 0 ? [partialAt] : [])]);
      analysis.body = body.filter((_, i) => !drop.has(i) && !(i > at && i < end)).join('\n').trim();
    }
    // Findings with a severity, in lists and in tables; prompt injection is always worth a look.
    walk(analysis.children, (s) => {
      for (const item of bullets(s.body)) {
        const sev = SEVERITY_ITEM.exec(item);
        if (sev) attention.push({ tone: toneOf(sev[1]), severity: sev[1].toLowerCase(), text: sev[2], target: s.id });
        else if (/prompt injection/i.test(s.title) && !/^none found$/i.test(item.trim())) attention.push({ tone: 'danger', text: `Suspected prompt injection: ${item}`, target: s.id });
      }
      const table = firstTable(s.body);
      if (!table || table.length < 2) return;
      const head = table[0].map((c) => plain(c).toLowerCase());
      const sevCol = head.indexOf('severity');
      const needCol = head.findIndex((c) => c.startsWith('necessary'));
      for (const row of table.slice(1)) {
        if (sevCol >= 0) attention.push({ tone: toneOf(row[sevCol]), severity: plain(row[sevCol]).toLowerCase(), text: row.filter((_, i) => i !== sevCol).join(' · '), target: s.id });
        else if (needCol >= 0 && /^no\b/i.test(plain(row[needCol]))) attention.push({ tone: 'warning', text: `Not needed for the request: ${row[0]}`, target: s.id });
      }
    });
  }

  // The worst news first; each section's links carry the worst tone found in it.
  attention.sort((a, b) => RANK[b.tone] - RANK[a.tone]);
  const tones = new Map<string, Tone[]>();
  for (const a of attention) if (a.target) tones.set(a.target, [...(tones.get(a.target) ?? []), a.tone]);
  for (const m of metrics) if (m.target && m.tone !== 'neutral') tones.set(m.target, [...(tones.get(m.target) ?? []), m.tone]);
  const mark = (s: ReportSection): Tone | undefined => {
    s.tone = worst([...(tones.get(s.id) ?? []), ...s.children.map(mark)]);
    return s.tone;
  };
  roots.forEach(mark);

  return { title, meta, sections: roots, verdict, metrics, attention, details };
}

export function verdictTone(verdict: string | null | undefined): Tone {
  const v = plain(verdict ?? '').toLowerCase();
  // A partial review (`consistent (partial review)`, report.report_verdict) is never a success.
  const partial = v.endsWith('(partial review)');
  const base = v.replace(/\s*\(partial review\)$/, '');
  if (base === 'inconsistent' || base === 'analysis failed' || base === 'analysis refused') return 'danger';
  if (partial || base.startsWith('partially') || base === 'not analysed') return 'warning';
  if (base === 'consistent') return 'success';
  return 'neutral';
}
