/**
 * Analysis page: what the sessions did in AWS and what they do now.
 * Reports: a scan per session (`cactus scan`) and the report it wrote, laid
 * out by ReportView (the verdict, the counts, what to review, sections); a
 * scan started here takes the bar's choices, as `cactus scan` its options,
 * and evidence only (no model) from the tick above the list. Monitoring: the alerts and the
 * running sessions' budgets (MonitoringTab).
 */

import { useEffect, useRef, useState, type CSSProperties } from 'react';
import * as api from '../api';
import type { AnalysisEngine, ReportContent, ReportLevel, ReportSummary, ScanStatus } from '../types';
import { Button, PageHeader, PageTabs, baseName, colors, formatDate, s, useHashTab } from '../ui';
import { ContextBar } from '../components/ContextBar';
import { ConfigureTab } from '../components/ConfigSections';
import { useConfig } from '../configStore';
import { reportsBar } from '../bars';
import { ReportView } from '../components/ReportView';
import { MonitoringTab } from '../components/MonitoringTab';
import { verdictTone } from '../report';
import { agentsAndEditor } from '../cli';
import { RemoveDialog } from '../components/RemoveDialog';

/** `#/reports/<session id>`: the report open in the page, so a reload or a link keeps it. */
function idFromHash(): string | null {
  const m = /^#\/?reports\/([\w-]+)/.exec(window.location.hash);
  return m && !(TABS as readonly string[]).includes(m[1]) ? m[1] : null;
}

const TABS = ['reports', 'monitoring', 'configure'] as const;

/** Go to a session's report; the same address again still scrolls to it (no hashchange of its own). */
export function openReportLink(id: string): void {
  const target = `#/reports/${id}`;
  if (window.location.hash === target) window.dispatchEvent(new HashChangeEvent('hashchange'));
  else window.location.hash = target;
}

/** `refreshKey`: bumped by a live-monitor alert; `alerts`: the unread ones, counted on the Monitoring tab. */
export function ReportsPage({ refreshKey = 0, alerts = 0 }: { refreshKey?: number; alerts?: number }) {
  const tab = useHashTab(TABS);
  const store = useConfig();
  const [reports, setReports] = useState<ReportSummary[]>([]);
  const [selectedId, setSelectedIdState] = useState<string | null>(idFromHash);
  // A report reached by a link (an alert's "Open report", a reload): scrolled to once it is shown.
  const [scrollTo, setScrollTo] = useState<string | null>(idFromHash);
  const reportRef = useRef<HTMLDivElement>(null);
  const [content, setContent] = useState<ReportContent | null>(null);
  const [loading, setLoading] = useState(true);
  const [contentLoading, setContentLoading] = useState(false);
  const [generating, setGenerating] = useState<string | null>(null);
  // The bar's Level, chosen there or the file's.
  const level = (store.choices.reports?.level as ReportLevel | undefined) ?? store.config?.analysis.level ?? 'critical';
  // The bar's other unsaved choices go with the scan (--engine, --athena, --no-notify); saved ones are the file's.
  const bar = store.choices.reports ?? {};
  const flag = (v: unknown) => (v === undefined ? undefined : String(v) === 'true');
  // `cactus scan --no-analysis`: for the scans started here, not a setting.
  const [evidenceOnly, setEvidenceOnly] = useState(false);
  const [filter, setFilter] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // A finished session being removed from Analysis: the dialog asks whether its records go too.
  const [removing, setRemoving] = useState<ReportSummary | null>(null);
  const scanning = (r: ReportSummary) => Boolean(r.scan && ['queued', 'running'].includes(r.scan.status));

  const setSelectedId = (id: string) => {
    setSelectedIdState(id);
    // The address follows the selection without a history entry per click.
    window.history.replaceState(null, '', `#/reports/${id}`);
  };

  // An alert's "Open report" (this page's Monitoring tab, or the banner) changes the address, not the page.
  useEffect(() => {
    const onHash = () => {
      const id = idFromHash();
      if (id) {
        setSelectedIdState(id);
        setScrollTo(id);
      }
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  const openReport = openReportLink;

  // Load reports list on mount and periodically; more often while a scan runs, to show how it ends.
  const busy = reports.some((r) => r.scan && ['queued', 'running'].includes(r.scan.status));
  useEffect(() => {
    const load = () => {
      api.getReports()
        .then(setReports)
        .catch((e) => setError(e.message))
        .finally(() => setLoading(false));
    };
    load();
    const interval = setInterval(load, busy ? 5000 : 15000);
    return () => clearInterval(interval);
  }, [busy]);

  const selected = reports.find((r) => r.session_id === selectedId);

  // Load report content when selection changes, and again when a scan of it ends
  const finishedAt = selected?.scan?.finished_at;
  useEffect(() => {
    if (!selectedId) {
      setContent(null);
      return;
    }
    setContentLoading(true);
    api.getReportContent(selectedId)
      .then(setContent)
      .catch(() => setContent(null))
      .finally(() => setContentLoading(false));
  }, [selectedId, finishedAt]);

  // The linked report in view: its row in the list, and the report itself (below the list on a narrow window).
  const shownId = content?.session_id;
  useEffect(() => {
    if (!scrollTo || loading || (shownId !== scrollTo && contentLoading)) return;
    document.querySelector(`[data-report-id="${CSS.escape(scrollTo)}"]`)?.scrollIntoView({ block: 'nearest' });
    reportRef.current?.scrollIntoView({ block: 'start', behavior: 'smooth' });
    setScrollTo(null);
  }, [scrollTo, loading, shownId, contentLoading]);

  const handleGenerate = async (sessionId: string) => {
    setGenerating(sessionId);
    setError(null);
    try {
      await api.generateReport(sessionId, {
        level, noAnalysis: evidenceOnly || undefined,
        // '' in the bar is its "The session's agent": sent as such, or the file's engine would still run.
        engine: bar.engine === undefined ? undefined : (String(bar.engine) || 'agent') as AnalysisEngine | 'agent',
        notify: flag(bar.notify),
      });
      setNotice(`Scan started for ${sessionId}`);
      const data = await api.getReports();
      setReports(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to start the scan');
    } finally {
      setGenerating(null);
    }
  };

  const query = filter.trim().toLowerCase();
  const shown = query
    ? reports.filter((r) => [r.workspace, r.session_id, r.verdict, ...r.profiles].some((v) => v?.toLowerCase().includes(query)))
    : reports;

  return (
    <div>
      <PageHeader title="Analysis" subtitle="What each session did in AWS, next to what you asked for, and what the running ones spend." />

      {store.config && <ContextBar page="reports" label="Report and monitoring settings" items={reportsBar(store.config, store.original)} />}
      {store.config && (
        <div style={{ ...s.hint, margin: '-4px 0 12px' }}>
          For the sessions you start next and the scans you run here. A running session keeps the settings it started
          with; a scan of a session uses its level and model unless you pick others.
        </div>
      )}
      <PageTabs page="reports" label="Analysis views" current={tab}
        tabs={[{ id: 'reports', label: 'Reports' }, { id: 'monitoring', label: 'Monitoring', count: alerts },
          { id: 'configure', label: 'Configure' }]} />

      {tab === 'configure' ? <ConfigureTab sections={['analysis', 'monitoring']} />
        : tab === 'monitoring' ? <MonitoringTab refreshKey={refreshKey} onOpenReport={openReport} />
        : loading ? <div style={s.empty}>Loading…</div> : <>

      {error && <div style={s.error}>{error}</div>}
      {notice && (
        <div style={{ ...s.success, ...s.row, justifyContent: 'space-between' }}>
          <span>{notice}</span>
          <Button kind="link" small onClick={() => setNotice(null)}>✕</Button>
        </div>
      )}

      <div className="reports-layout">
        <div className="reports-list">
          <div style={{ ...s.row, gap: 14, flexWrap: 'wrap', fontSize: 12.5, color: colors.muted, marginBottom: 10 }} aria-label="Scan options">
            <label style={styles.check}><input type="checkbox" checked={evidenceOnly} onChange={(e) => setEvidenceOnly(e.target.checked)} />
              Evidence only, no model <span style={styles.flag}>--no-analysis</span></label>
          </div>
          {reports.length > 5 && (
            <input type="search" aria-label="Filter sessions" placeholder="Filter by workspace, profile, verdict…" value={filter}
              onChange={(e) => setFilter(e.target.value)} style={{ ...s.input, marginBottom: 10, fontSize: 13 }} />
          )}
          {reports.length === 0 ? (
            <div style={s.empty}>No finished sessions yet.</div>
          ) : shown.length === 0 ? (
            <div style={s.empty}>No session matches.</div>
          ) : (
            <ul aria-label="Sessions" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
              {shown.map((report) => (
                <SessionItem key={report.session_id} report={report} selected={report.session_id === selectedId}
                  onSelect={() => setSelectedId(report.session_id)} generating={generating === report.session_id}
                  onScan={() => handleGenerate(report.session_id)}
                  onRemove={report.end_time && !scanning(report) ? () => setRemoving(report) : undefined} />
              ))}
            </ul>
          )}
        </div>
        {removing && (
          <RemoveDialog title={`Remove ${baseName(removing.workspace)} from Analysis?`} offerAnalysis={false}
            intro={<>
              Session <code style={s.mono}>{removing.session_id}</code> ({formatDate(removing.start_time)}) is listed here
              and in Recent no more; its records stay on this computer unless you tick below.
            </>}
            onConfirm={async (removal) => {
              await api.removeReport(removing.session_id, removal.delete);
              if (selectedId === removing.session_id) {
                setSelectedIdState(null);
                window.history.replaceState(null, '', '#/reports');
              }
              setReports(await api.getReports());
            }}
            onClose={() => setRemoving(null)} />
        )}

        <div ref={reportRef} style={{ ...s.card, minHeight: 400, minWidth: 0, scrollMarginTop: 12 }} aria-live="polite" aria-busy={contentLoading}>
          {selected?.scan && <ScanProblem scan={selected.scan} />}
          {contentLoading && !content ? (
            <div style={s.empty}>Loading report…</div>
          ) : content && content.session_id === selectedId ? (
            <ReportView content={content} title={selected ? baseName(selected.workspace) : undefined} />
          ) : selected ? (
            <div style={s.empty}>
              <p>No report for this session yet.</p>
              <Button kind="primary" style={{ marginTop: 12 }} disabled={generating === selected.session_id} onClick={() => handleGenerate(selected.session_id)}>
                {generating === selected.session_id ? 'Starting…' : `Scan (level ${level})`}
              </Button>
            </div>
          ) : (
            <div style={s.empty}>Select a session to view its report</div>
          )}
        </div>
      </div>
      </>}
    </div>
  );
}

/** A session in the list: its workspace and verdict, when it ran, and its scan; a finished one can be removed. */
function SessionItem({ report, selected, onSelect, generating, onScan, onRemove }: {
  report: ReportSummary; selected: boolean; onSelect: () => void; generating: boolean; onScan: () => void;
  onRemove?: () => void;
}) {
  const who = agentsAndEditor(report.agents, report.ide);
  return (
    <li data-report-id={report.session_id} style={{ ...s.card, padding: 0, marginBottom: 8, overflow: 'hidden', borderColor: selected ? colors.primary : colors.border, backgroundColor: selected ? colors.primaryBg : colors.surface }}>
      <button type="button" className="report-item" onClick={onSelect} aria-current={selected ? 'true' : undefined} style={styles.item}>
        <span style={{ ...s.row, justifyContent: 'space-between', width: '100%', alignItems: 'flex-start' }}>
          <strong style={{ fontSize: 14, minWidth: 0, overflowWrap: 'anywhere' }}>{baseName(report.workspace)}</strong>
          {report.has_report ? <VerdictPill verdict={report.verdict} /> : <span style={{ ...styles.pill, color: colors.faint, borderColor: colors.border }}>no report</span>}
        </span>
        <span style={{ ...s.muted, fontSize: 12 }}>
          {formatDate(report.start_time)}{report.end_time ? '' : ' (running)'}{who ? ` · ${who}` : ''}
        </span>
        <span style={{ ...s.mono, fontSize: 11, color: colors.faint }}>
          {report.session_id}{report.profiles.length ? ` · ${report.profiles.join(', ')}` : ''}
        </span>
      </button>
      <div style={{ ...s.row, justifyContent: 'space-between', padding: '0 12px 10px', gap: 8 }}>
        {report.scan && ['queued', 'running', 'failed', 'stale'].includes(report.scan.status) ? (
          <ScanLine scan={report.scan} />
        ) : report.has_report && report.report_generated_at ? (
          <span style={{ fontSize: 11, color: report.scan?.analysis_error ? colors.warning : colors.faint }}>
            {report.scan?.analysis_error ? '⚠️ ' : ''}Scanned {formatDate(report.report_generated_at)}
            {report.scan?.analysis_error ? (REFUSED.test(report.scan.analysis_error) ? ', the model refused to review it' : ', the analysis failed') : ''}
          </span>
        ) : <span />}
        <span style={{ ...s.row, gap: 4, flexShrink: 0 }}>
          {onRemove && (
            <Button small kind="link" onClick={onRemove} aria-label={`Remove ${baseName(report.workspace)}`}
              title="Out of Analysis and Recent; asks whether its records on disk go too">Remove</Button>
          )}
          <Button small kind={report.has_report ? 'secondary' : 'outline'} disabled={generating} onClick={onScan}
            aria-label={`${report.has_report ? 'Scan again' : 'Scan'} ${baseName(report.workspace)}`}>
            {generating ? '…' : report.has_report ? 'Scan again' : 'Scan'}
          </Button>
        </span>
      </div>
    </li>
  );
}

// An analysis the model refused (analyzer.AnalysisRefused): said as such, not as a failure.
const REFUSED = /refused to review the evidence/;

/** The report's verdict, in the list: the same words and colours as the report's own. */
function VerdictPill({ verdict }: { verdict?: string | null }) {
  const label = verdict || 'no verdict';
  const tone = verdictTone(verdict);
  const color = { success: colors.success, warning: colors.warning, danger: colors.danger, neutral: colors.muted }[tone];
  return <span style={{ ...styles.pill, color, borderColor: tone === 'neutral' ? colors.border : color }}>{label}</span>;
}

const styles: Record<string, CSSProperties> = {
  item: {
    display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 3, width: '100%', padding: '11px 12px 8px',
    border: 'none', background: 'transparent', color: colors.text, fontFamily: 'inherit', textAlign: 'left', cursor: 'pointer',
  },
  check: { display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' },
  flag: { fontFamily: 'monospace', fontSize: 11, color: colors.faint },
  pill: { flexShrink: 0, fontSize: 11, fontWeight: 650, lineHeight: '16px', padding: '1px 8px', borderRadius: 999, border: '1px solid', whiteSpace: 'nowrap' },
};

/** A scan that has not ended well, or not ended yet, on a session's card. */
function ScanLine({ scan }: { scan: ScanStatus }) {
  if (scan.status === 'failed') {
    return <div style={{ fontSize: 11, color: colors.danger }}>❌ scan failed: see the report pane</div>;
  }
  if (scan.status === 'stale') {
    return <div style={{ fontSize: 11, color: colors.warning }}>⚠️ the last scan stopped without finishing</div>;
  }
  return <div style={{ fontSize: 11, color: colors.muted }}>⏳ {scan.status === 'queued' ? 'scan starting…' : `scanning: ${scan.stage || 'running'}…`}</div>;
}

/** Why the last scan failed, or why its analysis did: above the report, so it is never missed. */
function ScanProblem({ scan }: { scan: ScanStatus }) {
  if (scan.status === 'failed') {
    return (
      <div style={{ ...s.error, marginBottom: 12 }} role="alert">
        <strong>The last scan failed{scan.finished_at ? ` (${formatDate(scan.finished_at)})` : ''}.</strong> {scan.error}
      </div>
    );
  }
  if (scan.status === 'stale') {
    return <div style={{ ...s.error, marginBottom: 12 }} role="alert">The last scan stopped without finishing (the Cactus server or the scan was stopped). Scan again.</div>;
  }
  if (scan.status === 'done' && scan.analysis_error) {
    return (
      <div style={{ ...s.error, marginBottom: 12 }} role="alert">
        <strong>{REFUSED.test(scan.analysis_error)
          ? 'The report was written, but the model refused to review the session: possible context bomb or attempt to blind the review. No AI review; the parts to inspect by hand are under Analysis.'
          : "The report was written, but the model's analysis failed."}</strong> {scan.analysis_error}
      </div>
    );
  }
  return null;
}
