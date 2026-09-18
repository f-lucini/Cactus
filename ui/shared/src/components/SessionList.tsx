/**
 * List of sessions with filtering.
 */

import React, { useMemo, useState } from 'react';
import type { SessionSummary } from '../types';
import { SessionCard } from './SessionCard';

export interface SessionListProps {
  sessions: SessionSummary[];
  selectedId?: string;
  onSelect?: (sessionId: string) => void;
  onStop?: (sessionId: string) => void;
  loading?: boolean;
  error?: Error | null;
}

type FilterType = 'all' | 'active' | 'stopped';

export function SessionList({
  sessions,
  selectedId,
  onSelect,
  onStop,
  loading,
  error,
}: SessionListProps) {
  const [filter, setFilter] = useState<FilterType>('all');

  const filteredSessions = useMemo(() => {
    switch (filter) {
      case 'active':
        return sessions.filter(
          (s) => s.status === 'running' || s.status === 'starting' || s.status === 'stopping'
        );
      case 'stopped':
        return sessions.filter((s) => s.status === 'stopped' || s.status === 'error');
      default:
        return sessions;
    }
  }, [sessions, filter]);

  const activeCount = sessions.filter(
    (s) => s.status === 'running' || s.status === 'starting'
  ).length;

  if (loading) {
    return (
      <div style={{ padding: '20px', textAlign: 'center', color: '#6b7280' }}>
        Loading sessions...
      </div>
    );
  }

  if (error) {
    return (
      <div style={{ padding: '20px', color: '#dc2626' }}>
        <p style={{ fontWeight: 500, marginBottom: '4px' }}>Error loading sessions</p>
        <p style={{ fontSize: '14px' }}>{error.message}</p>
      </div>
    );
  }

  return (
    <div>
      <div style={{ display: 'flex', gap: '8px', marginBottom: '16px' }}>
        <FilterButton
          active={filter === 'all'}
          onClick={() => setFilter('all')}
          label={`All (${sessions.length})`}
        />
        <FilterButton
          active={filter === 'active'}
          onClick={() => setFilter('active')}
          label={`Active (${activeCount})`}
        />
        <FilterButton
          active={filter === 'stopped'}
          onClick={() => setFilter('stopped')}
          label="History"
        />
      </div>

      {filteredSessions.length === 0 ? (
        <div style={{ padding: '20px', textAlign: 'center', color: '#9ca3af' }}>
          {filter === 'active' ? 'No active sessions' : 'No sessions found'}
        </div>
      ) : (
        filteredSessions.map((session) => (
          <SessionCard
            key={session.session_id}
            session={session}
            selected={session.session_id === selectedId}
            onSelect={onSelect}
            onStop={onStop}
          />
        ))
      )}
    </div>
  );
}

function FilterButton({
  active,
  onClick,
  label,
}: {
  active: boolean;
  onClick: () => void;
  label: string;
}) {
  return (
    <button
      onClick={onClick}
      style={{
        padding: '6px 12px',
        backgroundColor: active ? '#3b82f6' : '#f3f4f6',
        color: active ? '#fff' : '#374151',
        border: 'none',
        borderRadius: '4px',
        fontSize: '13px',
        fontWeight: 500,
        cursor: 'pointer',
        transition: 'all 0.15s ease',
      }}
    >
      {label}
    </button>
  );
}
