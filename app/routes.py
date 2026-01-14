from fastapi import APIRouter, HTTPException
from typing import Dict, List
import logging

from app.memory import get_all_events, get_all_raw_posts, get_stats, clear_all_data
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
