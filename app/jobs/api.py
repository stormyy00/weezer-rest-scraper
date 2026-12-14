"""
Job, alert-adjacent and scheduler-control endpoints (mounted under /api by app.routes,
so they share its admin-only dependency).

weezer reads job lists, logs, items and alerts straight from Postgres; these
endpoints are for actions (start, cancel, rerun, schedule controls) and for
callers without DB access.
"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import require_admin
from app.jobs import store
from app.jobs.discovery import validate_rescrape
from app.jobs.runner import enqueue, runner

router = APIRouter()


def requested_by(user: dict) -> Optional[str]:
    return user.get("email") or user.get("sub")


class CreateJob(BaseModel):
    type: str = Field(description="instagram | highlanderlink | pipeline | retry")
    params: Dict[str, Any] = Field(default_factory=dict)


def _validate_params(job_type: str, params: Dict[str, Any]) -> Dict[str, Any]:
    if job_type not in store.JOB_TYPES:
        raise HTTPException(400, f"Unknown job type '{job_type}'. Use one of: {sorted(store.JOB_TYPES)}")
    if job_type == "instagram":
        handles = params.get("handles")
        if handles is not None and not (isinstance(handles, list) and all(isinstance(h, str) for h in handles)):
            raise HTTPException(400, "handles must be a list of Instagram usernames")
        for key in ("max_posts", "days_back"):
            if params.get(key) is not None and (not isinstance(params[key], int) or params[key] < 1):
                raise HTTPException(400, f"{key} must be a positive integer")
    if job_type == "highlanderlink":
        try:
            params["rescrape_missing"] = validate_rescrape(params.get("rescrape_missing"))
        except ValueError as e:
            raise HTTPException(400, str(e))
    if job_type == "pipeline" and params.get("batch_size") is not None:
        if not isinstance(params["batch_size"], int) or params["batch_size"] < 1:
            raise HTTPException(400, "batch_size must be a positive integer")
    return params


@router.post("/jobs", status_code=202)
async def create_job(body: CreateJob, user: dict = Depends(require_admin)) -> Dict:
    """Queue a job. It runs on the background job thread, one job at a time."""
    params = _validate_params(body.type, dict(body.params))
    return enqueue(body.type, params, requested_by=requested_by(user))


@router.get("/jobs")
async def list_jobs(
    status: Optional[str] = None, type: Optional[str] = None, limit: int = 50, offset: int = 0
) -> List[Dict]:
    return store.list_jobs(status=status, job_type=type, limit=min(limit, 200), offset=offset)


@router.get("/jobs/insights")
async def job_insights(days: int = 7) -> Dict:
    """Outcomes and durations by job type, rate limits, and handles that keep failing."""
    return store.job_insights(days=max(1, min(days, 90)))


@router.get("/alerts")
async def list_alerts(limit: int = 50) -> List[Dict]:
    return store.list_alerts(limit=min(limit, 200))


@router.get("/jobs/runner")
async def runner_status() -> Dict:
    return {"running": runner.running, "current_job_id": runner.current_job_id}


@router.get("/jobs/{job_id}")
async def get_job(job_id: str) -> Dict:
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return {
        **job,
        "logs": store.get_logs(job_id),
        "items": store.get_items(job_id),
        "alerts": store.get_job_alerts(job_id),
    }


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str) -> Dict:
    """Queued/paused jobs stop now; a running job stops at its next checkpoint."""
    job = store.request_cancel(job_id)
    if not job:
        raise HTTPException(409, "Job is not queued, running or paused")
    return job


@router.post("/jobs/{job_id}/rerun", status_code=202)
async def rerun_job(job_id: str, user: dict = Depends(require_admin)) -> Dict:
    """Queue a fresh job with the same type and params."""
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return enqueue(job["type"], job.get("params") or {}, requested_by=requested_by(user))


# ------------------------------------------------------- scheduler controls --
def _schedule_or_404(schedule_id: str) -> None:
    from app.scheduler import SCHEDULED_JOBS

    if schedule_id not in SCHEDULED_JOBS:
        raise HTTPException(404, f"Unknown schedule '{schedule_id}'")


@router.post("/scheduler/{schedule_id}/run-now", status_code=202)
async def schedule_run_now(schedule_id: str) -> Dict:
    from app.scheduler import enqueue_scheduled

    _schedule_or_404(schedule_id)
    job = enqueue_scheduled(schedule_id, trigger="manual")
    if job is None:
        raise HTTPException(409, "A job of this type is already queued or running")
    return job


@router.post("/scheduler/{schedule_id}/pause")
async def schedule_pause(schedule_id: str) -> Dict:
    from app.scheduler import pause_scheduled

    _schedule_or_404(schedule_id)
    return pause_scheduled(schedule_id)


@router.post("/scheduler/{schedule_id}/resume")
async def schedule_resume(schedule_id: str) -> Dict:
    from app.scheduler import resume_scheduled

    _schedule_or_404(schedule_id)
    return resume_scheduled(schedule_id)
