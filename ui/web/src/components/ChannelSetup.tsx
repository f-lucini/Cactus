/**
 * Pairing Telegram, setting up the authenticator app, the companion's page and
 * its pairing, from Settings: what `cactus channel setup [--totp]` and `cactus
 * channel companion [--page]` do on a terminal. The bot's token is sent once
 * and never shown again; the authenticator's key is shown once and kept only
 * when a code from the app matches it; the companion's code holds the key that
 * makes a sign-in request valid, so it is shown on this screen only, to be
 * scanned.
 */

import { useState } from 'react';

import * as api from '../api';
import { Button, colors, s } from '../ui';

export function ChannelSetup({ paired, authenticator, companion, companionPaired, sessionBots }: {
  paired: boolean;
  authenticator: boolean;
  /** channel.companion as it stands (unsaved changes included): the address of the companion's page. */
  companion: string | null;
  companionPaired: boolean;
  /** The session bots made so far (one per remote session running at once). */
  sessionBots: string[];
}) {
  const [isPaired, setPaired] = useState(paired);
  const [hasAuthenticator, setAuthenticator] = useState(authenticator);
  const [hasCompanion, setCompanion] = useState(companionPaired);
  const [secret, setSecret] = useState('');
  const [pairing, setPairing] = useState<api.PairingStarted | null>(null);
  const [seed, setSeed] = useState<api.AuthenticatorStarted | null>(null);
  const [code, setCode] = useState('');
  const [companionCode, setCompanionCode] = useState<api.CompanionPairing | null>(null);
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
    const started = await api.startPairing(secret);
    setSecret('');
    setPairing(started);
    const done = await api.waitForPairing();
    setPairing(null);
    setPaired(true);
    setNote(`Paired with ${done.username}. Choose Telegram in channel.type, and save.`);
  });

  const showCompanion = (newKey: boolean) => run(async () => {
    setCompanionCode(await api.pairCompanion(newKey));
    setCompanion(true);
  });

  const getPage = () => run(async () => {
    const page = await api.companionPage();
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([page.html], { type: 'text/html' }));
    link.download = 'index.html';
    link.click();
    URL.revokeObjectURL(link.href);
    setNote((page.sent ? 'Downloaded, and sent to your cactus chat. ' : 'Downloaded. ')
      + "In Telegram, open @BotFather's Mini App: make a bot for the page (its token is not needed), open it, "
      + 'Serverless: turn it on, Mini App Files: upload index.html. Set the address it shows as channel.companion, '
      + 'save, then Pair the companion.');
  });

  return (
    <div style={{ ...s.card, padding: '12px 14px', marginBottom: 12 }}>
      <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 6 }}>Telegram</div>
      <div style={{ ...s.row, flexWrap: 'wrap', marginBottom: 6 }}>
        <span style={{ fontSize: 13 }}>{isPaired ? 'Paired.' : 'Not paired yet.'}</span>
        {!pairing && (
          <>
            <input type="password" aria-label="Bot token" autoComplete="off" style={{ ...s.input, maxWidth: 320 }}
              placeholder={isPaired ? 'Bot token (empty: the one kept)' : 'Bot token, from @BotFather'}
              value={secret} onChange={(e) => setSecret(e.target.value)} />
            <Button kind="outline" small disabled={busy} onClick={pair}>{isPaired ? 'Pair again' : 'Pair'}</Button>
            {isPaired && <Button kind="link" small disabled={busy}
              onClick={() => run(async () => { await api.sendTestMessage(); setNote('Test message sent.'); })}>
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
          {seed.qr_svg ? (
            <img alt="QR code of the authenticator key" style={{ width: 180, height: 180, background: '#fff', padding: 6, marginTop: 6 }}
              src={`data:image/svg+xml;utf8,${encodeURIComponent(seed.qr_svg)}`} />
          ) : (
            <div style={s.hint}>
              To scan it as a QR code instead, install qrencode on this computer (<code>apt install qrencode</code>,
              {' '}<code>brew install qrencode</code>) and choose <b>Cancel</b>, then <b>Set it up</b> again.
            </div>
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
                setNote('Authenticator saved: high-risk requests now need a code from it (channel.totp).');
              })}>Check and save</Button>
            <Button kind="link" small disabled={busy} onClick={() => setSeed(null)}>Cancel</Button>
          </div>
        </div>
      )}
      <div style={{ ...s.row, flexWrap: 'wrap', marginTop: 8 }}>
        <span style={{ fontSize: 13 }}>
          {hasCompanion ? 'Companion paired.' : 'No companion yet'}{companion ? '' : ' (host its page, then set channel.companion)'}
        </span>
        {isPaired && <Button kind="link" small disabled={busy} onClick={getPage}>Get its page</Button>}
        {!companionCode && isPaired && companion && (
          <>
            <Button kind="outline" small disabled={busy} onClick={() => showCompanion(false)}>
              {hasCompanion ? 'Show its code' : 'Pair the companion'}
            </Button>
            {hasCompanion && <Button kind="link" small disabled={busy} onClick={() => showCompanion(true)}>New key</Button>}
          </>
        )}
      </div>
      {companionCode && (
        <div style={{ marginTop: 8 }}>
          <div style={s.hint}>
            In Telegram, in your cactus chat (@{companionCode.bot}), tap <b>Pair</b> (or <b>Companion</b> in the
            chat&apos;s menu), then <b>Pair: scan the code</b>, and scan this one. It then shows
            {' '}<b>{companionCode.fingerprint}</b>: the same as here.
            {companionCode.created ? ' A new key: a companion paired before has to scan it again.' : ''}
            {' '}Keep it to yourself: it makes a sign-in request valid.
          </div>
          <img alt="QR code that pairs the companion" style={{ width: 240, height: 240, background: '#fff', padding: 6, marginTop: 6 }}
            src={`data:image/svg+xml;utf8,${encodeURIComponent(companionCode.qr_svg)}`} />
          <div style={s.hint}>
            Portals: {companionCode.portals.join(', ')}.
          </div>
          <Button kind="link" small onClick={() => setCompanionCode(null)}>Hide it</Button>
        </div>
      )}
      <div style={s.hint}>
        {sessionBots.length
          ? `Session bots: ${sessionBots.map((b) => `@${b}`).join(', ')}. A remote session gets one of its own.`
          : 'Remote sessions each get a bot of their own, made by your cactus bot (its Bot Management Mode on) the '
            + 'first time one is needed: you confirm it in Telegram.'}
      </div>
      {note && <div style={{ ...s.hint, color: colors.success }}>{note}</div>}
      {error && <div style={{ ...s.hint, color: colors.danger }}>{error}</div>}
    </div>
  );
}
