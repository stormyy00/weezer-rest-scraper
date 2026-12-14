from fastapi import APIRouter, Depends, HTTPException
from typing import Dict, List, Optional
import logging

from app.auth import require_admin
from app.memory import (
    get_all_events,
    get_all_raw_posts,
    get_stats,
    clear_all_data,
    get_all_discovered_orgs,
    add_discovered_org,
    update_org_status,
    get_all_organizations,
    add_organization,
    Organization,
    get_organization_by_handle,
)
from app.config import Config
from app.scheduler import get_scheduler_status
from app.jobs.runner import enqueue
from app.jobs.discovery import validate_rescrape
from app.jobs.api import router as jobs_router, requested_by

logger = logging.getLogger(__name__)

# Every route here needs a valid token from an admin user (bypassed when AUTH_ENABLED=false)
router = APIRouter(dependencies=[Depends(require_admin)])
router.include_router(jobs_router)


@router.get("/events")
async def get_events() -> List[Dict]:
    """
    Get all extracted events

    Returns:
        List of event dictionaries
    """
    return get_all_events()


@router.get("/raw-posts")
async def get_raw_posts() -> List[Dict]:
    """
    Get all raw Instagram posts

    Returns:
        List of raw post dictionaries
    """
    return get_all_raw_posts()


@router.post("/run", status_code=202)
async def trigger_pipeline(
    batch_size: Optional[int] = None,
    skip_ingestion: bool = True,
    start_from_org: Optional[str] = None,
    user: dict = Depends(require_admin),
) -> Dict:
    """
    Queue a pipeline run as a tracked job (returns right away; follow it at GET /api/jobs/{id})

    Query params:
        batch_size: Number of posts to process (default: Config.QUEUE_BATCH_SIZE)
        skip_ingestion: Only process the existing queue, no Instagram scraping (default: True)
        start_from_org: Resume Instagram scraping from this organization name (optional)
    """
    if skip_ingestion:
        job = enqueue("pipeline", {"batch_size": batch_size}, requested_by=requested_by(user))
    else:
        job = enqueue(
            "instagram",
            {"run_pipeline": True, "start_from_org": start_from_org},
            requested_by=requested_by(user),
        )
    return {"success": True, "job_id": str(job["id"]), "job": job}


@router.post("/run-all", status_code=202)
async def trigger_full_queue_processing(user: dict = Depends(require_admin)) -> Dict:
    """
    Scrape Instagram, then process ALL pending posts and retry failures, as tracked jobs.
    Runs on the background job thread; does not block the API.
    """
    from app import db

    initial_stats = db.get_queue_stats()
    job = enqueue("instagram", {"run_pipeline": True}, requested_by=requested_by(user))
    return {
        "success": True,
        "job_id": str(job["id"]),
        "message": "Instagram scrape queued; an LLM pipeline job over the whole queue follows it",
        "initial_queue_stats": initial_stats,
    }


@router.get("/stats")
async def get_statistics() -> Dict:
    """
    Get system statistics

    Returns:
        Statistics about stored data
    """
    return get_stats()


@router.get("/scheduler")
async def scheduler_status() -> Dict:
    """
    Get scheduler status

    Returns:
        Scheduler status and next run time
    """
    return get_scheduler_status()


@router.post("/clear")
async def clear_data(confirm: Optional[str] = None) -> Dict:
    """
    Clear all stored data (local testing only)

    Disabled unless ALLOW_CLEAR_ENDPOINT=true, and needs ?confirm=DELETE_ALL_DATA.
    """
    if not Config.ALLOW_CLEAR_ENDPOINT:
        raise HTTPException(status_code=403, detail="Clearing data is disabled (set ALLOW_CLEAR_ENDPOINT=true)")
    if confirm != "DELETE_ALL_DATA":
        raise HTTPException(status_code=400, detail="Pass ?confirm=DELETE_ALL_DATA to wipe every table")
    clear_all_data()
    logger.warning("All data cleared via API")
    return {"success": True, "message": "All data cleared"}


@router.post("/discover-orgs", status_code=202)
async def discover_organizations(request: Dict = None, user: dict = Depends(require_admin)) -> Dict:
    """
    Queue a HighlanderLink discovery job (saves new orgs, uploads logos to R2)

    Body (optional):
        rescrape_missing: ["instagram", "profile_url"] - backfill those fields on existing orgs
        discover_new: bool - save orgs not in the database yet (default true)
    """
    request = request or {}
    try:
        rescrape_missing = validate_rescrape(request.get("rescrape_missing"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    job = enqueue(
        "highlanderlink",
        {"rescrape_missing": rescrape_missing, "discover_new": request.get("discover_new", True)},
        requested_by=requested_by(user),
    )
    return {"success": True, "job_id": str(job["id"]), "job": job}


@router.get("/discovered-orgs")
async def get_discovered_orgs(
    status: Optional[int] = None, has_instagram: Optional[bool] = None
) -> List[Dict]:
    """
    Get list of discovered organizations from database

    Query params:
        status: Filter by status (-1: rejected, 0: pending, 1: approved)
        has_instagram: Filter orgs with/without Instagram

    Returns:
        List of discovered organizations
    """
    from app.db import get_all_organizations

    # Get orgs from database, default to pending (status=0) if not specified
    if status is None:
        status = 0  # Default to pending organizations

    orgs = get_all_organizations(status=status)

    # Additional filtering
    if has_instagram is not None:
        orgs = [
            o for o in orgs if (o.get("instagram_handle") is not None) == has_instagram
        ]

    return orgs


@router.post("/approve-handles")
async def approve_instagram_handles(request: Dict) -> Dict:
    """
    Approve discovered Instagram handles
    Updates status from 0 (pending) to 1 (approved) in database

    Body:
        org_ids: List[str] - Organization IDs to approve

    Returns:
        Update confirmation
    """
    try:
        from app.db import update_organization_status, get_all_organizations

        org_ids = request.get("org_ids", [])
        if not org_ids:
            raise HTTPException(status_code=400, detail="org_ids required")

        # Get pending orgs from database
        pending_orgs = get_all_organizations(status=0)
        to_approve = [o for o in pending_orgs if o["id"] in org_ids]

        if not to_approve:
            raise HTTPException(
                status_code=404, detail="No matching pending orgs found"
            )

        # Update org status to 1 (approved) in database
        approved_count = 0
        for org_id in org_ids:
            if update_organization_status(org_id, 1):
                approved_count += 1

        logger.info(f"Approved {approved_count} orgs")

        return {
            "success": True,
            "approved_count": approved_count,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Approval failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/reject-handles")
async def reject_instagram_handles(request: Dict) -> Dict:
    """
    Reject discovered organizations (mark as rejected)

    Body:
        org_ids: List[str] - Organization IDs to reject

    Returns:
        Rejection confirmation
    """
    org_ids = request.get("org_ids", [])
    if not org_ids:
        raise HTTPException(status_code=400, detail="org_ids required")

    rejected_count = 0
    for org_id in org_ids:
        if update_org_status(org_id, -1):
            rejected_count += 1

    logger.info(f"Rejected {rejected_count} orgs")

    return {"success": True, "rejected_count": rejected_count}


@router.get("/organizations")
async def get_organizations(
    has_posts: Optional[bool] = None,
    has_events: Optional[bool] = None,
    source: Optional[str] = None,
) -> List[Dict]:
    """
    Get all tracked organizations with their stats

    Query params:
        has_posts: Filter orgs with/without posts
        has_events: Filter orgs with/without events
        source: Filter by source ("discovered" or "manual")

    Returns:
        List of organizations with metadata and stats
    """
    orgs = get_all_organizations()

    # Apply filters
    if has_posts is not None:
        orgs = [o for o in orgs if (o["total_posts"] > 0) == has_posts]

    if has_events is not None:
        orgs = [o for o in orgs if (o["total_events"] > 0) == has_events]

    if source:
        orgs = [o for o in orgs if o["source"] == source]

    # Sort by total_events descending (most active first)
    orgs.sort(key=lambda o: o["total_events"], reverse=True)

    return orgs


@router.get("/queue/stats")
async def get_queue_stats() -> Dict:
    """
    Get processing queue statistics

    Returns:
        Statistics about posts in different processing states
    """
    from app import db
    return db.get_queue_stats()


@router.get("/queue/failed")
async def get_failed_posts(limit: int = 50) -> List[Dict]:
    """
    Get posts that failed processing

    Query params:
        limit: Maximum number of posts to return (default: 50)

    Returns:
        List of failed posts with error details
    """
    from app import db
    return db.get_posts_by_status("failed", limit)


@router.get("/queue/rate-limited")
async def get_rate_limited_posts(limit: int = 50) -> List[Dict]:
    """
    Get posts that were rate-limited

    Query params:
        limit: Maximum number of posts to return (default: 50)

    Returns:
        List of rate-limited posts with retry information
    """
    from app import db
    return db.get_posts_by_status("rate_limited", limit)


@router.post("/queue/retry", status_code=202)
async def retry_failed_posts(user: dict = Depends(require_admin)) -> Dict:
    """Queue a job that retries failed and rate-limited posts"""
    job = enqueue("retry", {}, requested_by=requested_by(user))
    return {"success": True, "job_id": str(job["id"]), "job": job}


@router.post("/queue/reset/{post_id}")
async def reset_post_status(post_id: str) -> Dict:
    """
    Reset a post status to pending for reprocessing

    Path params:
        post_id: Raw post ID to reset

    Returns:
        Success confirmation
    """
    from app import db
    success = db.update_post_status(post_id, "pending", error_message=None)

    if not success:
        raise HTTPException(status_code=404, detail=f"Post {post_id} not found")

    logger.info(f"Reset post {post_id} to pending status")
    return {"success": True, "post_id": post_id, "new_status": "pending"}
