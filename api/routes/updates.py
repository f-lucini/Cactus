"""
New releases, for the Web UI's banner and its Updates page (cactus.updates).

The server asks GitHub only through cactus.updates: at most once a day, when
`update_check` is on, in the background of a GET (the page asks when it
opens), or when the user clicks "Check now". Installing is never done here:
the page shows `./install.sh --update`, which the user runs in a terminal, where it
verifies the release and asks before changing anything.
"""

from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from cactus import updates
from cactus.config import Config, read_active_org

router = APIRouter(prefix="/updates", tags=["updates"])


class Release(BaseModel):
    version: str
    tag: str
    name: str
    date: str = ""
    highlights: list[str] = []
    # Its notes have a Security section: it fixes a vulnerability.
    security: bool = False
    # The release's page on GitHub, built from the repository and the tag.
    url: str


class UpdateStatus(BaseModel):
    enabled: bool = Field(description="update_check: whether the server asks GitHub once a day")
    repository: str = Field(description="owner/name on GitHub; empty: no release channel")
    current: str
    latest: str
    newer: list[Release] = Field(description="Releases newer than the one running, newest first")
    security: bool = Field(description="One of them fixes a security issue")
    checked: Optional[str] = None
    error: Optional[str] = None
    dismissed: bool = Field(description="The user closed the banner for the newest release")
    checkout: bool = Field(description="Installed from a git checkout, which `./install.sh --update` updates")


class Dismiss(BaseModel):
    version: str = Field(max_length=32)


def _config() -> Optional[Config]:
    try:
        return Config.load(org=read_active_org())
    except ValueError:
        return None  # a broken file is Settings' to report; no check meanwhile


@router.get("", response_model=UpdateStatus, summary="Releases newer than the one running (from the last check)")
def get_updates() -> UpdateStatus:
    config = _config()
    if config is not None:
        updates.check_in_background(config)
    return UpdateStatus(**updates.status(config or Config(update_check=False)))


@router.post("/check", response_model=UpdateStatus, summary="Ask GitHub now, even with update_check off")
def check_now() -> UpdateStatus:
    config = _config() or Config(update_check=False)
    return UpdateStatus(**updates.check(config, force=True))


@router.post("/dismiss", response_model=UpdateStatus, summary="No banner for this release (a newer one brings it back)")
def dismiss(body: Dismiss) -> UpdateStatus:
    updates.dismiss(body.version)
    return UpdateStatus(**updates.status(_config() or Config(update_check=False)))
