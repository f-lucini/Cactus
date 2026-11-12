"""
Codes from an authenticator app (RFC 6238 TOTP), for the channel's step-up.

A messaging channel says who wrote a message, but whoever holds the account,
the bot's token or the workspace's administration can write as the user. For
the answers that widen a session (a high-risk permission request, /renew) the
host also asks for a code from an authenticator app the user already has
(Microsoft Authenticator, Google Authenticator, 1Password...): its seed is
made on the computer and shown there, never sent through the channel, so the
channel alone cannot produce one.

Standard library only. A code is accepted once: the host remembers the last
time step it took, so a code read off the chat cannot be replayed within its
30 seconds.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from typing import Optional
from urllib.parse import quote

DIGITS = 6
STEP_SECONDS = 30
# One step either side: a mobile device's clock is rarely exact, and typing takes time.
WINDOW = 1
SEED_BYTES = 20


def new_seed() -> str:
    """A random seed, base32 without padding (what authenticator apps take)."""
    return base64.b32encode(secrets.token_bytes(SEED_BYTES)).decode("ascii").rstrip("=")


def _key(seed: str) -> bytes:
    cleaned = seed.strip().replace(" ", "").upper()
    return base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))


def code_at(seed: str, step: int) -> str:
    digest = hmac.new(_key(seed), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** DIGITS).zfill(DIGITS)


def verify(seed: str, code: str, last_step: Optional[int] = None, now: Optional[float] = None) -> Optional[int]:
    """
    The time step `code` belongs to, or None when it is wrong, too old, or
    not newer than `last_step` (the step of the last code accepted).
    """
    code = code.strip()
    # ASCII digits only: str.isdigit() is true of other scripts' digits too, which compare_digest refuses to
    # compare (TypeError) and no authenticator shows.
    if len(code) != DIGITS or not (code.isascii() and code.isdigit()):
        return None
    current = int((time.time() if now is None else now) // STEP_SECONDS)
    for step in range(current - WINDOW, current + WINDOW + 1):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(code_at(seed, step), code):
            return step
    return None


def provisioning_uri(seed: str, account: str, issuer: str = "cactus") -> str:
    """The otpauth:// link an authenticator app reads from a QR code."""
    return (f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={seed}&issuer={quote(issuer)}"
            f"&digits={DIGITS}&period={STEP_SECONDS}")
