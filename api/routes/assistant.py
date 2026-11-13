"""
The Web UI's help assistant (src/assistant.py): questions about Cactus,
answered from the documentation this API serves (docs.PAGES) and, with
`assistant_code`, from the checkout's tracked source (docs.source_files).

The handlers are plain `def`, like the sessions': a question runs a container
or a Bedrock call, in a worker thread, never on the event loop.
"""

from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from cactus.assistant import AssistantBusy, AssistantError, Page, ask, engine_label
from cactus.config import Config, read_active_org

from ..models import ErrorResponse
from .docs import PAGES, REPO_ROOT, source_files


router = APIRouter(prefix="/assistant", tags=["assistant"])


class AssistantStatus(BaseModel):
    enabled: bool
    model: str = Field("", description="Where the questions are answered")
    error: str = Field("", description="Why the configuration cannot be read, if it cannot")


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(..., max_length=20_000)


class Question(BaseModel):
    question: str = Field(..., min_length=1, max_length=4000)
    history: list[Turn] = Field(default_factory=list, max_length=50,
                                description="The conversation so far, oldest first (only the last turns are used)")


class Source(BaseModel):
    page: str
    anchor: str = ""
    title: str
    heading: str = ""


class Answer(BaseModel):
    answer: str
    on_topic: bool
    sources: list[Source] = []
    model: str


def _config() -> Config:
    """The configuration sessions start with: the main file, with the organization selected in Settings."""
    return Config.load(org=read_active_org())


@router.get("", response_model=AssistantStatus, summary="Whether the help assistant is on, and where it runs")
def get_status() -> AssistantStatus:
    try:
        config = _config()
    except ValueError as e:
        return AssistantStatus(enabled=False, error=str(e))
    return AssistantStatus(enabled=config.assistant, model=engine_label(
        config, config.assistant_code and bool(source_files())) if config.assistant else "")


@router.post(
    "/ask",
    response_model=Answer,
    summary="Ask the help assistant a question about Cactus",
    description="Answered from the documentation, and with assistant_code from excerpts of Cactus's own source, "
                "by the analysis sandbox (assistant_model) or Amazon Nova with analysis.engine bedrock. No session "
                "data is sent.",
    responses={
        403: {"model": ErrorResponse, "description": "The assistant is off (assistant: false)"},
        429: {"model": ErrorResponse, "description": "Already answering"},
        502: {"model": ErrorResponse, "description": "The model could not answer"},
    },
)
def post_question(request: Question) -> Answer:
    try:
        config = _config()
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"config file is invalid: {e}") from e
    if not config.assistant:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="The help assistant is off (assistant: false in Settings)")
    pages = [Page(name, title, path) for name, (_section, title, path) in PAGES.items() if path.is_file()]
    source = (REPO_ROOT, source_files()) if config.assistant_code else None
    try:
        return Answer(**ask(config, pages, request.question, request.history, source=source))
    except AssistantBusy as e:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(e)) from e
    except AssistantError as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e)) from e
