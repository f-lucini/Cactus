"""
The Web UI's own preferences (the theme), kept on the host.

The page's origin is new at every server start (security.PORTS), so its
localStorage starts empty each time: a choice kept there would be forgotten
at the next start.
"""

import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from cactus.credentials import atomic_write

router = APIRouter(tags=["preferences"])


class Preferences(BaseModel):
    theme: Literal["auto", "light", "dark"] = "auto"


def preferences_file() -> Path:
    return Path.home() / ".cactus" / "ui-preferences.json"


def _read() -> Preferences:
    try:
        return Preferences.model_validate(json.loads(preferences_file().read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return Preferences()


@router.get("/preferences", response_model=Preferences, summary="The Web UI's preferences")
def get_preferences() -> Preferences:
    return _read()


@router.put("/preferences", response_model=Preferences, summary="Save the Web UI's preferences")
def put_preferences(preferences: Preferences) -> Preferences:
    path = preferences_file()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write(path, preferences.model_dump_json(), 0o600)
    return preferences
