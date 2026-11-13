/**
 * The start panels closed before their session started (drafts.ts), at the
 * bottom of the window on every page: Reopen shows the panel again with all
 * it held, Discard forgets it.
 */

import { discardDraft, reopenDraft, useDockedDrafts } from '../drafts';
import { Button, baseName, colors } from '../ui';

export function DraftDock() {
  const drafts = useDockedDrafts();
  if (drafts.length === 0) return null;
  return (
    <div role="region" aria-label="Unfinished starts" style={styles.dock}>
      {drafts.map((d) => {
        const where = d.kind === 'remote' ? 'remote' : 'local';
        const name = baseName(d.initial.workspace || '') || 'no workspace yet';
        return (
          <div key={d.kind} style={styles.item}>
            <span aria-hidden style={{ fontSize: 15 }}>📝</span>
            <span style={{ minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              <b>New {where} session</b> <span style={{ color: colors.muted }}>· {name}</span>
            </span>
            <Button kind="primary" small onClick={() => reopenDraft(d.kind)}>Reopen</Button>
            <Button kind="link" small onClick={() => discardDraft(d.kind)} title="Forget what this start held">Discard</Button>
          </div>
        );
      })}
    </div>
  );
}

const styles = {
  dock: {
    position: 'fixed' as const, right: 20, bottom: 16, zIndex: 50, display: 'flex', flexDirection: 'column' as const, gap: 8,
    maxWidth: 'calc(100vw - 40px)',
  },
  item: {
    display: 'flex', alignItems: 'center', gap: 10, padding: '8px 12px', borderRadius: 12, fontSize: 13,
    backgroundColor: colors.surfaceRaised, border: `1px solid ${colors.borderStrong}`, boxShadow: colors.shadow, maxWidth: 460,
  },
};
