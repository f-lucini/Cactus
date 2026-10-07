/**
 * Pairing the phone and setting up the authenticator app, from Settings: what
 * `cactus channel setup [--totp]` does on a terminal. The service's secret is
 * sent once and never shown again; the authenticator's key is shown once and
 * kept only when a code from the app matches it.
 */

import { useState } from 'react';

import * as api from '../api';
import { Button, colors, s } from '../ui';

export function ChannelSetup({ type, services, paired, authenticator }: {
  /** channel.type as it stands (unsaved changes included), or null: the service is chosen here then. */
  type: string | null;
  services: { value: string; label: string }[];
  paired: boolean;
  authenticator: boolean;
}) {
  const [chosen, setChosen] = useState(services[0]?.value || 'telegram');
  const service = type || chosen;
  const [isPaired, setPaired] = useState(paired);
  const [hasAuthenticator, setAuthenticator] = useState(authenticator);
  const [secret, setSecret] = useState('');
  const [pairing, setPairing] = useState<api.PairingStarted | null>(null);
  const [seed, setSeed] = useState<api.AuthenticatorStarted | null>(null);
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const run = async (what: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      await what();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const pair = () => run(async () => {
    const started = await api.startPairing(secret, service);
    setSecret('');
    setPairing(started);
    const done = await api.waitForPairing(service);
    setPairing(null);
    setPaired(true);
    setNote(`Paired with ${done.username} on ${done.title}.${type ? '' : ` Choose ${done.title} in channel.type, and save.`}`);
  });

  return (
    <div style={{ ...s.card, padding: '12px 14px', marginBottom: 12 }}>
      <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 6 }}>Phone</div>
      {!type && (
        <div style={{ ...s.row, marginBottom: 6 }}>
          <span style={{ fontSize: 13 }}>Service:</span>
          <select aria-label="Messaging service" style={{ ...s.input, maxWidth: 180 }} value={chosen} onChange={(e) => setChosen(e.target.value)}>
            {services.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </div>
      )}
      <div style={{ ...s.row, flexWrap: 'wrap', marginBottom: 6 }}>
        <span style={{ fontSize: 13 }}>{isPaired ? 'Paired.' : 'Not paired yet.'}</span>
        {!pairing && (
          <>
            <input type="password" aria-label="Bot token" autoComplete="off" style={{ ...s.input, maxWidth: 320 }}
              placeholder={isPaired ? 'Bot token (empty: the one kept)' : service === 'slack' ? 'Bot token (xoxb-…)' : 'Bot token, from @BotFather'}
              value={secret} onChange={(e) => setSecret(e.target.value)} />
            <Button kind="outline" small disabled={busy} onClick={pair}>{isPaired ? 'Pair again' : 'Pair'}</Button>
            {isPaired && <Button kind="link" small disabled={busy}
              onClick={() => run(async () => { const r = await api.sendTestMessage(service); setNote(`Test message sent on ${r.sent}.`); })}>
              Send a test message</Button>}
          </>
        )}
      </div>
      {pairing && (
        <div style={{ ...s.hint, marginTop: 0 }}>
          {pairing.instructions} Waiting up to 3 minutes…
        </div>
      )}
      <div style={{ ...s.row, flexWrap: 'wrap', marginTop: 8 }}>
        <span style={{ fontSize: 13 }}>{hasAuthenticator ? 'Authenticator app set up.' : 'No authenticator app yet.'}</span>
        {!seed && (
          <Button kind="outline" small disabled={busy}
            onClick={() => run(async () => { setSeed(await api.startAuthenticator()); setCode(''); })}>
            {hasAuthenticator ? 'Replace it' : 'Set it up'}
          </Button>
        )}
      </div>
      {seed && (
        <div style={{ marginTop: 8 }}>
          <div style={s.hint}>
            In your authenticator app (Microsoft Authenticator, Google Authenticator, 1Password…), add an account
            {seed.qr_svg ? ' by scanning this code, or' : ''} with this key, then type the code it shows.
          </div>
          {seed.qr_svg && (
            <img alt="QR code of the authenticator key" style={{ width: 180, height: 180, background: '#fff', padding: 6, marginTop: 6 }}
              src={`data:image/svg+xml;utf8,${encodeURIComponent(seed.qr_svg)}`} />
          )}
          <div style={{ ...s.mono, fontSize: 15, letterSpacing: 1, margin: '6px 0' }}>{seed.key}</div>
          <div style={s.row}>
            <input aria-label="Code from the app" inputMode="numeric" autoComplete="one-time-code" maxLength={6}
              style={{ ...s.input, maxWidth: 120 }} placeholder="123456" value={code} onChange={(e) => setCode(e.target.value)} />
            <Button kind="primary" small disabled={busy || code.trim().length !== 6}
              onClick={() => run(async () => {
                await api.verifyAuthenticator(code);
                setSeed(null);
                setAuthenticator(true);
                setNote('Authenticator saved. Turn it on with channel.totp.');
              })}>Check and save</Button>
            <Button kind="link" small disabled={busy} onClick={() => setSeed(null)}>Cancel</Button>
          </div>
        </div>
      )}
      {note && <div style={{ ...s.hint, color: colors.success }}>{note}</div>}
      {error && <div style={{ ...s.hint, color: colors.danger }}>{error}</div>}
    </div>
  );
}
