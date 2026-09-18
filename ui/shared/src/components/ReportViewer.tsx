/**
 * Markdown report viewer.
 */

import React from 'react';
import type { ReportContent } from '../types';

export interface ReportViewerProps {
  report: ReportContent | null;
  loading?: boolean;
  error?: Error | null;
  onGenerate?: () => void;
  generating?: boolean;
}

export function ReportViewer({
  report,
  loading,
  error,
  onGenerate,
  generating,
}: ReportViewerProps) {
  if (loading) {
    return (
      <div style={{ padding: '20px', textAlign: 'center', color: '#6b7280' }}>
        Loading report...
      </div>
    );
  }

  if (error) {
    const isNotFound = (error as { status?: number }).status === 404;
    
    if (isNotFound && onGenerate) {
      return (
        <div style={{ padding: '20px', textAlign: 'center' }}>
          <p style={{ color: '#6b7280', marginBottom: '16px' }}>
            No report generated yet for this session.
          </p>
          <button
            onClick={onGenerate}
            disabled={generating}
            style={{
              padding: '10px 20px',
              backgroundColor: '#3b82f6',
              color: '#fff',
              border: 'none',
              borderRadius: '6px',
              fontSize: '14px',
              fontWeight: 500,
              cursor: generating ? 'not-allowed' : 'pointer',
              opacity: generating ? 0.6 : 1,
            }}
          >
            {generating ? 'Generating...' : 'Generate Report'}
          </button>
          {generating && (
            <p style={{ color: '#9ca3af', fontSize: '13px', marginTop: '12px' }}>
              This may take several minutes due to CloudTrail lookup...
            </p>
          )}
        </div>
      );
    }

    return (
      <div style={{ padding: '20px', color: '#dc2626' }}>
        <p style={{ fontWeight: 500, marginBottom: '4px' }}>Error loading report</p>
        <p style={{ fontSize: '14px' }}>{error.message}</p>
      </div>
    );
  }

  if (!report) {
    return (
      <div style={{ padding: '20px', textAlign: 'center', color: '#9ca3af' }}>
        Select a session to view its report.
      </div>
    );
  }

  return (
    <div style={{ padding: '16px' }}>
      <div
        style={{
          fontSize: '12px',
          color: '#6b7280',
          marginBottom: '12px',
          display: 'flex',
          justifyContent: 'space-between',
        }}
      >
        <span>Session: {report.session_id}</span>
        {report.generated_at && <span>Generated: {new Date(report.generated_at).toLocaleString()}</span>}
      </div>
      
      <div
        style={{
          backgroundColor: '#fff',
          border: '1px solid #e5e7eb',
          borderRadius: '8px',
          padding: '20px',
          overflow: 'auto',
        }}
      >
        {/* Simple markdown rendering - in production, use a proper markdown renderer */}
        <MarkdownContent content={report.markdown} />
      </div>
    </div>
  );
}

/**
 * Simple markdown renderer.
 * For production, replace with react-markdown or similar.
 */
function MarkdownContent({ content }: { content: string }) {
  // Very basic markdown parsing for display
  const lines = content.split('\n');
  const elements: React.ReactNode[] = [];
  let inTable = false;
  let tableRows: string[][] = [];

  const processLine = (line: string, index: number): React.ReactNode => {
    // Headers
    if (line.startsWith('# ')) {
      return <h1 key={index} style={{ fontSize: '24px', fontWeight: 700, marginTop: '24px', marginBottom: '12px' }}>{line.slice(2)}</h1>;
    }
    if (line.startsWith('## ')) {
      return <h2 key={index} style={{ fontSize: '20px', fontWeight: 600, marginTop: '20px', marginBottom: '10px' }}>{line.slice(3)}</h2>;
    }
    if (line.startsWith('### ')) {
      return <h3 key={index} style={{ fontSize: '16px', fontWeight: 600, marginTop: '16px', marginBottom: '8px' }}>{line.slice(4)}</h3>;
    }

    // Lists
    if (line.startsWith('- ')) {
      return <li key={index} style={{ marginLeft: '20px', marginBottom: '4px' }}>{processInline(line.slice(2))}</li>;
    }

    // Empty lines
    if (!line.trim()) {
      return <br key={index} />;
    }

    // Regular text
    return <p key={index} style={{ marginBottom: '8px', lineHeight: 1.6 }}>{processInline(line)}</p>;
  };

  const processInline = (text: string): React.ReactNode => {
    // Bold
    const parts = text.split(/\*\*(.+?)\*\*/g);
    return parts.map((part, i) => 
      i % 2 === 1 ? <strong key={i}>{part}</strong> : part
    );
  };

  // Process lines (simplified - doesn't handle tables well)
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    
    // Skip table separators
    if (line.match(/^\|[-:|]+\|$/)) {
      continue;
    }
    
    // Handle table rows
    if (line.startsWith('|') && line.endsWith('|')) {
      const cells = line.slice(1, -1).split('|').map(c => c.trim());
      if (!inTable) {
        inTable = true;
        tableRows = [];
      }
      tableRows.push(cells);
      
      // Check if next line is not a table row
      const nextLine = lines[i + 1];
      if (!nextLine || (!nextLine.startsWith('|') && !nextLine.match(/^\|[-:|]+\|$/))) {
        // Render table
        elements.push(
          <table key={i} style={{ borderCollapse: 'collapse', width: '100%', marginBottom: '16px', fontSize: '13px' }}>
            <thead>
              <tr>
                {tableRows[0]?.map((cell, j) => (
                  <th key={j} style={{ border: '1px solid #e5e7eb', padding: '8px', backgroundColor: '#f9fafb', textAlign: 'left' }}>
                    {cell}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {tableRows.slice(1).map((row, ri) => (
                <tr key={ri}>
                  {row.map((cell, ci) => (
                    <td key={ci} style={{ border: '1px solid #e5e7eb', padding: '8px' }}>
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        );
        inTable = false;
        tableRows = [];
      }
      continue;
    }
    
    elements.push(processLine(line, i));
  }

  return <div style={{ fontFamily: 'system-ui, -apple-system, sans-serif' }}>{elements}</div>;
}
