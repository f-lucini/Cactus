"""
Host canaries (cactus.canaries, experimental) for the Web UI's Guardrails ›
Canaries: the lines written, the lines pending, and writing them.

Nothing is written into a file before the user has seen its path and the
exact line: the page sends back the changes it showed, and the server writes
them only if they are still exactly the pending ones (the files or the config
may have changed meanwhile), with `confirm` set by the user's own click. The
main configuration decides which files are wanted; an organization's file
does not: the lines are this computer's.
"""

from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from cactus.canaries import (USER_FILES, HostChange, HostFileError, apply_changes, cancel_rotation, pending_changes,
                             read_state, rotate)
from cactus.config import DEFAULT_CONFIG_PATH, Config, Layout

router = APIRouter(prefix="/canaries", tags=["canaries"])


class Change(BaseModel):
    path: str = Field(max_length=4096)
    label: str = Field("", max_length=200)
    action: Literal["add", "remove"]
    line: str = Field(max_length=200)
    exists: bool = True


class HostStatus(BaseModel):
    planted: list[Change] = Field(description="The lines written now, one per file")
    pending: list[Change] = Field(description="What the configuration asks for that is not written yet, exact")
    rotating: bool = Field(description="A new token waits for its lines to be confirmed")
    user_files: dict[str, str] = Field(description="The files of yours a line may go in, and what each is")


class ApplyRequest(BaseModel):
    changes: list[Change] = Field(max_length=10)
    confirm: bool = Field(description="The user confirmed these exact lines")


class ApplyResult(BaseModel):
    problems: list[str]
    status: HostStatus


def _main() -> tuple[Config, Layout]:
    try:
        return Config.load(config_path=DEFAULT_CONFIG_PATH), Layout()
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"the configuration: {e}") from e


def _status(config: Config, layout: Layout) -> HostStatus:
    from pathlib import Path

    state = read_state(layout.base)
    labels = {str(Path(k).expanduser()): v for k, v in USER_FILES.items()}
    pending = pending_changes(config.canaries.host, DEFAULT_CONFIG_PATH, layout.base)
    return HostStatus(
        planted=[Change(path=p, label=labels.get(p, "Cactus configuration"), action="add", line=line)
                 for p, line in read_state(layout.base)["planted"].items()],
        pending=[Change(path=c.path, label=c.label, action=c.action, line=c.line, exists=Path(c.path).is_file())
                 for c in pending],
        rotating=bool(state.get("next_token")),
        user_files=dict(USER_FILES),
    )


@router.get("/host", response_model=HostStatus, summary="The host canary lines written and pending")
def get_host() -> HostStatus:
    config, layout = _main()
    return _status(config, layout)


@router.post("/host", response_model=ApplyResult, summary="Write the pending host canary lines the user confirmed",
             responses={409: {"description": "The pending changes are not the ones shown"}})
def apply_host(request: ApplyRequest) -> ApplyResult:
    if not request.confirm:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="nothing is written without confirmation")
    config, layout = _main()
    changes = [HostChange(c.path, c.label, c.action, c.line) for c in request.changes]
    try:
        problems = apply_changes(changes, DEFAULT_CONFIG_PATH, layout.base, config.canaries.host)
    except HostFileError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    return ApplyResult(problems=problems, status=_status(Config.load(config_path=DEFAULT_CONFIG_PATH), layout))


@router.post("/host/rotate", response_model=HostStatus,
             summary="A new token: its lines are pending until confirmed (POST /host)")
def rotate_host() -> HostStatus:
    config, layout = _main()
    rotate(layout.base)
    return _status(config, layout)


@router.delete("/host/rotate", response_model=HostStatus, summary="Drop a rotation not confirmed")
def cancel_host_rotation() -> HostStatus:
    config, layout = _main()
    cancel_rotation(layout.base)
    return _status(config, layout)
