/**
 * Card displaying a session summary.
 */

import React from 'react';
import type { SessionSummary } from '../types';

export interface SessionCardProps {
  session: SessionSummary;
  onSelect?: (sessionId: string) => void;
  onStop?: (sessionId: string) => void;
  selected?: boolean;
}

const statusColors: Record<string, string> = {
  running: '#22c55e',
  starting: '#eab308',
  stopping: '#f97316',
  stopped: '#6b7280',
  error: '#ef4444',
};

const statusLabels: Record<string, string> = {
  running: 'Running',
  starting: 'Starting...',
  stopping: 'Stopping...',
  stopped: 'Stopped',
  error: 'Error',
};

export function SessionCard({ session, onSelect, onStop, selected }: SessionCardProps) {
  const isActive = session.status === 'running' || session.status === 'starting';
  const workspaceName = session.workspace?.split('/').pop() || session.workspace || 'Unknown';
  
  const formatTime = (iso?: string) => {
    if (!iso) return '-';
    try {
      return new Date(iso).toLocaleString();
    } catch {
      return iso;
    }
  };

  return (
    <div
      onClick={() => onSelect?.(session.session_id)}
      style={{
        padding: '12px 16px',
        border: `1px solid ${selected ? '#3b82f6' : '#e5e7eb'}`,
        borderRadius: '8px',
        backgroundColor: selected ? '#eff6ff' : '#fff',
        cursor: 'pointer',
        marginBottom: '8px',
        transition: 'all 0.15s ease',
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
        <div style={{ flex: 1 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '4px' }}>
            <span
              style={{
                width: '8px',
                height: '8px',
                borderRadius: '50%',
                backgroundColor: statusColors[session.status] || '#6b7280',
                display: 'inline-block',
              }}
            />
            <span style={{ fontWeight: 600, fontSize: '14px' }}>{workspaceName}</span>
            {session.has_pending_permissions && (
              <span
                style={{
                  backgroundColor: '#fef3c7',
                  color: '#92400e',
                  padding: '2px 6px',
                  borderRadius: '4px',
                  fontSize: '11px',
                  fontWeight: 500,
                }}
              >
                Permission Request
              </span>
            )}
          </div>
          
          <div style={{ fontSize: '12px', color: '#6b7280', marginBottom: '4px' }}>
            {session.session_id}
          </div>
          
          <div style={{ fontSize: '12px', color: '#9ca3af' }}>
            <span>{statusLabels[session.status] || session.status}</span>
            <span style={{ margin: '0 8px' }}>•</span>
            <span>{session.profiles.join(', ') || 'No profiles'}</span>
            {session.start_time && (
              <>
                <span style={{ margin: '0 8px' }}>•</span>
                <span>Started {formatTime(session.start_time)}</span>
              </>
            )}
          </div>
        </div>
        
        {isActive && onStop && (
          <button
            onClick={(e) => {
              e.stopPropagation();
              onStop(session.session_id);
            }}
            style={{
              padding: '6px 12px',
              backgroundColor: '#fee2e2',
              color: '#dc2626',
              border: 'none',
              borderRadius: '4px',
              fontSize: '12px',
              fontWeight: 500,
              cursor: 'pointer',
            }}
          >
            Stop
          </button>
        )}
      </div>
    </div>
  );
}
