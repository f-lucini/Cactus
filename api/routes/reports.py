"""Report API routes."""

import json
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException, status

from claude_session.config import Config, Layout
from claude_session.session import SessionError, load_metadata, list_sessions

from ..models import ErrorResponse, ReportContent, ReportSummary, validate_session_id


router = APIRouter(prefix="/reports", tags=["reports"])


def _get_layout() -> Layout:
    return Layout()


def _validate_session_id(session_id: str) -> str:
    """Validate session_id path parameter."""
    try:
        return validate_session_id(session_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get(
    "",
    response_model=list[ReportSummary],
    summary="List available reports",
    description="Returns sessions that have ended and may have reports.",
)
async def list_reports() -> list[ReportSummary]:
    layout = _get_layout()
    result: list[ReportSummary] = []
    
    for meta in list_sessions(layout):
        session_dir = layout.session_dir(meta.session_id)
        report_path = session_dir / "report.md"
        evidence_path = session_dir / "evidence.json"
        
        has_report = report_path.exists() and not report_path.is_symlink()
        generated_at = None
        if has_report:
            try:
                generated_at = evidence_path.stat().st_mtime
                from datetime import datetime, timezone
                generated_at = datetime.fromtimestamp(generated_at, tz=timezone.utc).isoformat()
            except OSError:
                pass
        
        result.append(ReportSummary(
            session_id=meta.session_id,
            workspace=meta.workspace_path,
            start_time=meta.start_time,
            end_time=meta.end_time,
            profiles=meta.profiles,
            has_report=has_report,
            report_generated_at=generated_at,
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
async def get_report(session_id: str, include_evidence: bool = False) -> ReportContent:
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
        )
    
    evidence = None
    generated_at = None
    
    if evidence_path.exists() and not evidence_path.is_symlink():
        try:
            if include_evidence:
                evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
            generated_at = evidence_path.stat().st_mtime
            from datetime import datetime, timezone
            generated_at = datetime.fromtimestamp(generated_at, tz=timezone.utc).isoformat()
        except (OSError, json.JSONDecodeError):
            pass
    
    return ReportContent(
        session_id=session_id,
        markdown=markdown,
        evidence=evidence,
        generated_at=generated_at,
    )


@router.post(
    "/{session_id}",
    response_model=dict,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Generate report for a session",
    description="Starts report generation in the background. "
                "This may take several minutes due to CloudTrail lookup.",
    responses={
        404: {"model": ErrorResponse, "description": "Session not found"},
        409: {"model": ErrorResponse, "description": "Report generation already in progress"},
    },
)
async def generate_report(
    session_id: str,
    background_tasks: BackgroundTasks,
    level: str = "critical",
    no_analysis: bool = False,
) -> dict:
    session_id = _validate_session_id(session_id)
    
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
    
    if not meta.access_key_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Session has no credentials to report on",
        )
    
    # Check if already generating (simple lock file)
    lock_path = layout.session_dir(session_id) / ".report-generating"
    if lock_path.exists():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Report generation already in progress",
        )
    
    # Create lock and start background task
    try:
        lock_path.touch()
    except OSError:
        pass
    
    background_tasks.add_task(
        _generate_report_task,
        session_id,
        level,
        not no_analysis,
        lock_path,
    )
    
    return {"status": "generating", "session_id": session_id}


def _generate_report_task(
    session_id: str,
    level: str,
    analyze: bool,
    lock_path: Path,
) -> None:
    """Background task to generate a report."""
    try:
        from claude_session.report import run_report
        
        config = Config.load()
        if level in ("critical", "medium", "low"):
            config.analysis.level = level
        
        layout = Layout()
        run_report(session_id, config, layout, analyze=analyze)
        
    except Exception as e:
        # Log error but don't crash
        import sys
        print(f"Report generation failed for {session_id}: {e}", file=sys.stderr)
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass
