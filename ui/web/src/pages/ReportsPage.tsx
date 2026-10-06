/**
 * Reports page: a scan per session (`cactus scan`) and the report it wrote.
 */

import { useEffect, useState } from 'react';
import * as api from '../api';
import type { ReportContent, ReportLevel, ReportSummary, ScanStatus } from '../types';
import { Button, PageHeader, baseName, colors, formatDate, s } from '../ui';
import { Markdown } from '../components/Markdown';
import { agentsAndEditor } from '../cli';

type Level = ReportLevel | 'off';

const LEVELS: { value: Level; label: string }[] = [
  { value: 'critical', label: 'critical (default): write events' },
  { value: 'medium', label: 'medium' },
  { value: 'low', label: 'low: read events too' },
  { value: 'off', label: 'off: evidence only, no analysis' },
];

export function ReportsPage() {
  const [reports, setReports] = useState<ReportSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [content, setContent] = useState<ReportContent | null>(null);
  const [loading, setLoading] = useState(true);
  const [contentLoading, setContentLoading] = useState(false);
  const [generating, setGenerating] = useState<string | null>(null);
  const [level, setLevel] = useState<Level>('critical');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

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

  const handleGenerate = async (sessionId: string) => {
    setGenerating(sessionId);
    setError(null);
    try {
      await api.generateReport(sessionId, level === 'off' ? { noAnalysis: true } : { level });
      setNotice(`Scan started for ${sessionId}`);
      const data = await api.getReports();
      setReports(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to start the scan');
    } finally {
      setGenerating(null);
    }
  };

  if (loading) return <div style={s.empty}>Loading…</div>;

  return (
    <div>
      <PageHeader title="Reports" subtitle="What each session did in AWS, next to what you asked for.">
        <label htmlFor="report-level" style={s.muted}>Level</label>
        <select id="report-level" style={{ ...s.input, width: 'auto' }} value={level} onChange={(e) => setLevel(e.target.value as Level)}>
          {LEVELS.map((l) => (
            <option key={l.value} value={l.value}>{l.label}</option>
          ))}
        </select>
      </PageHeader>

      {error && <div style={s.error}>{error}</div>}
      {notice && (
        <div style={{ ...s.success, ...s.row, justifyContent: 'space-between' }}>
          <span>{notice}</span>
          <Button kind="link" small onClick={() => setNotice(null)}>✕</Button>
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: '320px 1fr', gap: 16 }}>
        <div>
          {reports.length === 0 ? (
            <div style={s.empty}>No finished sessions yet.</div>
          ) : (
            reports.map((report) => (
              <div
                key={report.session_id}
                onClick={() => setSelectedId(report.session_id)}
                style={{ ...s.card, cursor: 'pointer', marginBottom: 8, padding: 12, borderColor: report.session_id === selectedId ? colors.primary : colors.border, backgroundColor: report.session_id === selectedId ? colors.primaryBg : colors.surface }}
              >
                <div style={{ ...s.row, justifyContent: 'space-between' }}>
                  <strong style={{ fontSize: 14 }}>{report.has_report ? '📄' : '📋'} {baseName(report.workspace)}</strong>
                  <Button
                    small
                    kind={report.has_report ? 'secondary' : 'primary'}
                    disabled={generating === report.session_id}
                    onClick={(e) => { e.stopPropagation(); handleGenerate(report.session_id); }}
                  >
                    {generating === report.session_id ? '…' : report.has_report ? 'Scan again' : 'Scan'}
                  </Button>
                </div>
                <div style={{ ...s.muted, fontSize: 11 }}>
                  {report.session_id}{agentsAndEditor(report.agents, report.ide) ? ` · ${agentsAndEditor(report.agents, report.ide)}` : ''}
                </div>
                <div style={{ ...s.muted, fontSize: 11 }}>
                  {formatDate(report.start_time)}{report.end_time ? ` → ${formatDate(report.end_time)}` : ' (running)'} · {report.profiles.join(', ')}
                </div>
                {report.scan && ['queued', 'running', 'failed', 'stale'].includes(report.scan.status) ? (
                  <ScanLine scan={report.scan} />
                ) : report.has_report && report.report_generated_at && (
                  <div style={{ fontSize: 11, color: report.scan?.analysis_error ? colors.warning : colors.success, marginTop: 2 }}>
                    {report.scan?.analysis_error ? '⚠️' : '✅'} generated {formatDate(report.report_generated_at)}
                    {report.scan?.analysis_error && ', the analysis failed'}
                  </div>
                )}
              </div>
            ))
          )}
        </div>

        <div style={{ ...s.card, minHeight: 400, overflow: 'auto' }}>
          {selected?.scan && <ScanProblem scan={selected.scan} />}
          {contentLoading ? (
            <div style={s.empty}>Loading report…</div>
          ) : content ? (
            <>
              <div style={{ ...s.row, justifyContent: 'space-between', ...s.muted, paddingBottom: 10, borderBottom: `1px solid ${colors.border}`, marginBottom: 12 }}>
                <span>Session {content.session_id}</span>
                {content.generated_at && <span>Generated {formatDate(content.generated_at)}</span>}
              </div>
              <Markdown text={content.markdown} />
            </>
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
    </div>
  );
}

/** A scan that has not ended well, or not ended yet, on a session's card. */
function ScanLine({ scan }: { scan: ScanStatus }) {
  if (scan.status === 'failed') {
    return <div style={{ fontSize: 11, color: colors.danger, marginTop: 2 }}>❌ scan failed: see the report pane</div>;
  }
  if (scan.status === 'stale') {
    return <div style={{ fontSize: 11, color: colors.warning, marginTop: 2 }}>⚠️ the last scan stopped without finishing</div>;
  }
  return <div style={{ fontSize: 11, color: colors.muted, marginTop: 2 }}>⏳ {scan.status === 'queued' ? 'scan starting…' : `scanning: ${scan.stage || 'running'}…`}</div>;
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
        <strong>The report was written, but the model's analysis failed.</strong> {scan.analysis_error}
      </div>
    );
  }
  return null;
}
