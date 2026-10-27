/**
 * A newer Cactus release, at the top of every page until it is installed or
 * dismissed (a newer one brings it back).
 *
 * It reads what the server's last check found (once a day, in the
 * background, with update_check on): opening the page never waits for
 * GitHub. "What's new" opens the Updates page; installing stays the user's
 * step, in a terminal (`./install.sh --update`), where the release is verified first.
 */

import { useCallback, useEffect, useState } from 'react';
import * as api from '../api';
import type { UpdateStatus } from '../types';
import { Button, colors, s } from '../ui';

// The server asks GitHub at most once a day; this only picks up its answer.
const POLL_MS = 60 * 60_000;

export function UpdateBanner() {
  const [info, setInfo] = useState<UpdateStatus | null>(null);

  const load = useCallback(async () => {
    try {
      setInfo(await api.getUpdates());
    } catch {
      // A convenience: an older server, or no network, shows nothing.
    }
  }, []);

  useEffect(() => {
    void load();
    const interval = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(interval);
  }, [load]);

  if (!info || !info.enabled || info.newer.length === 0 || info.dismissed) return null;
  const latest = info.newer[0];
  const accent = info.security ? colors.danger : colors.primary;

  const dismiss = async () => {
    try {
      setInfo(await api.dismissUpdate(latest.version));
    } catch {
      setInfo(null);
    }
  };

  return (
    <div data-testid="update-banner" style={{ ...s.card, borderLeft: `4px solid ${accent}`, marginBottom: 16 }}>
      <div style={{ ...s.row, justifyContent: 'space-between', flexWrap: 'wrap' }}>
        <div style={{ minWidth: 0 }}>
          <strong style={{ color: accent }}>
            Cactus {latest.version} {info.security ? 'fixes a security issue' : 'is available'}
          </strong>
          <div style={s.muted}>
            You have {info.current}.{latest.highlights[0] ? ` New: ${latest.highlights[0]}` : ''}
          </div>
        </div>
        <div style={s.row}>
          <Button kind="primary" small onClick={() => { window.location.hash = '#/updates'; }}>What's new</Button>
          <Button small onClick={() => void dismiss()}>Dismiss</Button>
        </div>
      </div>
    </div>
  );
}
