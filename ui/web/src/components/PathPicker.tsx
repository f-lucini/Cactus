/**
 * A small file dialog over GET /api/fs/list: browse the host to pick a
 * directory (the workspace) or a file (an inline policy).
 */

import { useEffect, useState } from 'react';
import * as api from '../api';
import type { DirListing } from '../types';
import { Button, Modal, s, colors } from '../ui';

export function PathPicker({
  title,
  mode,
  initialPath,
  onPick,
  onClose,
}: {
  title: string;
  mode: 'dir' | 'file';
  initialPath?: string;
  onPick: (path: string) => void;
  onClose: () => void;
}) {
  const [listing, setListing] = useState<DirListing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [typed, setTyped] = useState(initialPath || '');

  const load = async (path?: string) => {
    try {
      const data = await api.listDirectory(path, mode === 'file');
      setListing(data);
      setTyped(data.path);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Cannot list directory');
    }
  };

  useEffect(() => {
    load(initialPath || undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <Modal title={title} onClose={onClose}>
      <form
        style={{ ...s.row, marginBottom: 8 }}
        onSubmit={(e) => {
          e.preventDefault();
          load(typed);
        }}
      >
        <input style={{ ...s.input, ...s.mono }} value={typed} onChange={(e) => setTyped(e.target.value)} aria-label="Path" />
        <Button small onClick={() => load(typed)}>Go</Button>
        <Button small onClick={() => listing?.parent && load(listing.parent)} disabled={!listing?.parent}>Up</Button>
      </form>
      {error && <div style={s.error}>{error}</div>}
      <div style={{ flex: 1, overflow: 'auto', border: `1px solid ${colors.border}`, borderRadius: 6, minHeight: 240, maxHeight: 400 }}>
        {listing?.entries.length === 0 && <div style={s.empty}>Empty directory</div>}
        {listing?.entries.map((entry) => (
          <div
            key={entry.path}
            onClick={() => (entry.type === 'dir' ? load(entry.path) : onPick(entry.path))}
            onDoubleClick={() => entry.type === 'dir' && mode === 'dir' && onPick(entry.path)}
            style={{ padding: '6px 10px', cursor: 'pointer', borderBottom: `1px solid ${colors.bg}`, fontSize: 13, display: 'flex', gap: 8 }}
          >
            <span>{entry.type === 'dir' ? '📁' : '📄'}</span>
            <span>{entry.name}</span>
          </div>
        ))}
      </div>
      <div style={{ ...s.row, justifyContent: 'space-between', marginTop: 12 }}>
        <span style={{ ...s.muted, ...s.mono }}>{listing?.path}</span>
        <div style={s.row}>
          <Button onClick={onClose}>Cancel</Button>
          {mode === 'dir' && (
            <Button kind="primary" onClick={() => listing && onPick(listing.path)} disabled={!listing}>
              Select this directory
            </Button>
          )}
        </div>
      </div>
    </Modal>
  );
}

/** A text input with a Browse button that opens the picker. */
export function PathInput({
  id,
  value,
  onChange,
  mode,
  placeholder,
  title,
  list,
  disabled,
}: {
  /** The id its label points at. */
  id?: string;
  value: string;
  onChange: (v: string) => void;
  mode: 'dir' | 'file';
  placeholder?: string;
  title: string;
  list?: string;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const startAt = value.trim() ? (mode === 'file' ? value.trim().replace(/[\\/][^\\/]*$/, '') : value.trim()) : undefined;
  return (
    <div style={s.row}>
      <input
        id={id}
        style={{ ...s.input, ...s.mono, ...(disabled ? { opacity: 0.55, cursor: 'not-allowed' } : {}) }}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        list={list}
        disabled={disabled}
      />
      <Button small onClick={() => setOpen(true)} disabled={disabled}>Browse…</Button>
      {open && (
        <PathPicker
          title={title}
          mode={mode}
          initialPath={startAt}
          onPick={(p) => {
            onChange(p);
            setOpen(false);
          }}
          onClose={() => setOpen(false)}
        />
      )}
    </div>
  );
}
