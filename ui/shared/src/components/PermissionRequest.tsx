/**
 * Permission request display and response component.
 */

import React, { useState } from 'react';
import type { PermissionRequestInfo, PermissionStatement } from '../types';

export interface PermissionRequestProps {
  request: PermissionRequestInfo;
  onRespond: (action: 'approve' | 'deny' | 'always', editedStatements?: PermissionStatement[]) => void;
  loading?: boolean;
  accountId?: string;
}

export function PermissionRequest({
  request,
  onRespond,
  loading,
  accountId,
}: PermissionRequestProps) {
  const [showStatements, setShowStatements] = useState(true);

  const formatActions = (actions: string | string[]) => {
    const list = Array.isArray(actions) ? actions : [actions];
    return list.join(', ');
  };

  const formatResources = (resources: string | string[]) => {
    const list = Array.isArray(resources) ? resources : [resources];
    if (list.length <= 2) return list.join(', ');
    return `${list.slice(0, 2).join(', ')} +${list.length - 2} more`;
  };

  return (
    <div
      style={{
        border: '2px solid #fbbf24',
        borderRadius: '8px',
        backgroundColor: '#fffbeb',
        padding: '16px',
        marginBottom: '16px',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: '12px' }}>
        <span style={{ fontSize: '24px' }}>⚠️</span>
        <div style={{ flex: 1 }}>
          <h3 style={{ margin: '0 0 8px 0', fontSize: '16px', fontWeight: 600 }}>
            Permission Request #{request.id}
          </h3>
          <p style={{ margin: '0 0 12px 0', fontSize: '14px', color: '#374151' }}>
            Profile: <strong>{request.profile}</strong>
            {accountId && <span> (Account: {accountId})</span>}
          </p>
          
          <div style={{ marginBottom: '12px' }}>
            <h4 style={{ margin: '0 0 4px 0', fontSize: '14px', fontWeight: 500 }}>Reason</h4>
            <p style={{ margin: 0, fontSize: '14px', color: '#4b5563', whiteSpace: 'pre-wrap' }}>
              {request.reason}
            </p>
          </div>

          {request.expected_calls.length > 0 && (
            <div style={{ marginBottom: '12px' }}>
              <h4 style={{ margin: '0 0 4px 0', fontSize: '14px', fontWeight: 500 }}>Expected Calls</h4>
              <ul style={{ margin: 0, paddingLeft: '20px', fontSize: '13px', color: '#4b5563' }}>
                {request.expected_calls.map((call, i) => (
                  <li key={i}>{call}</li>
                ))}
              </ul>
            </div>
          )}

          <div style={{ marginBottom: '12px' }}>
            <button
              onClick={() => setShowStatements(!showStatements)}
              style={{
                background: 'none',
                border: 'none',
                color: '#2563eb',
                cursor: 'pointer',
                fontSize: '14px',
                padding: 0,
                display: 'flex',
                alignItems: 'center',
                gap: '4px',
              }}
            >
              {showStatements ? '▼' : '▶'} Statements ({request.statements.length})
            </button>
            
            {showStatements && (
              <div style={{ marginTop: '8px' }}>
                {request.statements.map((stmt, i) => (
                  <div
                    key={i}
                    style={{
                      backgroundColor: '#fff',
                      border: '1px solid #e5e7eb',
                      borderRadius: '4px',
                      padding: '8px',
                      marginBottom: '8px',
                      fontSize: '13px',
                    }}
                  >
                    <div style={{ marginBottom: '4px' }}>
                      <strong>Actions:</strong> {formatActions(stmt.Action)}
                    </div>
                    <div>
                      <strong>Resources:</strong> {formatResources(stmt.Resource)}
                    </div>
                    {stmt.Condition && (
                      <div style={{ marginTop: '4px', color: '#6b7280' }}>
                        <strong>Condition:</strong> {JSON.stringify(stmt.Condition)}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          {request.warnings.length > 0 && (
            <div
              style={{
                backgroundColor: '#fef2f2',
                border: '1px solid #fecaca',
                borderRadius: '4px',
                padding: '8px',
                marginBottom: '12px',
              }}
            >
              <h4 style={{ margin: '0 0 4px 0', fontSize: '14px', fontWeight: 500, color: '#dc2626' }}>
                ⚠ Warnings
              </h4>
              <ul style={{ margin: 0, paddingLeft: '20px', fontSize: '13px', color: '#991b1b' }}>
                {request.warnings.map((warning, i) => (
                  <li key={i}>{warning}</li>
                ))}
              </ul>
            </div>
          )}

          <div style={{ display: 'flex', gap: '8px', marginTop: '16px' }}>
            <button
              onClick={() => onRespond('approve')}
              disabled={loading}
              style={{
                padding: '8px 16px',
                backgroundColor: '#22c55e',
                color: '#fff',
                border: 'none',
                borderRadius: '4px',
                fontSize: '14px',
                fontWeight: 500,
                cursor: loading ? 'not-allowed' : 'pointer',
                opacity: loading ? 0.6 : 1,
              }}
            >
              Approve (this session)
            </button>
            <button
              onClick={() => onRespond('always')}
              disabled={loading}
              style={{
                padding: '8px 16px',
                backgroundColor: '#3b82f6',
                color: '#fff',
                border: 'none',
                borderRadius: '4px',
                fontSize: '14px',
                fontWeight: 500,
                cursor: loading ? 'not-allowed' : 'pointer',
                opacity: loading ? 0.6 : 1,
              }}
            >
              Always (this workspace)
            </button>
            <button
              onClick={() => onRespond('deny')}
              disabled={loading}
              style={{
                padding: '8px 16px',
                backgroundColor: '#ef4444',
                color: '#fff',
                border: 'none',
                borderRadius: '4px',
                fontSize: '14px',
                fontWeight: 500,
                cursor: loading ? 'not-allowed' : 'pointer',
                opacity: loading ? 0.6 : 1,
              }}
            >
              Deny
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
