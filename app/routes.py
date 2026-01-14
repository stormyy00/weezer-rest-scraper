from fastapi import APIRouter, HTTPException
from typing import Dict, List, Optional
import logging
from datetime import datetime
import json
import uuid
import shutil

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
    get_organization_by_handle
)
from app.agent import execute_full_pipeline
from app.scheduler import get_scheduler_status

logger = logging.getLogger(__name__)

router = APIRouter()

@router.get("/")
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "service": "Highlander Events API",
        "version": "0.1.0"
    }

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

@router.post("/run")
async def trigger_pipeline() -> Dict:
    """
    Manually trigger the agent pipeline

    Returns:
        Pipeline execution statistics
    """
    logger.info("Manual pipeline trigger requested")
    try:
        result = execute_full_pipeline()
        return {
            "success": True,
            "result": result
        }
    except Exception as e:
        logger.error(f"Pipeline execution failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))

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
async def clear_data() -> Dict:
    """
    Clear all stored data (useful for testing)

    Returns:
        Confirmation message
    """
    clear_all_data()
    logger.warning("All data cleared via API")
    return {
        "success": True,
        "message": "All data cleared"
    }


@router.post("/discover-orgs")
async def discover_organizations() -> Dict:
    """
    Scrape HighlanderLink to discover organizations with Instagram handles
    Saves to PostgreSQL with status=0 (pending approval)
    Uploads logos to R2

    Returns:
        Discovery results with statistics
    """
    logger.info("Organization discovery requested")
    try:
        from app.ingest.highlanderlink import discover_instagram_handles
        from app.config import Config
        from app.db import insert_organization, get_organization_by_handle
        import json

        # Run scraper
        discovered = await discover_instagram_handles()

        # Save to database
        saved_count = 0

        for org_data in discovered:
            # Check if org already exists
            existing = get_organization_by_handle(org_data.instagram_handle)
            if existing:
                logger.info(f"Org {org_data.instagram_handle} already exists, skipping")
                continue

            # Prepare org data for database
            db_org = {
                "id": org_data.id,
                "name": org_data.name,
                "instagram_handle": org_data.instagram_handle,
                "socials": json.dumps(org_data.socials),  # Convert dict to JSON string
                "category": org_data.category,
                "profile_url": org_data.profile_url,
                "logo_url": org_data.logo_url,  # Use CDN URL directly
                "bio": org_data.bio,
                "status": 1 if org_data.instagram_handle else 0,  # 1 if has Instagram, else 0
                "confidence": org_data.confidence,
                "discovered_at": org_data.discovered_at,
                "total_posts": 0,
                "total_events": 0,
                "last_post_at": None,
                "last_scraped_at": None,
                "source": "discovered",
                "created_at": org_data.discovered_at,
                "updated_at": org_data.discovered_at,
            }

            # Insert into database
            insert_organization(db_org)
            saved_count += 1
            logger.info(f"Saved {org_data.name} to database with status={db_org['status']}")

        # Calculate stats
        with_instagram = [o for o in discovered if o.instagram_handle]
        new_handles = [
            o for o in with_instagram
            if o.instagram_handle not in Config.INSTAGRAM_HANDLES
        ]

        logger.info(
            f"Discovery complete: {len(discovered)} orgs scraped, "
            f"{saved_count} saved to DB"
        )

        return {
            "success": True,
            "total_orgs_scraped": len(discovered),
            "saved_to_database": saved_count,
            "with_instagram": len(with_instagram),
            "new_handles": len(new_handles),
            "discovered_at": datetime.now().isoformat()
        }

    except Exception as e:
        logger.error(f"Discovery failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/discovered-orgs")
async def get_discovered_orgs(
    status: Optional[int] = None,
    has_instagram: Optional[bool] = None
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
            o for o in orgs
            if (o.get('instagram_handle') is not None) == has_instagram
        ]

    return orgs


@router.post("/approve-handles")
async def approve_instagram_handles(request: Dict) -> Dict:
    """
    Approve discovered Instagram handles
    Updates status from 0 (pending) to 1 (approved) in database
    Adds handles to clubs.json for the pipeline

    Body:
        org_ids: List[str] - Organization IDs to approve

    Returns:
        Update confirmation
    """
    try:
        from app.config import Config
        from app.db import update_organization_status, get_all_organizations

        org_ids = request.get('org_ids', [])
        if not org_ids:
            raise HTTPException(status_code=400, detail="org_ids required")

        # Get pending orgs from database
        pending_orgs = get_all_organizations(status=0)
        to_approve = [o for o in pending_orgs if o['id'] in org_ids]

        if not to_approve:
            raise HTTPException(status_code=404, detail="No matching pending orgs found")

        # Extract Instagram handles
        handles_to_add = [
            o['instagram_handle'] for o in to_approve
            if o.get('instagram_handle')
        ]

        # Backup clubs.json
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = Config.PROJECT_ROOT / f"clubs.backup.{timestamp}.json"
        shutil.copy(Config.CLUBS_CONFIG_PATH, backup_path)
        logger.info(f"Backed up clubs.json to {backup_path}")

        # Load clubs.json
        with open(Config.CLUBS_CONFIG_PATH, 'r') as f:
            clubs_config = json.load(f)

        # Add new handles (avoid duplicates)
        existing = set(clubs_config.get('instagram_handles', []))
        added_count = 0
        for handle in handles_to_add:
            if handle not in existing:
                clubs_config['instagram_handles'].append(handle)
                existing.add(handle)
                added_count += 1

        # Write back to clubs.json
        with open(Config.CLUBS_CONFIG_PATH, 'w') as f:
            json.dump(clubs_config, f, indent=2)

        # Reload config
        Config.load_clubs_config()

        # Update org status to 1 (approved) in database
        approved_count = 0
        for org_id in org_ids:
            if update_organization_status(org_id, 1):
                approved_count += 1

        logger.info(f"Approved {approved_count} orgs, added {added_count} handles to clubs.json")

        return {
            "success": True,
            "approved_count": approved_count,
            "handles_added_to_config": added_count,
            "total_handles": len(clubs_config['instagram_handles'])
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
    org_ids = request.get('org_ids', [])
    if not org_ids:
        raise HTTPException(status_code=400, detail="org_ids required")

    rejected_count = 0
    for org_id in org_ids:
        if update_org_status(org_id, "rejected"):
            rejected_count += 1

    logger.info(f"Rejected {rejected_count} orgs")

    return {
        "success": True,
        "rejected_count": rejected_count
    }


@router.get("/organizations")
async def get_organizations(
    has_posts: Optional[bool] = None,
    has_events: Optional[bool] = None,
    source: Optional[str] = None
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
        orgs = [o for o in orgs if (o['total_posts'] > 0) == has_posts]

    if has_events is not None:
        orgs = [o for o in orgs if (o['total_events'] > 0) == has_events]

    if source:
        orgs = [o for o in orgs if o['source'] == source]

    # Sort by total_events descending (most active first)
    orgs.sort(key=lambda o: o['total_events'], reverse=True)

    return orgs
