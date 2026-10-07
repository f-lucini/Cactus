"""
The phone channel from the Web UI: pairing a messaging service and setting up
the authenticator app, what `cactus channel setup [--totp]` does on a terminal
(channel.py, totp.py).

Secrets go one way. The service's secret (a bot's token) is sent here once
and kept in ~/.cactus/channel/, never returned. The authenticator's seed is
shown once, to be typed or scanned into the app, and kept only after a code
from the app matches it: a seed the app never got would make every high-risk
approval impossible.
"""

import shutil
import subprocess
import threading
import time
from typing import Optional

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from cactus import totp
from cactus.channel import ChannelError, ChannelStore, PairingStart, connect, provider
from cactus.config import Config, Layout

router = APIRouter(prefix="/channel", tags=["channel"])

# A seed waits this long for its first code before it is dropped.
SEED_TTL = 10 * 60
QR_TIMEOUT = 10

# What a pairing or an authenticator setup in progress needs between two calls.
_lock = threading.Lock()
_pending_pairing: dict[str, PairingStart] = {}
_pending_seed: dict[str, tuple[str, float]] = {}


class PairingRequest(BaseModel):
    type: Optional[str] = None
    secret: Optional[str] = None  # empty: the one already kept


class PairingStarted(BaseModel):
    type: str
    title: str
    bot: str
    link: str
    code: str
    instructions: str


class Paired(BaseModel):
    type: str
    title: str
    username: str


class AuthenticatorStarted(BaseModel):
    key: str  # the seed in groups of four, as the apps take it typed
    uri: str
    qr_svg: Optional[str] = None  # when qrencode is installed


class CodeRequest(BaseModel):
    code: str


def _store() -> ChannelStore:
    return ChannelStore(Layout().channel)


def _service(kind: Optional[str]):
    try:
        return provider(kind or Config.load().channel.type or "telegram")
    except (ChannelError, ValueError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


@router.post("/pairing", response_model=PairingStarted, summary="Start pairing the phone")
def start_pairing(request: PairingRequest) -> PairingStarted:
    service = _service(request.type)
    try:
        start = service.begin(_store(), request.secret or None)
    except ChannelError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    with _lock:
        _pending_pairing[service.type] = start
    return PairingStarted(type=service.type, title=service.title, bot=start.bot, link=start.link, code=start.code,
                          instructions=start.instructions)


@router.post("/pairing/wait", response_model=Paired, summary="Wait for the phone (up to three minutes)")
def wait_for_pairing(request: PairingRequest) -> Paired:
    service = _service(request.type)
    with _lock:
        start = _pending_pairing.pop(service.type, None)
    if start is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="no pairing in progress: start it again")
    try:
        pairing = service.finish(_store(), start)
    except ChannelError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    return Paired(type=service.type, title=service.title, username=pairing.username or pairing.user)


@router.post("/test", summary="Send a test message to the phone")
def send_test(request: PairingRequest) -> dict[str, str]:
    service = _service(request.type)
    try:
        connect(service.type, _store()).send("cactus: a test message from the Web UI.")
    except ChannelError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    return {"sent": service.title}


def _qr_svg(uri: str) -> Optional[str]:
    """A QR code of the otpauth link, by qrencode when it is installed (cactus brings no QR library)."""
    tool = shutil.which("qrencode")
    if not tool:
        return None
    try:
        result = subprocess.run([tool, "-t", "SVG", "-o", "-", uri], capture_output=True, timeout=QR_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    svg = result.stdout.decode("utf-8", errors="replace")
    return svg if result.returncode == 0 and "<svg" in svg and "<script" not in svg.lower() else None


@router.post("/authenticator", response_model=AuthenticatorStarted, summary="A new authenticator seed, to add to the app")
def start_authenticator() -> AuthenticatorStarted:
    seed = totp.new_seed()
    with _lock:
        _pending_seed["seed"] = (seed, time.monotonic() + SEED_TTL)
    pairing = None
    try:
        pairing = _store().pairing(_service(None))
    except ChannelError:
        pass
    uri = totp.provisioning_uri(seed, (pairing.bot if pairing and pairing.bot else "cactus"))
    return AuthenticatorStarted(key=" ".join(seed[i:i + 4] for i in range(0, len(seed), 4)), uri=uri,
                                qr_svg=_qr_svg(uri))


@router.post("/authenticator/verify", summary="Keep the new seed once a code from the app matches it")
def verify_authenticator(request: CodeRequest) -> dict[str, bool]:
    with _lock:
        pending = _pending_seed.get("seed")
    if pending is None or time.monotonic() > pending[1]:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="no authenticator setup in progress: "
                                                                         "start it again")
    if totp.verify(pending[0], request.code.replace(" ", "")) is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="that code does not match: check the phone's clock, and type the newest code")
    _store().save_totp_seed(pending[0])
    with _lock:
        _pending_seed.pop("seed", None)
    return {"saved": True}
