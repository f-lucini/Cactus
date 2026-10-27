/**
 * Updates: the version running, the newer releases with their highlights and
 * a link to their notes on GitHub, and how to install one.
 *
 * Reached from the update banner and the version under the sidebar. The page
 * installs nothing: `./install.sh --update` does, in a terminal, after checking the
 * release's signature and asking. Everything shown comes from the server,
 * which reduced GitHub's answer to plain text and built the links itself.
 */

import { useEffect, useState } from 'react';
import * as api from '../api';
import type { UpdateStatus } from '../types';
import { Button, PageHeader, colors, formatDate, s } from '../ui';

export function UpdatesPage() {
  const [info, setInfo] = useState<UpdateStatus | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.getUpdates().then(setInfo).catch((e: Error) => setError(e.message));
  }, []);

  const checkNow = async () => {
    setChecking(true);
    setError(null);
    try {
      setInfo(await api.checkUpdates());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setChecking(false);
    }
  };

  return (
    <div>
      <PageHeader title="Updates" subtitle="New releases, and how to install them when you choose.">
        <Button onClick={() => void checkNow()} disabled={checking}>{checking ? 'Checking…' : 'Check now'}</Button>
      </PageHeader>

      {error && <div style={s.error}>{error}</div>}
      {info && (
        <>
          <div style={{ ...s.card, marginBottom: 16 }}>
            <div style={{ ...s.row, flexWrap: 'wrap', gap: 24 }}>
              <div><div style={s.muted}>Installed</div><strong style={s.mono}>{info.current}</strong></div>
              <div><div style={s.muted}>Latest</div><strong style={s.mono}>{info.latest}</strong></div>
              <div>
                <div style={s.muted}>Last checked</div>
                <span>{info.checked ? formatDate(info.checked) : 'never'}</span>
              </div>
            </div>
            {info.error && <div style={{ ...s.muted, marginTop: 10, color: colors.warning }}>{info.error}</div>}
            {!info.repository && (
              <div style={{ ...s.muted, marginTop: 10 }}>
                No release channel: this installation is not a clone of the GitHub repository.
              </div>
            )}
            {info.repository && !info.enabled && (
              <div style={{ ...s.muted, marginTop: 10 }}>
                The daily check is off (Settings › Advanced, update_check): only <em>Check now</em> asks GitHub.
              </div>
            )}
          </div>

          {info.newer.length === 0 && info.checked && !info.error && (
            <div style={s.empty}>You have the latest release.</div>
          )}

          {info.newer.map((release) => (
            <div key={release.tag} style={{ ...s.card, marginBottom: 12, borderLeft: `4px solid ${release.security ? colors.danger : colors.primary}` }}>
              <div style={{ ...s.row, justifyContent: 'space-between', flexWrap: 'wrap' }}>
                <div style={s.row}>
                  <strong>{release.name}</strong>
                  {release.security && <span style={{ ...s.badge, color: colors.danger }}>security fix</span>}
                </div>
                <span style={s.muted}>{release.date ? formatDate(release.date) : ''}</span>
              </div>
              {release.highlights.length > 0 && (
                <ul style={{ margin: '8px 0 0 18px', padding: 0 }}>
                  {release.highlights.map((line, i) => <li key={i} style={{ marginBottom: 4 }}>{line}</li>)}
                </ul>
              )}
              <a href={release.url} target="_blank" rel="noopener noreferrer" style={{ display: 'inline-block', marginTop: 8, color: colors.primary }}>
                Release notes on GitHub →
              </a>
            </div>
          ))}

          {info.newer.length > 0 && (
            <div style={{ ...s.card, marginTop: 16 }}>
              <strong>Installing it</strong>
              {info.checkout ? (
                <>
                  <p style={{ ...s.muted, margin: '6px 0' }}>
                    Stop your sessions, then run in a terminal:
                  </p>
                  <pre style={s.pre}>./install.sh --update</pre>
                  <p style={{ ...s.muted, margin: '6px 0' }}>
                    It checks the release's signature against the signers of the version you have, shows what changes
                    and asks before installing anything. Then restart the Web UI: <code>cactus-ui --stop &amp;&amp; cactus-ui</code>.
                  </p>
                </>
              ) : (
                <p style={{ ...s.muted, margin: '6px 0' }}>Update Cactus the way you installed it.</p>
              )}
              <a href="#/docs/updating" style={{ color: colors.primary }}>Guide: Updating →</a>
            </div>
          )}
        </>
      )}
    </div>
  );
}
