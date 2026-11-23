/**
 * Asked before a session leaves a list (Recent, the remote sessions, Analysis): what goes with it. By
 * default nothing is deleted: the session is listed no more, and its records (the journal, the report,
 * the requests' log) stay on this computer, the audit trail of what the agent did. Taking it out of
 * Analysis too is a tick; deleting those records from disk is another, off until ticked, and implies the
 * first. CloudTrail keeps the AWS calls whatever is chosen here.
 */

import { useState } from 'react';
import type { Removal } from '../api';
import { Button, Modal, colors, s } from '../ui';

export function RemoveDialog({ title, intro, offerAnalysis, onConfirm, onClose }: {
  title: string;
  intro: React.ReactNode;
  /** The list is not Analysis: whether it leaves Analysis too is asked (else it does, being the list). */
  offerAnalysis: boolean;
  onConfirm: (removal: Removal) => Promise<void>;
  onClose: () => void;
}) {
  const [analysis, setAnalysis] = useState(!offerAnalysis);
  const [remove, setRemove] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      await onConfirm({ analysis: analysis || remove, delete: remove });
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };

  return (
    <Modal title={title} onClose={onClose} width={540}>
      <div style={{ fontSize: 14, marginBottom: 12 }}>{intro}</div>
      {offerAnalysis && (
        <label style={styles.check}>
          <input type="checkbox" checked={analysis || remove} disabled={remove} onChange={(e) => setAnalysis(e.target.checked)} />
          <span>Remove from Analysis too <span style={s.muted}>(its records stay on this computer)</span></span>
        </label>
      )}
      <label style={styles.check}>
        <input type="checkbox" checked={remove} onChange={(e) => setRemove(e.target.checked)} />
        <span>Also delete its analysis, logs and journal from disk</span>
      </label>
      {remove && (
        <div style={{ ...s.hint, color: colors.warning, margin: '4px 0 0 24px' }}>
          It cannot be undone: the record of what the agent asked and did is gone. CloudTrail keeps the AWS calls.
        </div>
      )}
      {error && <div style={{ ...s.error, marginTop: 12 }}>{error}</div>}
      <div style={{ ...s.row, justifyContent: 'flex-end', marginTop: 16 }}>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button kind={remove ? 'danger' : 'primary'} onClick={() => void confirm()} disabled={busy}>
          {busy ? 'Removing…' : remove ? 'Remove and delete' : 'Remove'}
        </Button>
      </div>
    </Modal>
  );
}

const styles: Record<string, React.CSSProperties> = {
  check: { display: 'flex', alignItems: 'flex-start', gap: 8, fontSize: 13.5, cursor: 'pointer', marginTop: 8 },
};
