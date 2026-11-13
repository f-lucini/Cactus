"""
The mobile channel from the Web UI: pairing Telegram, setting up the
authenticator app, the companion's pairing code and the session bots, what
`cactus setup channel [--totp]`, `cactus setup channel companion` and
`cactus setup channel bots` do on a terminal (channel.py, totp.py, companion.py,
sessionbots.py). The companion's page is hosted by Set up (remotesetup.py):
here it is only checked, and sent again when it is not this release's.

Secrets go one way. The service's secret (a bot's token) is sent here once
and kept in ~/.cactus/channel/, never returned. The authenticator's seed is
shown once, to be typed or scanned into the app, and kept only after a code
from the app matches it: a seed the app never got would make every high-risk
approval impossible. The companion's pairing code holds the key that makes a
sign-in request valid: returned to the Web UI's own page only, as a picture.
"""

import shutil
import subprocess
import threading
import time
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, status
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
    # The entry for starting instances from the cactus chat (its seed never reaches an instance), else the sessions'.
    starts: bool = False


class CompanionRequest(BaseModel):
    new_key: bool = False


class CompanionPairing(BaseModel):
    qr_svg: str
    fingerprint: str
    portals: list[str]
    bot: str  # the cactus bot, whose chat has the button that opens the companion
    created: bool  # a new key: a companion paired before has to scan again


class SessionBot(BaseModel):
    username: str
    session: Optional[str] = None  # the remote session that has it; None: free


class RetiredBots(BaseModel):
    retired: list[str]
    kept: list[str]
    help: str  # how to delete them in BotFather


def _store() -> ChannelStore:
    return ChannelStore(Layout().channel)


def _service(kind: Optional[str]):
    try:
        return provider(kind or Config.load().channel.type or "telegram")
    except (ChannelError, ValueError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


@router.post("/pairing", response_model=PairingStarted, summary="Start pairing the mobile device")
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


@router.post("/pairing/wait", response_model=Paired, summary="Wait for the mobile device (up to three minutes)")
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


@router.post("/test", summary="Send a test message to the mobile device")
def send_test(request: PairingRequest) -> dict[str, str]:
    service = _service(request.type)
    try:
        connect(service.type, _store()).send("cactus: a test message from the Web UI.")
    except ChannelError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    return {"sent": service.title}


QRENCODE_MISSING = ("qrencode is not installed: the companion's code is a QR code, shown on this screen only. "
                    "Install it (sudo apt install qrencode, or brew install qrencode on macOS), then try again.")


def _qr_svg(text: str) -> Optional[str]:
    """
    A QR code, by qrencode when it is installed (cactus brings no QR
    library); the text on its stdin, never in the process list.
    """
    tool = shutil.which("qrencode")
    if not tool:
        return None
    try:
        result = subprocess.run([tool, "-t", "SVG", "-o", "-"], input=text.encode(), capture_output=True,
                                timeout=QR_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    svg = result.stdout.decode("utf-8", errors="replace")
    return svg if result.returncode == 0 and "<svg" in svg and "<script" not in svg.lower() else None


@router.post("/authenticator", response_model=AuthenticatorStarted, summary="A new authenticator seed, to add to the app")
def start_authenticator(starts: bool = Query(False, description="The entry for starting instances from the cactus "
                                                                 "chat (channel.commands), kept on this computer "
                                                                 "alone; else the sessions' entry")) -> AuthenticatorStarted:
    seed = totp.new_seed()
    with _lock:
        _pending_seed["starts" if starts else "seed"] = (seed, time.monotonic() + SEED_TTL)
    pairing = None
    try:
        pairing = _store().pairing(_service(None))
    except ChannelError:
        pass
    account = (pairing.bot if pairing and pairing.bot else "cactus") + (" starts" if starts else "")
    uri = totp.provisioning_uri(seed, account)
    return AuthenticatorStarted(key=" ".join(seed[i:i + 4] for i in range(0, len(seed), 4)), uri=uri,
                                qr_svg=_qr_svg(uri))


@router.post("/authenticator/verify", summary="Keep the new seed once a code from the app matches it")
def verify_authenticator(request: CodeRequest) -> dict[str, bool]:
    key = "starts" if request.starts else "seed"
    with _lock:
        pending = _pending_seed.get(key)
    if pending is None or time.monotonic() > pending[1]:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="no authenticator setup in progress: "
                                                                         "start it again")
    if totp.verify(pending[0], request.code.replace(" ", "")) is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="that code does not match: check the device's clock, and type the newest code")
    _store().save_totp_seed(pending[0], starts=request.starts)
    with _lock:
        _pending_seed.pop(key, None)
    return {"saved": True}


@router.post("/companion", response_model=CompanionPairing, summary="The code the companion scans to pair")
def companion_pairing(request: CompanionRequest) -> CompanionPairing:
    import botocore.session

    from cactus.companion import CompanionError, Pairing, open_from_chat, portals
    from cactus.remotesetup import SetupError, prepare_page, record_page
    from cactus.sessionbots import cactus_bot

    service = _service(None)
    try:
        pairing = _store().pairing(service)
    except ChannelError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    if pairing is None or not pairing.bot:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="pair Telegram first")
    # What can fail first: nothing is sent or recorded for a pairing that cannot be shown.
    found = portals(botocore.session.get_session().full_config)
    if not found:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="no profile of your AWS config signs in with IAM Identity Center")
    if not shutil.which("qrencode"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail=QRENCODE_MISSING)
    layout = Layout()
    try:
        api, chat = cactus_bot(_store())
        # Hosted by Set up; sent again if it is an older release's, or whatever it is with a new key.
        page_url, record = prepare_page(layout, Config.load(), restore=request.new_key, pairing=True)
        open_from_chat(api, chat.chat, page_url)
    except SetupError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    except (CompanionError, ChannelError, ValueError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except Exception as e:  # botocore's errors: the remote account could not be reached
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"AWS: {e}") from e
    companion, created = Pairing.ensure(_store().dir, found, request.new_key)
    # Only now: a page sent again with the old key still there would otherwise pass the next check.
    record_page(layout, record)
    svg = _qr_svg(companion.text())
    if svg is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="qrencode failed")
    return CompanionPairing(qr_svg=svg, fingerprint=companion.fingerprint(),
                            portals=[url for url, _region in companion.portals], bot=pairing.bot, created=created)


@router.get("/bots", response_model=list[SessionBot], summary="The session bots the cactus bot made")
def list_session_bots() -> list[SessionBot]:
    from cactus.sessionbots import bots

    return [SessionBot(username=b.username, session=b.session) for b in bots(_store())]


@router.post("/bots/remove", response_model=RetiredBots, summary="Give up the session bots no remote session uses")
def remove_session_bots() -> RetiredBots:
    from cactus.remote import open_ids
    from cactus.sessionbots import deletion_help, retire

    open_now = open_ids(Layout())
    try:
        retired, kept = retire(_store(), lambda s: s in open_now)
    except ChannelError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    return RetiredBots(retired=[b.username for b in retired], kept=[b.username for b in kept],
                       help=deletion_help(retired) if retired else "")
