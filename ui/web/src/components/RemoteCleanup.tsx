/**
 * Clean up: what cactus keeps for remote sessions in the remote account
 * (src/remote.py, `leftovers`), and removing what no session needs, from
 * Settings › Remote and the Remote group in Sessions. The list comes first,
 * with what each thing costs and why something stays: an instance whose work
 * is not brought back, or one this computer did not start, is never removed,
 * nor the disk key while a disk uses it.
 */

import { useState } from 'react';

import * as api from '../api';
import { Button, Modal, colors, s } from '../ui';

export function RemoteCleanup({ label = 'Clean up…', kind = 'outline' }: { label?: string; kind?: 'outline' | 'link' }) {
  const [open, setOpen] = useState(false);
  const [found, setFound] = useState<Awaited<ReturnType<typeof api.getRemoteLeftovers>> | null>(null);
  const [done, setDone] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const look = async () => {
    setOpen(true);
    setFound(null);
    setDone(null);
    setError(null);
    setBusy(true);
    try {
      setFound(await api.getRemoteLeftovers());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    setBusy(true);
    setError(null);
    try {
      const result = await api.cleanUpRemote();
      setDone(result.done);
      setFound(found && { ...found, items: result.kept });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const removable = found?.items.filter((i) => i.removable) ?? [];
  return (
    <>
      <Button kind={kind} small onClick={look}>{label}</Button>
      {open && (
        <Modal title="What cactus keeps for remote sessions" onClose={() => setOpen(false)} width={640}>
          {found && <p style={{ ...s.muted, marginBottom: 8 }}>Profile <code style={s.mono}>{found.profile}</code>, {found.region}.</p>}
          {busy && !found && <p style={s.hint}>Looking…</p>}
          {found && found.items.length === 0 && <p style={{ fontSize: 14 }}>Nothing: no resource of cactus's is left there.</p>}
          {found && found.items.length > 0 && (
            <ul style={{ fontSize: 13.5, paddingLeft: 18, margin: '0 0 12px' }}>
              {found.items.map((item) => (
                <li key={`${item.kind}-${item.id}`} style={{ marginBottom: 4 }}>
                  <code style={s.mono}>{item.id}</code>: {item.detail} · <span style={{ color: item.cost ? colors.warning : colors.muted }}>{item.cost || 'free'}</span>
                  {!item.removable && <div style={s.hint}>Stays: {item.why_kept}.</div>}
                </li>
              ))}
            </ul>
          )}
          {done && done.length > 0 && <pre style={{ ...s.pre, fontSize: 11.5 }}>{done.join('\n')}</pre>}
          {error && <div style={{ ...s.hint, color: colors.danger }}>{error}</div>}
          <p style={{ ...s.hint, marginBottom: 12 }}>
            The endpoint and the security groups cost nothing and save minutes at the next start; the disk key costs
            about 1 USD a month and is scheduled for deletion (7 days), a new one being made at the next start.
          </p>
          <div style={{ ...s.row, justifyContent: 'flex-end' }}>
            <Button onClick={() => setOpen(false)}>Close</Button>
            <Button kind="danger" disabled={busy || removable.length === 0} onClick={remove}>
              {busy && found ? 'Removing…' : removable.length ? `Remove what can go (${removable.length})` : 'Nothing can go now'}
            </Button>
          </div>
        </Modal>
      )}
    </>
  );
}
