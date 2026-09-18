/**
 * Form to start a new session.
 */

import React, { useState } from 'react';
import type { StartSessionRequest } from '../types';

export interface StartSessionFormProps {
  availableProfiles?: Array<{ name: string; region?: string }>;
  onSubmit: (request: StartSessionRequest) => void;
  loading?: boolean;
  error?: Error | null;
}

export function StartSessionForm({
  availableProfiles = [],
  onSubmit,
  loading,
  error,
}: StartSessionFormProps) {
  const [workspace, setWorkspace] = useState('');
  const [selectedProfiles, setSelectedProfiles] = useState<string[]>([]);
  const [askAccess, setAskAccess] = useState(true);
  const [launchIde, setLaunchIde] = useState(true);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!workspace.trim()) return;

    onSubmit({
      workspace: workspace.trim(),
      profiles: selectedProfiles.length > 0 ? selectedProfiles : undefined,
      ask_access: askAccess,
      launch_ide: launchIde,
    });
  };

  const toggleProfile = (name: string) => {
    setSelectedProfiles((prev) =>
      prev.includes(name) ? prev.filter((p) => p !== name) : [...prev, name]
    );
  };

  return (
    <form onSubmit={handleSubmit}>
      <div style={{ marginBottom: '16px' }}>
        <label style={{ display: 'block', marginBottom: '4px', fontWeight: 500, fontSize: '14px' }}>
          Workspace Path
        </label>
        <input
          type="text"
          value={workspace}
          onChange={(e) => setWorkspace(e.target.value)}
          placeholder="/path/to/your/project"
          required
          style={{
            width: '100%',
            padding: '10px 12px',
            border: '1px solid #d1d5db',
            borderRadius: '6px',
            fontSize: '14px',
            boxSizing: 'border-box',
          }}
        />
        <p style={{ fontSize: '12px', color: '#6b7280', marginTop: '4px' }}>
          Absolute path to the workspace directory
        </p>
      </div>

      {availableProfiles.length > 0 && (
        <div style={{ marginBottom: '16px' }}>
          <label style={{ display: 'block', marginBottom: '8px', fontWeight: 500, fontSize: '14px' }}>
            AWS Profiles (optional)
          </label>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
            {availableProfiles.map((profile) => (
              <button
                key={profile.name}
                type="button"
                onClick={() => toggleProfile(profile.name)}
                style={{
                  padding: '6px 12px',
                  backgroundColor: selectedProfiles.includes(profile.name) ? '#3b82f6' : '#f3f4f6',
                  color: selectedProfiles.includes(profile.name) ? '#fff' : '#374151',
                  border: 'none',
                  borderRadius: '4px',
                  fontSize: '13px',
                  cursor: 'pointer',
                }}
              >
                {profile.name}
                {profile.region && <span style={{ opacity: 0.7 }}> ({profile.region})</span>}
              </button>
            ))}
          </div>
          <p style={{ fontSize: '12px', color: '#6b7280', marginTop: '4px' }}>
            Leave empty to use profiles from config
          </p>
        </div>
      )}

      <div style={{ marginBottom: '16px' }}>
        <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer' }}>
          <input
            type="checkbox"
            checked={askAccess}
            onChange={(e) => setAskAccess(e.target.checked)}
            style={{ width: '16px', height: '16px' }}
          />
          <span style={{ fontSize: '14px' }}>Enable permission requests (ask_access)</span>
        </label>
        <p style={{ fontSize: '12px', color: '#6b7280', marginLeft: '24px' }}>
          Allow Claude to request additional AWS permissions during the session
        </p>
      </div>

      <div style={{ marginBottom: '20px' }}>
        <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer' }}>
          <input
            type="checkbox"
            checked={launchIde}
            onChange={(e) => setLaunchIde(e.target.checked)}
            style={{ width: '16px', height: '16px' }}
          />
          <span style={{ fontSize: '14px' }}>Open VS Code in container</span>
        </label>
      </div>

      {error && (
        <div
          style={{
            backgroundColor: '#fef2f2',
            border: '1px solid #fecaca',
            borderRadius: '6px',
            padding: '12px',
            marginBottom: '16px',
            color: '#dc2626',
            fontSize: '14px',
          }}
        >
          {error.message}
        </div>
      )}

      <button
        type="submit"
        disabled={loading || !workspace.trim()}
        style={{
          width: '100%',
          padding: '12px',
          backgroundColor: '#3b82f6',
          color: '#fff',
          border: 'none',
          borderRadius: '6px',
          fontSize: '14px',
          fontWeight: 500,
          cursor: loading || !workspace.trim() ? 'not-allowed' : 'pointer',
          opacity: loading || !workspace.trim() ? 0.6 : 1,
        }}
      >
        {loading ? 'Starting...' : 'Start Session'}
      </button>
    </form>
  );
}
