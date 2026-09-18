/**
 * Reports page - view and generate session reports.
 */

import React, { useCallback, useEffect, useState } from 'react';
import * as api from '../api';
import type { ReportSummary, ReportContent } from '../types';

export function ReportsPage() {
  const [reports, setReports] = useState<ReportSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [reportContent, setReportContent] = useState<ReportContent | null>(null);
  const [loading, setLoading] = useState(true);
  const [contentLoading, setContentLoading] = useState(false);
  const [generating, setGenerating] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadReports = useCallback(async () => {
    try {
      const data = await api.getReports();
      setReports(data);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load reports');
    } finally {
      setLoading(false);
    }
  }, []);

  const loadReportContent = useCallback(async (sessionId: string) => {
    setContentLoading(true);
    try {
      const content = await api.getReportContent(sessionId);
      setReportContent(content);
    } catch (e) {
      // Report might not exist yet
      setReportContent(null);
    } finally {
      setContentLoading(false);
    }
  }, []);

  useEffect(() => {
    loadReports();
  }, [loadReports]);

  useEffect(() => {
    if (selectedId) {
      loadReportContent(selectedId);
    } else {
      setReportContent(null);
    }
  }, [selectedId, loadReportContent]);

  const handleGenerate = async (sessionId: string) => {
    setGenerating(sessionId);
    try {
      await api.generateReport(sessionId);
      alert('Report generation started. This may take several minutes.');
      loadReports();
    } catch (e) {
      alert(e instanceof Error ? e.message : 'Failed to generate report');
    } finally {
      setGenerating(null);
    }
  };

  if (loading) {
    return <div style={styles.loading}>Loading reports...</div>;
  }

  return (
    <div style={styles.container}>
      <div style={styles.header}>
        <h2 style={styles.title}>Reports</h2>
      </div>

      {error && <div style={styles.error}>{error}</div>}

      <div style={styles.grid}>
        <div style={styles.list}>
          {reports.length === 0 ? (
            <div style={styles.empty}>
              No sessions available for reporting. Complete a session first.
            </div>
          ) : (
            reports.map((report) => (
              <ReportCard
                key={report.session_id}
                report={report}
                selected={report.session_id === selectedId}
                onSelect={() => setSelectedId(report.session_id)}
                onGenerate={() => handleGenerate(report.session_id)}
                generating={generating === report.session_id}
              />
            ))
          )}
        </div>

        <div style={styles.detail}>
          {contentLoading ? (
            <div style={styles.loading}>Loading report...</div>
          ) : reportContent ? (
            <ReportViewer content={reportContent} />
          ) : selectedId ? (
            <div style={styles.empty}>
              <p>No report generated yet.</p>
              <button
                onClick={() => handleGenerate(selectedId)}
                disabled={generating === selectedId}
                style={styles.generateButton}
              >
                {generating === selectedId ? 'Generating...' : 'Generate Report'}
              </button>
              <p style={styles.hint}>
                This may take several minutes due to CloudTrail lookup.
              </p>
            </div>
          ) : (
            <div style={styles.empty}>
              Select a session to view its report
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function ReportCard({
  report,
  selected,
  onSelect,
  onGenerate,
  generating,
}: {
  report: ReportSummary;
  selected: boolean;
  onSelect: () => void;
  onGenerate: () => void;
  generating: boolean;
}) {
  const workspaceName = report.workspace?.split('/').pop() || 'Unknown';

  return (
    <div
      onClick={onSelect}
      style={{
        ...styles.card,
        borderColor: selected ? '#3b82f6' : '#e5e7eb',
        backgroundColor: selected ? '#eff6ff' : '#fff',
      }}
    >
      <div style={styles.cardHeader}>
        <div style={styles.cardTitle}>
          {report.has_report ? '📄' : '📋'} {workspaceName}
        </div>
        {!report.has_report && (
          <button
            onClick={(e) => {
              e.stopPropagation();
              onGenerate();
            }}
            disabled={generating}
            style={styles.smallButton}
          >
            {generating ? '...' : 'Generate'}
          </button>
        )}
      </div>
      <div style={styles.cardMeta}>
        {report.session_id}
      </div>
      <div style={styles.cardMeta}>
        {report.start_time && new Date(report.start_time).toLocaleString()}
        {report.end_time && ` - ${new Date(report.end_time).toLocaleString()}`}
      </div>
      {report.has_report && report.report_generated_at && (
        <div style={styles.cardStatus}>
          ✅ Report generated {new Date(report.report_generated_at).toLocaleString()}
        </div>
      )}
    </div>
  );
}

function ReportViewer({ content }: { content: ReportContent }) {
  // Very simple markdown rendering
  const renderMarkdown = (markdown: string) => {
    const lines = markdown.split('\n');
    const elements: React.ReactNode[] = [];

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];

      if (line.startsWith('# ')) {
        elements.push(
          <h1 key={i} style={styles.h1}>{line.slice(2)}</h1>
        );
      } else if (line.startsWith('## ')) {
        elements.push(
          <h2 key={i} style={styles.h2}>{line.slice(3)}</h2>
        );
      } else if (line.startsWith('### ')) {
        elements.push(
          <h3 key={i} style={styles.h3}>{line.slice(4)}</h3>
        );
      } else if (line.startsWith('- ')) {
        elements.push(
          <li key={i} style={styles.li}>{line.slice(2)}</li>
        );
      } else if (line.startsWith('|')) {
        // Skip tables for now (complex to render)
        elements.push(
          <pre key={i} style={styles.pre}>{line}</pre>
        );
      } else if (line.trim()) {
        elements.push(
          <p key={i} style={styles.p}>{line}</p>
        );
      } else {
        elements.push(<br key={i} />);
      }
    }

    return elements;
  };

  return (
    <div style={styles.reportContainer}>
      <div style={styles.reportHeader}>
        <span>Session: {content.session_id}</span>
        {content.generated_at && (
          <span>Generated: {new Date(content.generated_at).toLocaleString()}</span>
        )}
      </div>
      <div style={styles.reportContent}>
        {renderMarkdown(content.markdown)}
      </div>
    </div>
  );
}

const styles: Record<string, React.CSSProperties> = {
  container: {},
  header: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 24,
  },
  title: {
    fontSize: 24,
    fontWeight: 600,
    margin: 0,
  },
  loading: {
    padding: 40,
    textAlign: 'center',
    color: '#6b7280',
  },
  error: {
    padding: 12,
    backgroundColor: '#fef2f2',
    color: '#dc2626',
    borderRadius: 6,
    marginBottom: 16,
  },
  empty: {
    padding: 40,
    textAlign: 'center',
    color: '#9ca3af',
  },
  hint: {
    fontSize: 12,
    marginTop: 12,
  },
  grid: {
    display: 'grid',
    gridTemplateColumns: '300px 1fr',
    gap: 24,
  },
  list: {},
  detail: {
    backgroundColor: '#fff',
    border: '1px solid #e5e7eb',
    borderRadius: 8,
    padding: 20,
    minHeight: 500,
    overflow: 'auto',
  },
  card: {
    padding: 12,
    border: '1px solid #e5e7eb',
    borderRadius: 8,
    marginBottom: 8,
    cursor: 'pointer',
    transition: 'all 0.15s ease',
  },
  cardHeader: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 4,
  },
  cardTitle: {
    fontWeight: 600,
    fontSize: 14,
  },
  cardMeta: {
    fontSize: 11,
    color: '#6b7280',
  },
  cardStatus: {
    fontSize: 11,
    color: '#22c55e',
    marginTop: 4,
  },
  smallButton: {
    padding: '2px 8px',
    backgroundColor: '#3b82f6',
    color: '#fff',
    border: 'none',
    borderRadius: 4,
    fontSize: 11,
    cursor: 'pointer',
  },
  generateButton: {
    padding: '10px 20px',
    backgroundColor: '#3b82f6',
    color: '#fff',
    border: 'none',
    borderRadius: 6,
    fontSize: 14,
    cursor: 'pointer',
    marginTop: 16,
  },
  reportContainer: {},
  reportHeader: {
    display: 'flex',
    justifyContent: 'space-between',
    fontSize: 12,
    color: '#6b7280',
    marginBottom: 16,
    paddingBottom: 12,
    borderBottom: '1px solid #e5e7eb',
  },
  reportContent: {
    fontSize: 14,
    lineHeight: 1.6,
  },
  h1: {
    fontSize: 24,
    fontWeight: 700,
    marginTop: 24,
    marginBottom: 12,
  },
  h2: {
    fontSize: 20,
    fontWeight: 600,
    marginTop: 20,
    marginBottom: 10,
  },
  h3: {
    fontSize: 16,
    fontWeight: 600,
    marginTop: 16,
    marginBottom: 8,
  },
  p: {
    marginBottom: 8,
  },
  li: {
    marginLeft: 20,
    marginBottom: 4,
  },
  pre: {
    backgroundColor: '#f9fafb',
    padding: '2px 8px',
    borderRadius: 4,
    fontSize: 12,
    fontFamily: 'monospace',
    overflow: 'auto',
  },
};
