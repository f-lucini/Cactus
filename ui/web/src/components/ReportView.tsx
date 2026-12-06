/**
 * A session report, laid out to be scanned: the verdict and the counts first,
 * then what needs a look, then the sections behind links that stay at the
 * top. The tables (CloudTrail events, permission requests, the analysis's
 * findings) can be filtered, and their times, results and severities read at
 * a glance. The Markdown file is one click away, as written.
 *
 * Everything comes from `report.md` (parsed in ../report.ts), never from the
 * evidence: what the page shows is what the file says.
 */

import { useEffect, useId, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import type { ReportContent } from '../types';
import {
  parseReport, plain, tableRows, toneOf,
  type Attention, type MetaItem, type Metric, type ParsedReport, type ReportSection, type Tone, type Verdict,
} from '../report';
import { Button, colors, formatDate, s } from '../ui';
import { InlineMarkdown, Markdown, columnWidth } from './Markdown';

const TONES: Record<Tone, { fg: string; bg: string }> = {
  success: { fg: colors.success, bg: colors.primaryBg },
  warning: { fg: colors.warning, bg: colors.warningBg },
  danger: { fg: colors.danger, bg: colors.dangerBg },
  neutral: { fg: colors.muted, bg: colors.surfaceRaised },
};

// The section links stay at the top: the section in view is the first below them.
const NAV_OFFSET = 64;
const ROWS_SHOWN = 15;
const ATTENTION_SHOWN = 5;
const ATTENTION_CHARS = 240;

export function ReportView({ content, title }: { content: ReportContent; title?: string }) {
  const report = useMemo(() => parseReport(content.markdown), [content.markdown]);
  const [raw, setRaw] = useState(false);
  const sections = report.sections.filter((x) => !/^Summary$/i.test(plain(x.title)));

  return (
    <article aria-label={`Report of session ${content.session_id}`}>
      <ReportHeader content={content} report={report} title={title} raw={raw} onRaw={setRaw} />
      {raw ? (
        <div style={{ paddingTop: 4 }}><Markdown text={content.markdown} /></div>
      ) : (
        <>
          <Overview report={report} />
          <SectionNav sections={sections} />
          {sections.map((x) => <Section key={x.id} section={x} report={report} />)}
        </>
      )}
    </article>
  );
}

function ReportHeader({ content, report, title, raw, onRaw }: {
  content: ReportContent; report: ParsedReport; title?: string; raw: boolean; onRaw: (raw: boolean) => void;
}) {
  const [copied, setCopied] = useState(false);
  const agent = report.meta.find((m) => m.label === 'Agent')?.value;
  const copy = () => {
    navigator.clipboard?.writeText(content.markdown).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }).catch(() => undefined);
  };
  const download = () => {
    const url = URL.createObjectURL(new Blob([content.markdown], { type: 'text/markdown' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = `${content.session_id}-report.md`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  };
  return (
    <header style={{ display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'flex-start', justifyContent: 'space-between', paddingBottom: 14, borderBottom: `1px solid ${colors.border}`, marginBottom: 16 }}>
      <div style={{ minWidth: 0 }}>
        <div style={styles.eyebrow}>Session report</div>
        <h3 style={{ ...s.h3, fontSize: 20, margin: '2px 0 4px' }}>{title || <InlineMarkdown text={report.title || content.session_id} />}</h3>
        <div style={{ ...s.muted, fontSize: 12.5, display: 'flex', flexWrap: 'wrap', gap: '2px 10px' }}>
          <span style={s.mono}>Session {content.session_id}</span>
          {agent && <span><InlineMarkdown text={agent} /></span>}
          {content.generated_at && <span>Generated {formatDate(content.generated_at)}</span>}
        </div>
      </div>
      <div style={{ ...s.row, flexWrap: 'wrap' }}>
        <div role="group" aria-label="View" style={styles.segmented}>
          {([[false, 'Report'], [true, 'Markdown']] as const).map(([value, label]) => (
            <button key={label} type="button" aria-pressed={raw === value} onClick={() => onRaw(value)}
              style={{ ...styles.segment, ...(raw === value ? styles.segmentOn : {}) }}>{label}</button>
          ))}
        </div>
        <Button small onClick={copy} title="Copy the report's Markdown">{copied ? 'Copied' : 'Copy'}</Button>
        <Button small onClick={download} title="Save report.md">Download .md</Button>
      </div>
    </header>
  );
}

/** The verdict, the counts and what needs a look: the report in one screen. */
function Overview({ report }: { report: ParsedReport }) {
  return (
    <div style={{ display: 'grid', gap: 14, marginBottom: 18 }}>
      {report.verdict && <VerdictCard verdict={report.verdict} />}
      {report.metrics.length > 0 && <MetricTiles metrics={report.metrics} />}
      {(report.verdict || report.metrics.length > 0) && <AttentionList items={report.attention} />}
      {report.meta.length > 0 && <SessionDetails meta={report.meta} />}
    </div>
  );
}

function VerdictCard({ verdict }: { verdict: Verdict }) {
  const tone = TONES[verdict.tone];
  return (
    <section aria-label="Verdict" style={{ ...styles.panel, borderColor: verdict.tone === 'neutral' ? colors.border : tone.fg, backgroundColor: tone.bg }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 10 }}>
        <span style={styles.eyebrow}>Verdict</span>
        <span style={{ ...styles.verdict, color: tone.fg, borderColor: tone.fg }}>
          <ToneIcon tone={verdict.tone} />{verdict.label.replace(/^./, (c) => c.toUpperCase())}
        </span>
        {verdict.partial && (
          <span style={{ ...styles.verdict, fontSize: 12.5, color: TONES.danger.fg, borderColor: TONES.danger.fg }}>
            <ToneIcon tone="danger" />Partial review
          </span>
        )}
      </div>
      {verdict.partial && (
        <p style={{ margin: '10px 0 0', fontSize: 13.5, lineHeight: 1.55, color: TONES.danger.fg }}>
          <InlineMarkdown text={verdict.partial} />
        </p>
      )}
      {verdict.summary && <p style={{ margin: '10px 0 0', fontSize: 14.5, lineHeight: 1.6, maxWidth: '80ch' }}><InlineMarkdown text={verdict.summary} /></p>}
      {verdict.reason && <p style={{ margin: '10px 0 0', fontSize: 13.5, lineHeight: 1.55, color: colors.muted }}><InlineMarkdown text={verdict.reason} /></p>}
      <p style={{ margin: '10px 0 0', fontSize: 12, color: colors.faint }}>The verdict is the model's advice; the counts come from CloudTrail and the tool's own records.</p>
    </section>
  );
}

function MetricTiles({ metrics }: { metrics: Metric[] }) {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10 }}>
      {metrics.map((m) => {
        const tone = TONES[m.tone];
        const body = (
          <>
            <span style={{ fontSize: 12, fontWeight: 600, color: colors.muted }}>{m.label}</span>
            <span style={{ fontSize: 26, fontWeight: 700, lineHeight: 1.1, color: m.tone === 'neutral' ? colors.text : tone.fg, fontVariantNumeric: 'tabular-nums' }}>{m.value}</span>
            {m.detail && <span style={{ fontSize: 12, color: colors.faint, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={m.detail}>{m.detail}</span>}
          </>
        );
        const style: CSSProperties = { ...styles.tile, ...(m.tone !== 'neutral' ? { borderColor: tone.fg, backgroundColor: tone.bg } : {}) };
        return m.target ? (
          <button key={m.label} type="button" className="report-tile" style={{ ...style, cursor: 'pointer' }} onClick={() => goTo(m.target!)}
            aria-label={`${m.label}: ${m.value}${m.detail ? `, ${m.detail}` : ''}. Go to the section`}>
            {body}
          </button>
        ) : <div key={m.label} style={style}>{body}</div>;
      })}
    </div>
  );
}

function AttentionList({ items }: { items: Attention[] }) {
  const [all, setAll] = useState(false);
  const serious = items.filter((a) => a.tone === 'danger' || a.tone === 'warning').length;
  if (!items.length) {
    return (
      <div style={{ ...styles.panel, display: 'flex', alignItems: 'center', gap: 10, padding: '12px 16px' }}>
        <ToneIcon tone="success" />
        <span style={{ fontSize: 14 }}>Nothing in this report needs a closer look.</span>
      </div>
    );
  }
  const shown = all ? items : items.slice(0, ATTENTION_SHOWN);
  return (
    <section aria-labelledby="report-attention" style={{ ...styles.panel, padding: '12px 16px' }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginBottom: 8 }}>
        <h4 id="report-attention" style={{ margin: 0, fontSize: 14, fontWeight: 650 }}>To review</h4>
        <span style={{ fontSize: 12.5, color: colors.faint }}>
          {serious ? `${serious} warning${serious === 1 ? '' : 's'}` : 'no warnings'}{items.length > serious ? `, ${items.length - serious} other finding${items.length - serious === 1 ? '' : 's'}` : ''}
        </span>
      </div>
      <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'grid', gap: 2 }}>
        {shown.map((a, i) => (
          <li key={i}>
            <button type="button" className="report-row" onClick={() => a.target && goTo(a.target)} disabled={!a.target} style={styles.attentionRow}>
              <Chip tone={a.tone}>{a.severity ?? (a.tone === 'danger' ? 'alert' : a.tone === 'warning' ? 'warning' : 'note')}</Chip>{' '}
              <span style={{ flex: 1, minWidth: 0, fontSize: 13.5, lineHeight: 1.5, textAlign: 'left', overflowWrap: 'anywhere' }}>
                {/* A long one (an identity conflict lists every caller) is cut here, and whole in its section. */}
                {a.text.length > ATTENTION_CHARS ? `${plain(a.text).slice(0, ATTENTION_CHARS - 20)}…` : <InlineMarkdown text={a.text} />}
              </span>
              {a.target && <span aria-hidden="true" style={{ color: colors.faint }}>→</span>}
            </button>
          </li>
        ))}
      </ul>
      {items.length > ATTENTION_SHOWN && (
        <Button kind="link" small onClick={() => setAll(!all)} aria-expanded={all}>{all ? 'Show fewer' : `Show all ${items.length}`}</Button>
      )}
    </section>
  );
}

function SessionDetails({ meta }: { meta: MetaItem[] }) {
  return (
    <section aria-label="Session">
      <dl style={styles.details}>
        {meta.filter((m) => m.label !== 'Agent').map((m, i) => (
          <div key={i} style={{ minWidth: 0 }}>
            <dt style={styles.detailLabel}>{m.label || 'Note'}</dt>
            <dd style={{ margin: 0, fontSize: 13.5, lineHeight: 1.5, minWidth: 0, overflowWrap: 'anywhere' }}><MetaValue item={m} /></dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function MetaValue({ item }: { item: MetaItem }) {
  if (/^(Start|End)$/.test(item.label)) return <TimeText value={plain(item.value)} long />;
  if (item.label === 'Profiles' && !/^none/.test(item.value)) {
    // `name (account), …`: one chip per profile.
    return (
      <span style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
        {item.value.split(/,\s(?![^()]*\))/).map((p, i) => {
          const m = /^(.*?)\s*\(([^()]*)\)$/.exec(p);
          return (
            <span key={i} style={styles.profile}>
              <InlineMarkdown text={m ? m[1] : p} />{m && <span style={{ color: colors.faint, fontVariantNumeric: 'tabular-nums' }}>{m[2]}</span>}
            </span>
          );
        })}
      </span>
    );
  }
  return <InlineMarkdown text={item.value} />;
}

/**
 * The sections' links, at the top of the pane while it scrolls; the one in view
 * is marked. A count is the rows of the section's table, tinted by the worst
 * finding in it.
 */
function SectionNav({ sections }: { sections: ReportSection[] }) {
  const links = useMemo(() => {
    const out: { section: ReportSection; sub: boolean }[] = [];
    for (const x of sections) {
      out.push({ section: x, sub: false });
      for (const c of x.children) out.push({ section: c, sub: true });
    }
    return out;
  }, [sections]);
  const [current, setCurrent] = useState<string | null>(null);
  // A link clicked is marked at once; the sections the scroll passes on its way do not take the mark.
  const pinned = useRef(0);
  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver((seen) => {
      if (Date.now() < pinned.current) return;
      const top = seen.filter((e) => e.isIntersecting).sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top)[0];
      if (top) setCurrent(top.target.id);
    }, { rootMargin: `-${NAV_OFFSET}px 0px -70% 0px` });
    for (const { section } of links) {
      const el = document.getElementById(section.id);
      if (el) observer.observe(el);
    }
    return () => observer.disconnect();
  }, [links]);
  if (!links.length) return null;
  return (
    <nav aria-label="Report sections" data-report-nav style={styles.nav}>
      {links.map(({ section, sub }, i) => {
        const tone = section.tone === 'danger' || section.tone === 'warning' ? TONES[section.tone] : null;
        return (
          <span key={section.id} style={{ display: 'inline-flex', alignItems: 'center', flexShrink: 0 }}>
            {!sub && i > 0 && <span aria-hidden="true" style={{ width: 1, height: 18, backgroundColor: colors.border, margin: '0 6px' }} />}
            <a href={`#${section.id}`} className="section-link" aria-current={current === section.id ? 'location' : undefined}
              onClick={(e) => { e.preventDefault(); pinned.current = Date.now() + 1000; setCurrent(section.id); goTo(section.id); }}
              style={{ ...styles.navLink, ...(sub ? { fontWeight: 500 } : { fontWeight: 650, color: colors.text }), ...(current === section.id ? styles.navLinkOn : {}) }}>
              {section.short}{' '}
              {section.rows !== undefined && (
                <span style={{ ...styles.count, ...(tone ? { color: tone.fg, backgroundColor: tone.bg } : {}) }}>{section.rows}</span>
              )}
              {section.rows === undefined && tone && <span aria-label="has warnings" style={{ ...styles.dot, backgroundColor: tone.fg }} />}
            </a>
          </span>
        );
      })}
    </nav>
  );
}

function Section({ section, report }: { section: ReportSection; report: ParsedReport }) {
  const level = Math.min(section.level + 2, 6);
  const Heading = `h${level}` as 'h4' | 'h5' | 'h6';
  const findings = /^Deterministic findings/i.test(plain(section.title));
  const size = level === 4 ? 17 : level === 5 ? 15 : 14;
  return (
    <section aria-labelledby={section.id} style={{ marginTop: level === 4 ? 26 : 18 }}>
      <Heading id={section.id} tabIndex={-1} style={{ outline: 'none', margin: '0 0 10px', fontSize: size, fontWeight: 650, display: 'flex', alignItems: 'center', gap: 8, ...(level === 4 ? { paddingBottom: 8, borderBottom: `1px solid ${colors.border}` } : {}) }}>
        <span><InlineMarkdown text={section.title} /></span>{' '}
        {section.rows !== undefined && <span style={styles.count}>{section.rows}</span>}
      </Heading>
      {findings ? <FindingsDetails details={report.details} body={section.body} />
        : (section.body || !section.children.length) && <ReportBody text={section.body} label={plain(section.title)} />}
      {section.children.map((c) => <Section key={c.id} section={c} report={report} />)}
    </section>
  );
}

/** The findings section without its counts (they are the tiles above): the chat, monitoring, notes. */
function FindingsDetails({ details, body }: { details: MetaItem[]; body: string }) {
  const rest = body.split('\n').filter((l) => l.trim() && !/^\s*[-*+]\s/.test(l)).join('\n');
  return (
    <>
      {details.length > 0 && (
        <dl style={{ margin: '0 0 12px', display: 'grid', gap: 6 }}>
          {details.map((d, i) => {
            const tone = /^Identity conflict$/i.test(d.label) ? 'danger' : /^(Warning|Note)$/i.test(d.label) ? 'warning' : null;
            return (
              <div key={i} style={{ display: 'grid', gridTemplateColumns: 'minmax(120px, 210px) minmax(0, 1fr)', gap: 12, fontSize: 13.5, lineHeight: 1.5 }} className="report-detail">
                <dt style={{ color: tone ? TONES[tone].fg : colors.muted, fontWeight: 600 }}>{d.label || 'Note'}</dt>
                <dd style={{ margin: 0, minWidth: 0, overflowWrap: 'anywhere' }}><InlineMarkdown text={d.value} /></dd>
              </div>
            );
          })}
        </dl>
      )}
      {rest && <Markdown text={rest} />}
    </>
  );
}

/** A section's text: tables as filterable tables, lists of `**severity**: …` as findings, the rest as Markdown. */
function ReportBody({ text, label }: { text: string; label: string }) {
  const blocks = useMemo(() => {
    const out: { kind: 'table' | 'findings' | 'text'; lines: string[] }[] = [];
    const lines = text.split('\n');
    let i = 0;
    while (i < lines.length) {
      if (lines[i].startsWith('|')) {
        const start = i;
        while (i < lines.length && lines[i].startsWith('|')) i++;
        out.push({ kind: 'table', lines: lines.slice(start, i) });
        continue;
      }
      if (/^[-*+]\s+\*\*(critical|high|medium|low|info)\*\*:/i.test(lines[i])) {
        const start = i;
        while (i < lines.length && /^[-*+]\s/.test(lines[i])) i++;
        out.push({ kind: 'findings', lines: lines.slice(start, i) });
        continue;
      }
      const last = out[out.length - 1];
      if (last?.kind === 'text') last.lines.push(lines[i]);
      else out.push({ kind: 'text', lines: [lines[i]] });
      i++;
    }
    return out.filter((b) => b.lines.some((l) => l.trim()));
  }, [text]);
  if (!blocks.length) return <p style={{ ...s.muted, margin: '0 0 8px' }}>Nothing recorded.</p>;
  return (
    <>
      {blocks.map((b, i) => (b.kind === 'table'
        ? <DataTable key={i} rows={tableRows(b.lines)} label={label} />
        : b.kind === 'findings' ? <SeverityList key={i} lines={b.lines} />
          : <Markdown key={i} text={b.lines.join('\n')} />))}
    </>
  );
}

function SeverityList({ lines }: { lines: string[] }) {
  return (
    <ul style={{ listStyle: 'none', margin: '0 0 12px', padding: 0, display: 'grid', gap: 6 }}>
      {lines.map((l, i) => {
        const m = /^[-*+]\s+\*\*([^*]+)\*\*:\s*(.*)$/.exec(l);
        return (
          <li key={i} style={{ display: 'flex', gap: 10, alignItems: 'baseline', fontSize: 14, lineHeight: 1.55 }}>
            {m ? <><Chip tone={toneOf(m[1])}>{m[1]}</Chip><span style={{ minWidth: 0 }}><InlineMarkdown text={m[2]} /></span></> : <InlineMarkdown text={l.replace(/^[-*+]\s+/, '')} />}
          </li>
        );
      })}
    </ul>
  );
}

/**
 * A table from the report: a filter when it is long, the first rows and a
 * button for the rest, and cells read by their column (times, results,
 * severities, AWS calls, long parameters folded).
 */
function DataTable({ rows, label }: { rows: string[][]; label: string }) {
  const [filter, setFilter] = useState('');
  const [all, setAll] = useState(false);
  const inputId = useId();
  const head = rows[0] ?? [];
  const kinds = head.map((h) => columnKind(plain(h)));
  const body = rows.slice(1);
  const query = filter.trim().toLowerCase();
  const matching = query ? body.filter((r) => r.some((c) => plain(c).toLowerCase().includes(query))) : body;
  const shown = all || query ? matching : matching.slice(0, ROWS_SHOWN);
  // A column of long text (a reason, a resource list) reads in a few wide lines: the table scrolls sideways.
  const widths = head.map((_, j) => columnWidth(body.map((r) => r[j] || '')));
  return (
    <div style={{ marginBottom: 14 }}>
      {body.length > 8 && (
        <div style={{ ...s.row, marginBottom: 8, flexWrap: 'wrap' }}>
          <input id={inputId} type="search" aria-label={`Filter ${label}`} value={filter} onChange={(e) => setFilter(e.target.value)} placeholder={`Filter ${body.length} rows`}
            style={{ ...s.input, width: 260, maxWidth: '100%', padding: '6px 10px', fontSize: 13 }} />
          {query && <span style={{ ...s.muted, fontSize: 12.5 }} aria-live="polite">{matching.length} of {body.length}</span>}
        </div>
      )}
      <div style={styles.tableBox}>
        <table aria-label={label} style={{ borderCollapse: 'collapse', fontSize: 13, width: '100%', wordBreak: 'normal' }}>
          <thead>
            <tr>{head.map((h, j) => <th key={j} scope="col" style={{ ...styles.th, ...widths[j] }}><InlineMarkdown text={h} /></th>)}</tr>
          </thead>
          <tbody>
            {shown.map((r, ri) => (
              <tr key={ri} className="report-tr">
                {r.map((c, j) => <td key={j} style={{ ...styles.td, ...widths[j], ...(ri === shown.length - 1 ? { borderBottom: 'none' } : {}) }}><Cell kind={kinds[j]} text={c} /></td>)}
              </tr>
            ))}
            {!shown.length && <tr><td colSpan={head.length} style={{ ...styles.td, borderBottom: 'none', color: colors.faint }}>No rows match.</td></tr>}
          </tbody>
        </table>
      </div>
      {!query && matching.length > ROWS_SHOWN && (
        <Button kind="link" small onClick={() => setAll(!all)} aria-expanded={all} style={{ marginTop: 4 }}>
          {all ? `Show the first ${ROWS_SHOWN}` : `Show all ${matching.length} rows`}
        </Button>
      )}
    </div>
  );
}

type ColumnKind = 'time' | 'result' | 'severity' | 'outcome' | 'yesno' | 'call' | 'code' | 'text';

function columnKind(header: string): ColumnKind {
  const h = header.toLowerCase();
  if (h === 'time') return 'time';
  if (h === 'result') return 'result';
  if (h === 'severity' || h === 'impact level') return 'severity';
  if (h === 'outcome') return 'outcome';
  if (h.startsWith('necessary')) return 'yesno';
  if (h === 'event' || h === 'call') return 'call';
  if (h === 'request parameters' || h === 'resources') return 'code';
  return 'text';
}

function Cell({ kind, text }: { kind: ColumnKind; text: string }) {
  const value = plain(text);
  switch (kind) {
    case 'time':
      return <TimeText value={value} />;
    case 'result':
      return value === 'ok' ? <Chip tone="success">ok</Chip> : <Chip tone="danger">{value}</Chip>;
    case 'severity':
      return <Chip tone={toneOf(value)}>{value}</Chip>;
    case 'outcome': {
      const [word, ...rest] = value.split(' ');
      const tone: Tone = /^approved/.test(word) ? 'success' : /^denied/.test(word) ? 'danger' : 'neutral';
      return <span style={{ display: 'inline-flex', flexWrap: 'wrap', gap: 4, alignItems: 'baseline' }}><Chip tone={tone}>{word}</Chip><span style={{ color: colors.muted, fontSize: 12.5 }}>{rest.join(' ')}</span></span>;
    }
    case 'yesno':
      return <Chip tone={/^no\b/i.test(value) ? 'warning' : 'neutral'}>{value}</Chip>;
    case 'call': {
      // `s3.amazonaws.com DeleteBucket`: the call first, the service after it.
      const m = /^([\w-]+)\.amazonaws\.com\s+(.+)$/.exec(value);
      return m
        ? <span style={{ whiteSpace: 'nowrap' }}><strong style={{ fontWeight: 600 }}>{m[2]}</strong> <span style={{ color: colors.faint, fontSize: 12 }}>{m[1]}</span></span>
        : <span style={{ fontWeight: 600 }}>{value}</span>;
    }
    case 'code':
      return value === '-' || !value ? <span style={{ color: colors.faint }}>-</span> : <Fold text={value} limit={120} mono />;
    default:
      // A region, a profile, a request id: one word, kept on one line.
      if (value.length <= 24 && !/\s/.test(value)) return <span style={{ whiteSpace: 'nowrap' }}><InlineMarkdown text={text} /></span>;
      return text.length > 280 ? <Fold text={value} limit={240} /> : <InlineMarkdown text={text} />;
  }
}

/** Long text folded to its first characters, unfolded on request. */
function Fold({ text, limit, mono }: { text: string; limit: number; mono?: boolean }) {
  const [open, setOpen] = useState(false);
  // Wide enough to read an ARN or a JSON line in a few rows: a table too wide scrolls in its box.
  const style: CSSProperties = mono
    ? { ...s.mono, fontSize: 11.5, overflowWrap: 'anywhere', display: 'inline-block', minWidth: text.length > 40 ? '16em' : undefined }
    : { overflowWrap: 'anywhere' };
  if (text.length <= limit) return <span style={style}>{text}</span>;
  return (
    <span style={style}>
      {open ? text : `${text.slice(0, limit)}…`}{' '}
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} style={styles.more}>{open ? 'less' : 'more'}</button>
    </span>
  );
}

/** A report time in the browser's time zone, the time as written in its title. */
function TimeText({ value, long }: { value: string; long?: boolean }) {
  const d = new Date(value);
  if (!value || isNaN(d.getTime())) return <span>{value}</span>;
  const shown = long
    ? d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'medium' })
    : d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
  return <time dateTime={value} title={value} style={{ whiteSpace: 'nowrap', fontVariantNumeric: 'tabular-nums' }}>{shown}</time>;
}

export function Chip({ tone, children }: { tone: Tone; children: ReactNode }) {
  const t = TONES[tone];
  return <span style={{ ...styles.chip, color: t.fg, backgroundColor: t.bg }}>{children}</span>;
}

function ToneIcon({ tone }: { tone: Tone }) {
  const color = TONES[tone].fg;
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" style={{ flexShrink: 0 }}>
      {tone === 'success' && <><circle cx="12" cy="12" r="9" /><path d="M8 12.5l2.7 2.7L16 10" /></>}
      {tone === 'warning' && <><path d="M12 3l10 18H2L12 3z" /><path d="M12 10v4.5" /><path d="M12 17.5h.01" /></>}
      {tone === 'danger' && <><circle cx="12" cy="12" r="9" /><path d="M12 7.5v5.5" /><path d="M12 16.5h.01" /></>}
      {tone === 'neutral' && <><circle cx="12" cy="12" r="9" /><path d="M8 12h8" /></>}
    </svg>
  );
}

/**
 * Scroll a section to the top, below the links (one or two rows of them, as
 * the width allows), and move the keyboard's focus to its heading.
 */
function goTo(id: string) {
  const el = document.getElementById(id);
  if (!el) return;
  const nav = document.querySelector<HTMLElement>('[data-report-nav]');
  const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  const top = el.getBoundingClientRect().top + window.scrollY - (nav?.offsetHeight ?? 0) - 12;
  window.scrollTo({ top: Math.max(0, top), behavior: reduce ? 'auto' : 'smooth' });
  el.focus({ preventScroll: true });
}

const styles: Record<string, CSSProperties> = {
  eyebrow: { fontSize: 11, fontWeight: 700, letterSpacing: 0.9, textTransform: 'uppercase', color: colors.faint },
  segmented: { display: 'inline-flex', padding: 2, borderRadius: 8, border: `1px solid ${colors.borderStrong}`, backgroundColor: colors.bg },
  segment: { border: 'none', background: 'transparent', color: colors.muted, fontSize: 12.5, fontWeight: 600, padding: '4px 10px', borderRadius: 6, cursor: 'pointer', fontFamily: 'inherit', minHeight: 24 },
  segmentOn: { backgroundColor: colors.surfaceRaised, color: colors.text, boxShadow: colors.shadow },
  panel: { border: `1px solid ${colors.border}`, borderRadius: 10, padding: '14px 16px', backgroundColor: colors.surface },
  verdict: { display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 15, fontWeight: 700, padding: '3px 12px 3px 9px', borderRadius: 999, border: '1px solid' },
  tile: { display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 4, lineHeight: 1.35, padding: '10px 12px', borderRadius: 10, border: `1px solid ${colors.border}`, backgroundColor: colors.surface, color: colors.text, fontFamily: 'inherit', textAlign: 'left', minWidth: 0 },
  attentionRow: { display: 'flex', alignItems: 'baseline', gap: 10, width: '100%', padding: '6px 8px', border: 'none', borderRadius: 7, background: 'transparent', color: colors.text, fontFamily: 'inherit', cursor: 'pointer' },
  details: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: '10px 18px', margin: 0, padding: '12px 16px', border: `1px solid ${colors.border}`, borderRadius: 10 },
  detailLabel: { fontSize: 11.5, fontWeight: 650, letterSpacing: 0.4, textTransform: 'uppercase', color: colors.faint, marginBottom: 2 },
  profile: { display: 'inline-flex', gap: 5, alignItems: 'baseline', padding: '1px 8px', borderRadius: 6, backgroundColor: colors.surfaceRaised, fontSize: 12.5 },
  nav: { position: 'sticky', top: 0, zIndex: 3, display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 2, padding: '8px 0', margin: '0 0 4px', backgroundColor: colors.surface, borderBottom: `1px solid ${colors.border}` },
  navLink: { display: 'inline-flex', alignItems: 'center', gap: 6, minHeight: 30, padding: '0 9px', borderRadius: 7, border: '1px solid transparent', textDecoration: 'none', color: colors.muted, fontSize: 13, whiteSpace: 'nowrap' },
  navLinkOn: { color: colors.text, backgroundColor: colors.primaryBg, border: `1px solid ${colors.primaryRing}` },
  count: { display: 'inline-block', minWidth: 20, padding: '0 6px', borderRadius: 999, fontSize: 11.5, fontWeight: 650, lineHeight: '18px', textAlign: 'center', color: colors.muted, backgroundColor: colors.surfaceRaised, fontVariantNumeric: 'tabular-nums' },
  dot: { width: 7, height: 7, borderRadius: 999, flexShrink: 0 },
  chip: { display: 'inline-block', padding: '1px 8px', borderRadius: 999, fontSize: 11.5, fontWeight: 650, lineHeight: '18px', whiteSpace: 'nowrap' },
  tableBox: { overflowX: 'auto', border: `1px solid ${colors.border}`, borderRadius: 10 },
  th: { textAlign: 'left', backgroundColor: colors.surfaceRaised, borderBottom: `1px solid ${colors.border}`, padding: '8px 10px', whiteSpace: 'nowrap', fontSize: 12, fontWeight: 650, color: colors.muted },
  td: { borderBottom: `1px solid ${colors.border}`, padding: '7px 10px', verticalAlign: 'top', lineHeight: 1.5 },
  more: { border: 'none', background: 'transparent', color: colors.primary, fontSize: 12, fontWeight: 600, cursor: 'pointer', padding: 0, fontFamily: 'inherit' },
};
