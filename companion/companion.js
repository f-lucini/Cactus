/*
 * The cactus companion: a Telegram Mini App that signs in to AWS IAM Identity
 * Center the way `aws sso login` does (RegisterClient, authorization code with
 * PKCE, CreateToken) and seals the AWS CLI's token cache for one remote
 * session, which reads it from its own chat. src/companion.py is the other
 * side: the formats here and there are the same.
 *
 * - It opens only from the cactus bot's buttons, sent by the computer: the
 *   storage below is the cactus bot's, which no other bot's page can read.
 * - Pairing: a QR code on the computer's screen (scanned with Telegram's own
 *   scanner) gives the shared key and the portals. It is kept in Telegram's
 *   SecureStorage (the device's keychain) when there is one, else in its
 *   DeviceStorage; never in this page's localStorage, which any bot opening
 *   the same page would share.
 * - A request (the button's `r`, or pasted) is accepted only with a valid
 *   HMAC of that key: a request from anyone else opens nothing.
 * - The portal opened is the paired one, never one from a message; the
 *   verifier never leaves this page; the reply is sealed (AES-256-GCM) with
 *   the key derived for that session alone.
 *
 * Nothing is sent anywhere but to AWS (oidc.<region>.amazonaws.com).
 */
"use strict";

(() => {
  const VERSION = 2;
  const MAC_BYTES = 16;
  const REQUEST_LABEL = "cactus companion request v1";
  const SEAL_INFO = "cactus companion seal v1";
  const PAIR_PREFIX = "cactus-pair:";
  const REPLY_PREFIX = "cactus-signin:";
  const REDIRECT_URI = "http://127.0.0.1/oauth/callback";
  const FLOW_MINUTES = 15;
  const PAIRING_KEY = "cactus_pairing";
  const FLOW_KEY = "cactus_flow";

  const tg = window.Telegram && window.Telegram.WebApp;
  const enc = new TextEncoder();
  const $ = (id) => document.getElementById(id);

  // --- small helpers -------------------------------------------------------------------

  const b64u = (bytes) => btoa(String.fromCharCode(...new Uint8Array(bytes)))
    .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  const unb64u = (text) => {
    if (!/^[A-Za-z0-9_-]*$/.test(text)) throw new Error("not base64url");
    const bin = atob(text.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (text.length % 4)) % 4));
    return Uint8Array.from(bin, (c) => c.charCodeAt(0));
  };
  const concat = (...parts) => {
    const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
    let at = 0;
    for (const p of parts) { out.set(p, at); at += p.length; }
    return out;
  };
  const sameBytes = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
  const iso = (ms) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");

  function show(section) {
    for (const id of ["outside", "home", "pair", "request", "redirect", "reply"]) $(id).hidden = id !== section;
    $("error").hidden = true;
  }
  function fail(error) {
    $("error").textContent = String((error && error.message) || error);
    $("error").hidden = false;
  }
  const guard = (action) => async () => {
    try { await action(); } catch (e) { fail(e); }
  };

  // --- storage: the bot's SecureStorage (keychain), else its DeviceStorage; never localStorage ------

  function store() {
    const ok = (name) => tg && tg[name] && tg.isVersionAtLeast && tg.isVersionAtLeast("9.0");
    const wrap = (s) => ({
      get: (k) => new Promise((res, rej) => s.getItem(k, (err, v) => (err ? rej(new Error(String(err))) : res(v || null)))),
      set: (k, v) => new Promise((res, rej) => s.setItem(k, v, (err) => (err ? rej(new Error(String(err))) : res()))),
      remove: (k) => new Promise((res) => s.removeItem(k, () => res())),
    });
    if (ok("SecureStorage")) return wrap(tg.SecureStorage);
    if (ok("DeviceStorage")) return wrap(tg.DeviceStorage);
    const none = async () => { throw new Error("This Telegram keeps no data for Mini Apps: update Telegram."); };
    return { get: none, set: none, remove: none };
  }
  const storage = store();
  async function loadPairing() {
    const text = await storage.get(PAIRING_KEY);
    return text ? JSON.parse(text) : null;
  }

  // --- crypto, as companion.py does it ----------------------------------------------------

  async function hmac(key, data) {
    const k = await crypto.subtle.importKey("raw", key, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
    return new Uint8Array(await crypto.subtle.sign("HMAC", k, data));
  }
  async function fingerprint(key) {
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", concat(enc.encode(REQUEST_LABEL), key)));
    const hex = [...digest.slice(0, 8)].map((b) => b.toString(16).padStart(2, "0")).join("").toUpperCase();
    return hex.match(/.{4}/g).join(" ");
  }
  async function sessionKey(key, nonce) {
    const material = await crypto.subtle.importKey("raw", key, "HKDF", false, ["deriveKey"]);
    return crypto.subtle.deriveKey({ name: "HKDF", hash: "SHA-256", salt: nonce, info: enc.encode(SEAL_INFO) },
                                   material, { name: "AES-GCM", length: 256 }, false, ["encrypt"]);
  }
  async function deflate(bytes) {
    if (typeof CompressionStream === "undefined") return null;
    const stream = new Blob([bytes]).stream().pipeThrough(new CompressionStream("deflate-raw"));
    return new Uint8Array(await new Response(stream).arrayBuffer());
  }

  // --- pairing ----------------------------------------------------------------------------

  let scanned = null;

  function parsePairing(text) {
    if (!text.startsWith(PAIR_PREFIX)) throw new Error("This is not the code of cactus setup channel companion.");
    const data = JSON.parse(text.slice(PAIR_PREFIX.length));
    const key = unb64u(String(data.k || ""));
    const portals = Array.isArray(data.p) ? data.p : [];
    if (data.v !== VERSION || key.length !== 32 || !portals.length || portals.length > 32
        || !portals.every((p) => Array.isArray(p) && /^https:\/\/[^\s/]+\/[^\s]*$/.test(p[0]) && /^[a-z]{2}(-[a-z]+)+-\d$/.test(p[1]))) {
      throw new Error("This code could not be read: show it again on your computer.");
    }
    return { k: b64u(key), p: portals.map((p) => [String(p[0]), String(p[1])]) };
  }

  function scan() {
    if (!tg || !tg.showScanQrPopup) return fail("This Telegram has no QR scanner: update Telegram.");
    tg.showScanQrPopup({ text: "The code cactus shows on your computer" }, (text) => {
      try {
        scanned = parsePairing(text);
      } catch (e) {
        fail(e);
        return true;
      }
      fingerprint(unb64u(scanned.k)).then((fp) => {
        $("pair-fingerprint").textContent = fp;
        $("pair-detail").textContent = `Portals: ${scanned.p.map((p) => new URL(p[0]).host).join(", ")}.`;
        $("pair-phrase").value = "";
        show("pair");
      });
      return true; // closes the scanner
    });
  }

  async function savePairing() {
    const phrase = $("pair-phrase").value.trim();
    if (phrase.length < 3) throw new Error("Choose a phrase of a few words.");
    const before = await loadPairing();
    if (before && tg && tg.showConfirm) {
      const replace = await new Promise((res) => tg.showConfirm(
        "This replaces the computer this companion was paired with. Only do it from your own computer's screen.", res));
      if (!replace) return;
    }
    await storage.set(PAIRING_KEY, JSON.stringify({ ...scanned, phrase, at: Date.now() }));
    scanned = null;
    await home();
  }

  // --- a request ----------------------------------------------------------------------------

  let request = null;

  async function readRequest(payload) {
    const pairing = await loadPairing();
    if (!pairing) throw new Error("Pair this companion with your computer first.");
    let raw;
    try { raw = unb64u(payload); } catch (e) { raw = new Uint8Array(); }
    // version, nonce (16), end (4), portal, the session bot's name (its length first), then the HMAC
    const size = raw.length > 22 ? 23 + raw[22] : 0;
    if (!size || raw.length !== size + MAC_BYTES || raw[0] !== VERSION) {
      throw new Error("This is not a sign-in request of cactus.");
    }
    const data = raw.slice(0, size);
    const mac = (await hmac(unb64u(pairing.k), concat(enc.encode(REQUEST_LABEL), data))).slice(0, MAC_BYTES);
    if (!sameBytes(mac, raw.slice(size))) {
      throw new Error("This request did not come from the computer this companion is paired with: nothing was opened.");
    }
    const ends = new DataView(data.buffer, data.byteOffset + 17, 4).getUint32(0) * 1000;
    if (ends < Date.now()) throw new Error("This request's session has ended.");
    const portal = pairing.p[data[21]];
    if (!portal) throw new Error("This request names a portal this companion was not paired for: pair it again.");
    const bot = String.fromCharCode(...data.slice(23));
    if (!/^[A-Za-z][A-Za-z0-9_]{3,31}$/.test(bot)) throw new Error("This is not a sign-in request of cactus.");
    return { pairing, nonce: data.slice(1, 17), ends, startUrl: portal[0], region: portal[1], bot };
  }

  async function openRequest(payload) {
    request = await readRequest(payload);
    $("request-phrase").textContent = request.pairing.phrase;
    $("request-detail").textContent = `Portal ${new URL(request.startUrl).host} (${request.region}). `
      + `The session's chat: @${request.bot}. It ends by ${new Date(request.ends).toLocaleString()}.`;
    show("request");
  }

  function requestFromText(text) {
    const value = text.trim();
    const match = value.match(/[?&]r=([A-Za-z0-9_-]+)/);
    return match ? match[1] : value;
  }

  // --- the sign-in, as `aws sso login` --------------------------------------------------------

  async function signIn() {
    const r = request;
    const oidc = `https://oidc.${r.region}.amazonaws.com`;
    // text/plain keeps it a CORS "simple" request: AWS refuses the preflight of /client/register (403, no
    // Access-Control-Allow-Origin), while it reads the JSON body whatever the type and allows any origin on
    // the answer. /token below allows the preflight.
    const response = await fetch(`${oidc}/client/register`, {
      method: "POST", headers: { "content-type": "text/plain;charset=UTF-8" },
      body: JSON.stringify({ clientName: "cactus-companion", clientType: "public",
                             grantTypes: ["authorization_code", "refresh_token"], redirectUris: [REDIRECT_URI],
                             issuerUrl: r.startUrl, scopes: ["sso:account:access"] }),
    });
    const client = await response.json();
    if (!client.clientId) throw new Error(`AWS refused the registration: ${client.error_description || response.status}`);
    const verifier = b64u(crypto.getRandomValues(new Uint8Array(32)));
    const state = b64u(crypto.getRandomValues(new Uint8Array(16)));
    const challenge = b64u(await crypto.subtle.digest("SHA-256", enc.encode(verifier)));
    const authorize = `${oidc}/authorize?response_type=code&client_id=${encodeURIComponent(client.clientId)}`
      + `&redirect_uri=${encodeURIComponent(REDIRECT_URI)}&state=${state}&code_challenge_method=S256`
      + `&code_challenge=${challenge}&scopes=${encodeURIComponent("sso:account:access")}`;
    // Kept until the user comes back (Telegram may reload the page meanwhile), at most FLOW_MINUTES.
    await storage.set(FLOW_KEY, JSON.stringify({
      nonce: b64u(r.nonce), startUrl: r.startUrl, region: r.region, ends: r.ends, bot: r.bot, verifier, state, authorize,
      clientId: client.clientId, clientSecret: client.clientSecret, clientSecretExpiresAt: client.clientSecretExpiresAt,
      until: Date.now() + FLOW_MINUTES * 60000,
    }));
    request = null;
    $("redirect-text").value = "";
    show("redirect");
    openAuthorize(authorize);
  }

  function openAuthorize(url) {
    if (tg && tg.openLink) tg.openLink(url);
    else window.open(url, "_blank", "noopener");
  }

  async function loadFlow() {
    const text = await storage.get(FLOW_KEY);
    const flow = text ? JSON.parse(text) : null;
    if (!flow || flow.until < Date.now()) {
      await storage.remove(FLOW_KEY);
      return null;
    }
    return flow;
  }

  async function finish() {
    const flow = await loadFlow();
    if (!flow) throw new Error("This sign-in has expired: open the request again from your cactus chat.");
    let url;
    try { url = new URL($("redirect-text").value.trim()); } catch (e) { throw new Error("Paste the whole address."); }
    if (`${url.protocol}//${url.host}${url.pathname}` !== REDIRECT_URI) {
      throw new Error("That is not the address of the page that did not load (http://127.0.0.1/…).");
    }
    if (url.searchParams.get("state") !== flow.state) throw new Error("That address is from another sign-in.");
    const code = url.searchParams.get("code");
    if (!code) throw new Error(`The sign-in did not finish: ${url.searchParams.get("error") || "no code"}.`);
    const response = await fetch(`https://oidc.${flow.region}.amazonaws.com/token`, {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ clientId: flow.clientId, clientSecret: flow.clientSecret, grantType: "authorization_code",
                             code, redirectUri: REDIRECT_URI, codeVerifier: flow.verifier }),
    });
    const token = await response.json();
    await storage.remove(FLOW_KEY);
    if (!token.accessToken) throw new Error(`AWS did not give a token: ${token.error_description || token.error || response.status}`);
    // The AWS CLI's cache entry for an sso-session, which the instance uses as the CLI would.
    const cache = enc.encode(JSON.stringify({
      startUrl: flow.startUrl, region: flow.region, accessToken: token.accessToken,
      expiresAt: iso(Date.now() + token.expiresIn * 1000), clientId: flow.clientId, clientSecret: flow.clientSecret,
      registrationExpiresAt: iso(flow.clientSecretExpiresAt * 1000), refreshToken: token.refreshToken || "",
    }));
    const pairing = await loadPairing();
    const nonce = unb64u(flow.nonce);
    const packed = await deflate(cache);
    const flag = packed ? 1 : 0;
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const sealed = new Uint8Array(await crypto.subtle.encrypt(
      { name: "AES-GCM", iv, additionalData: concat(nonce, new Uint8Array([flag])) },
      await sessionKey(unb64u(pairing.k), nonce), packed || cache));
    $("reply-text").value = REPLY_PREFIX + b64u(concat(new Uint8Array([flag]), iv, sealed));
    $("reply-chat").dataset.bot = flow.bot;
    show("reply");
  }

  async function copyReply() {
    const box = $("reply-text");
    box.focus();
    box.select();
    let copied = false;
    try {
      await navigator.clipboard.writeText(box.value);
      copied = true;
    } catch (e) {
      // Telegram's Android WebView refuses the Clipboard API; copying the selection still works there.
      try { copied = document.execCommand("copy"); } catch (e2) { copied = false; }
    }
    $("reply-copy").textContent = copied ? "Copied" : "Select and copy it";
  }

  // --- the screens ------------------------------------------------------------------------

  async function home() {
    const pairing = await loadPairing();
    $("paired").hidden = !pairing;
    $("not-paired").hidden = !!pairing;
    if (pairing) {
      $("home-phrase").textContent = pairing.phrase;
      $("home-detail").textContent = `Paired on ${new Date(pairing.at).toLocaleDateString()}, `
        + `portals ${pairing.p.map((p) => new URL(p[0]).host).join(", ")}.`;
    }
    $("scan").textContent = pairing ? "Pair again: scan a new code" : "Pair: scan the code on your computer";
    show("home");
  }

  async function start() {
    if (!tg || !tg.initData) {
      show("outside");
      return;
    }
    tg.ready();
    tg.expand();
    $("scan").onclick = scan;
    $("pair-save").onclick = guard(savePairing);
    $("pair-cancel").onclick = guard(home);
    $("request-open").onclick = guard(() => openRequest(requestFromText($("request-text").value)));
    $("signin").onclick = guard(signIn);
    $("request-cancel").onclick = guard(home);
    $("redirect-continue").onclick = guard(finish);
    $("redirect-again").onclick = guard(async () => {
      const flow = await loadFlow();
      if (!flow) throw new Error("This sign-in has expired: open the request again from your cactus chat.");
      openAuthorize(flow.authorize);
    });
    $("reply-copy").onclick = guard(copyReply);
    $("reply-chat").onclick = () => tg.openTelegramLink(`https://t.me/${$("reply-chat").dataset.bot}`);
    const payload = new URLSearchParams(location.search).get("r");
    const flow = await loadFlow();
    if (flow) {
      // Back from the browser after Telegram reloaded the page, unless this is another session's request.
      let asked = null;
      try { asked = payload ? await readRequest(payload) : null; } catch (e) { asked = null; }
      if (!asked || b64u(asked.nonce) === flow.nonce) {
        show("redirect");
        return;
      }
      await storage.remove(FLOW_KEY);
    }
    if (payload) {
      try {
        await openRequest(payload);
        return;
      } catch (e) {
        await home();
        fail(e);
        return;
      }
    }
    await home();
  }

  start().catch(fail);
})();
