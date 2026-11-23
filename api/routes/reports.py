"""Report API routes."""

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, status

from cactus.config import ANALYSIS_ENGINES, Config, Layout
from cactus.session import load_metadata, list_sessions, session_agents

from ..models import ErrorResponse, ReportContent, ReportSummary, ScanStatus, validate_session_id
from ..session_manager import get_session_manager


router = APIRouter(prefix="/reports", tags=["reports"])

# A generation that is still "in progress" after this long was left behind by
# a server that died (the CloudTrail lookup and the analysis take minutes, not hours).
STALE_LOCK_SECONDS = 2 * 60 * 60


def scan_in_progress(session_dir: Path) -> bool:
    """A scan of the session is running: its lock is there, and not one a dead server left behind."""
    try:
        return time.time() - (session_dir / ".report-generating").stat().st_mtime < STALE_LOCK_SECONDS
    except OSError:
        return False


def scan_status(session_dir: Path) -> ScanStatus | None:
    """The last scan's record (report.read_status), or None when the session was never scanned."""
    from cactus.report import read_status

    record = read_status(session_dir)
    if not record:
        return None
    def text(key: str) -> str | None:
        return str(record[key]) if record.get(key) else None

    return ScanStatus(status=str(record.get("status")), stage=text("stage_description"), error=text("error"),
                      analysis_error=text("analysis_error"), finished_at=text("finished_at"))


def _get_layout() -> Layout:
    return get_session_manager().layout


def _mtime_iso(path: Path) -> str | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
    except OSError:
        return None


def _validate_session_id(session_id: str) -> str:
    """Validate session_id path parameter."""
    try:
        return validate_session_id(session_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get(
    "",
    response_model=list[ReportSummary],
    summary="List available reports",
    description="Returns sessions that have ended and may have reports.",
)
def list_reports() -> list[ReportSummary]:
    from cactus.report import report_verdict
    manager = get_session_manager()
    layout = manager.layout
    removed = manager.removed_sessions()
    result: list[ReportSummary] = []

    for meta in list_sessions(layout, limit=manager.HISTORY_SCAN):
        if meta.session_id in removed:
            continue
        session_dir = layout.session_dir(meta.session_id)
        report_path = session_dir / "report.md"

        has_report = report_path.exists() and not report_path.is_symlink()
        generated_at = _mtime_iso(report_path) if has_report else None

        result.append(ReportSummary(
            session_id=meta.session_id,
            workspace=meta.workspace_path,
            start_time=meta.start_time,
            end_time=meta.end_time,
            profiles=meta.profiles,
            agents=[agent.name for agent in session_agents(meta)],
            ide=meta.ide,
            has_report=has_report,
            report_generated_at=generated_at,
            verdict=report_verdict(report_path) if has_report else None,
            scan=scan_status(session_dir),
        ))
    
    return result


@router.get(
    "/{session_id}",
    response_model=ReportContent,
    summary="Get report content",
    responses={
        404: {"model": ErrorResponse, "description": "Report not found"},
    },
)
def get_report(session_id: str, include_evidence: bool = False) -> ReportContent:
    session_id = _validate_session_id(session_id)
    layout = _get_layout()
    session_dir = layout.session_dir(session_id)
    report_path = session_dir / "report.md"
    evidence_path = session_dir / "evidence.json"

    if not report_path.exists() or report_path.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Report for session {session_id} not found",
        )

    try:
        markdown = report_path.read_text(encoding="utf-8")
    except OSError as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Cannot read report: {e}",
        ) from e

    evidence = None
    if include_evidence and evidence_path.exists() and not evidence_path.is_symlink():
        try:
            evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass

    return ReportContent(
        session_id=session_id,
        markdown=markdown,
        evidence=evidence,
        generated_at=_mtime_iso(report_path),
    )


@router.delete(
    "/{session_id}",
    summary="Remove a finished session from Analysis (and Recent)",
    description="By default its records stay on this computer, listed no more; `delete` deletes them "
                "(journal, report, logs). The workspace and the agent's home are not touched.",
    responses={
        400: {"model": ErrorResponse, "description": "The session is still running, or a scan of it is"},
        404: {"model": ErrorResponse, "description": "Session not found"},
    },
)
def remove_report(session_id: str, delete: bool = False) -> dict[str, Any]:
    from cactus.session import SessionError

    session_id = _validate_session_id(session_id)
    manager = get_session_manager()
    session_dir = manager.layout.session_dir(session_id)
    if load_metadata(session_dir) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session {session_id} not found")
    if scan_in_progress(session_dir):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="a scan of it is running: wait for it")
    try:
        deleted = manager.remove_from_analysis([session_id], delete=delete)
    except SessionError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    return {"sessions": [session_id], "deleted": deleted}


@router.post(
    "/{session_id}",
    response_model=dict,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Scan a session (cactus scan): write its activity report",
    description="Starts the scan in the background. "
                "This may take several minutes due to CloudTrail lookup.",
    responses={
        404: {"model": ErrorResponse, "description": "Session not found"},
        409: {"model": ErrorResponse, "description": "Report generation already in progress"},
    },
)
def generate_report(
    session_id: str,
    background_tasks: BackgroundTasks,
    level: str = "critical",
    no_analysis: bool = False,
    engine: Optional[str] = None,
    athena: Optional[bool] = None,
    notify: Optional[bool] = None,
) -> dict:
    """`cactus scan`'s options: --level, --no-analysis, --engine, --athena, --no-notify."""
    from cactus.report import SCAN_ENGINE_AGENT, scan_options

    session_id = _validate_session_id(session_id)
    if engine is not None and engine not in (*ANALYSIS_ENGINES, SCAN_ENGINE_AGENT):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"engine must be one of: {', '.join((*ANALYSIS_ENGINES, SCAN_ENGINE_AGENT))}")

    # Validate level parameter
    if level not in ("critical", "medium", "low"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="level must be one of: critical, medium, low",
        )

    layout = _get_layout()
    meta = load_metadata(layout.session_dir(session_id))

    if meta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session {session_id} not found",
        )

    choices = {"level": level, "athena": athena, "engine": engine, "notify": notify}
    try:  # a source or model the configuration cannot reach: said now, not in a failed scan later
        scan_options(_scan_config(meta), **choices)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e

    # Check if already generating (simple lock file); a stale one is ignored
    lock_path = layout.session_dir(session_id) / ".report-generating"
    if scan_in_progress(layout.session_dir(session_id)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Report generation already in progress",
        )

    # Create lock and start background task
    try:
        lock_path.touch()
    except OSError:
        pass
    
    from cactus.report import write_status

    # Shown at once in the list; run_report takes it from there.
    write_status(layout.session_dir(session_id), "queued", level=level, analyze=not no_analysis,
                 error=None, analysis_error=None)
    background_tasks.add_task(
        _generate_report_task,
        session_id,
        choices,
        not no_analysis,
        lock_path,
    )
    
    return {"status": "generating", "session_id": session_id}


def _scan_config(meta: Any) -> Config:
    """The configuration the session ran with, as `cactus scan` and the automatic scan use (report.scan_config)."""
    from cactus.report import scan_config

    return scan_config(meta)


def _generate_report_task(
    session_id: str,
    choices: dict[str, Any],
    analyze: bool,
    lock_path: Path,
) -> None:
    """Background task to generate a report."""
    try:
        from cactus.report import run_report, scan_options
        from cactus.session import load_metadata

        config = _scan_config(load_metadata(_get_layout().session_dir(session_id)))
        scan_options(config, **choices)
        run_report(session_id, config, _get_layout(), analyze=analyze)

    except Exception as e:
        # Nobody reads this output: the failure goes to report-status.json,
        # which the Reports page, the timeline and VS Code show. run_report
        # wrote it already, unless it failed before it started (the config).
        import sys
        from cactus.report import read_status, write_status

        print(f"Report generation failed for {session_id}: {e}", file=sys.stderr)
        session_dir = _get_layout().session_dir(session_id)
        if (read_status(session_dir, raw=True) or {}).get("status") != "failed":
            write_status(session_dir, "failed", error=str(e) or type(e).__name__)
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass
