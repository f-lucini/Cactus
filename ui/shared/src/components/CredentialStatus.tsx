/**
 * Credential status indicator.
 */

import React from 'react';
import type { CredentialInfo, CredentialStatus as CredentialStatusType } from '../types';

export interface CredentialStatusProps {
  credentials: Record<string, CredentialInfo>;
}

const statusConfig: Record<CredentialStatusType, { color: string; bg: string; label: string }> = {
  active: { color: '#22c55e', bg: '#dcfce7', label: 'Active' },
  expiring_soon: { color: '#f59e0b', bg: '#fef3c7', label: 'Expiring Soon' },
  expired: { color: '#ef4444', bg: '#fee2e2', label: 'Expired' },
  error: { color: '#ef4444', bg: '#fee2e2', label: 'Error' },
};

export function CredentialStatus({ credentials }: CredentialStatusProps) {
  const entries = Object.entries(credentials);

  if (entries.length === 0) {
    return (
      <div style={{ fontSize: '14px', color: '#6b7280' }}>
        No credential information available
      </div>
    );
  }

  return (
    <div>
      {entries.map(([profile, info]) => {
        const config = statusConfig[info.status] || statusConfig.error;
        const remaining = info.expires_in_seconds;

        return (
          <div
            key={profile}
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              padding: '8px 12px',
              backgroundColor: config.bg,
              borderRadius: '6px',
              marginBottom: '8px',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span
                style={{
                  width: '8px',
                  height: '8px',
                  borderRadius: '50%',
                  backgroundColor: config.color,
                }}
              />
              <span style={{ fontWeight: 500, fontSize: '14px' }}>{profile}</span>
            </div>
            <div style={{ fontSize: '13px', color: '#4b5563' }}>
              {info.error ? (
                <span style={{ color: '#dc2626' }}>{info.error}</span>
              ) : remaining !== undefined ? (
                <span>
                  {config.label} • {formatDuration(remaining)} remaining
                </span>
              ) : (
                <span>{config.label}</span>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function formatDuration(seconds: number): string {
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
  const hours = Math.floor(seconds / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  return `${hours}h ${mins}m`;
}
