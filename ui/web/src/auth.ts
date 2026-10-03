/**
 * The API token (api/auth.py). The launcher, the desktop shortcut and the
 * VS Code extension open this page with a one-time login code in the address
 * (#/<page>?login=<code>); it is traded once for the token, which stays in
 * this origin's localStorage: not a cookie, which the browser would also send
 * to every other port on 127.0.0.1.
 */

const STORAGE_KEY = 'cactus.apiToken';
const LOGIN_RE = /[?&]login=([0-9a-f.]{1,200})/;

export function getToken(): string | null {
  try {
    return localStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

export function authHeaders(): Record<string, string> {
  const token = getToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

/** The address's fragment, decoded: an opener may have percent-encoded its `?` and `=`. */
function addressFragment(): string {
  try {
    return decodeURIComponent(window.location.hash);
  } catch {
    return window.location.hash; // not valid percent-encoding: read it as it is
  }
}

/** True when the address carries a login code (signInFromAddress has something to trade). */
export function addressHasLoginCode(): boolean {
  return LOGIN_RE.test(addressFragment());
}

/** Trade a login code in the address for the token, and drop it from the address and the history. */
export async function signInFromAddress(): Promise<void> {
  const current = addressFragment();
  const match = LOGIN_RE.exec(current);
  if (!match) {
    return;
  }
  const hash = current.replace(/[?&]login=[^&]*/, '');
  history.replaceState(null, '', window.location.pathname + window.location.search + (hash === '#/' ? '' : hash));
  try {
    const response = await fetch('/api/auth/exchange', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code: match[1] }),
    });
    if (response.ok) {
      const { token } = (await response.json()) as { token: string };
      localStorage.setItem(STORAGE_KEY, token);
    }
  } catch {
    // Offline or no storage: the page says it is not signed in.
  }
}
