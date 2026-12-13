"""
Database connection and operations for PostgreSQL
"""

import os
import psycopg
from psycopg.rows import dict_row
from contextlib import contextmanager
import logging
from typing import Optional, Dict, List, Any
from app.config import Config

logger = logging.getLogger(__name__)

# ============================================================================
# DATABASE CONFIGURATION
# ============================================================================


@contextmanager
def get_db_connection():
    """Context manager for database connections"""
    conn = psycopg.connect(Config.DATABASE_URL, row_factory=dict_row)
    try:
        yield conn
        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.error(f"Database error: {e}")
        raise
    finally:
        conn.close()


def execute_query(query: str, params: tuple = None) -> List[Dict[str, Any]]:
    """Execute a SELECT query and return results"""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, params)
            return cur.fetchall()


def execute_update(query: str, params: tuple = None) -> int:
    """Execute an INSERT/UPDATE/DELETE query and return affected rows"""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, params)
            return cur.rowcount


# ============================================================================
# ORGANIZATIONS TABLE OPERATIONS
# ============================================================================


def insert_organization(org: Dict[str, Any]) -> str:
    """Insert organization and return ID"""
    query = """
        INSERT INTO organizations (
            id, name, instagram_handle, socials, category, profile_url, logo_url, bio,
            status, confidence, discovered_at, total_posts, total_events,
            last_post_at, last_scraped_at, source, created_at, updated_at
        ) VALUES (
            %(id)s, %(name)s, %(instagram_handle)s, %(socials)s::jsonb, %(category)s,
            %(profile_url)s, %(logo_url)s, %(bio)s, %(status)s, %(confidence)s,
            %(discovered_at)s::timestamptz, %(total_posts)s, %(total_events)s,
            %(last_post_at)s::timestamptz, %(last_scraped_at)s::timestamptz, %(source)s,
            COALESCE(%(created_at)s::timestamptz, NOW()),
            COALESCE(%(updated_at)s::timestamptz, NOW())
        )
        RETURNING id
    """
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, org)
            return cur.fetchone()["id"]


def get_organization_by_handle(handle: str) -> Optional[Dict[str, Any]]:
    """Get organization by Instagram handle"""
    query = "SELECT * FROM organizations WHERE instagram_handle = %s"
    results = execute_query(query, (handle,))
    return results[0] if results else None


def get_organization_by_profile_url(profile_url: str) -> Optional[Dict[str, Any]]:
    """Get organization by HighlanderLink profile URL"""
    query = "SELECT * FROM organizations WHERE profile_url = %s"
    results = execute_query(query, (profile_url,))
    return results[0] if results else None


def get_existing_profile_urls() -> List[str]:
    """Get all existing profile URLs"""
    query = "SELECT profile_url FROM organizations WHERE profile_url IS NOT NULL"
    results = execute_query(query)
    return [row["profile_url"] for row in results if row.get("profile_url")]


def get_organizations_missing_instagram() -> List[Dict[str, Any]]:
    """Get organizations missing Instagram handles"""
    query = "SELECT * FROM organizations WHERE instagram_handle IS NULL"
    return execute_query(query)


def get_organizations_missing_profile_url() -> List[Dict[str, Any]]:
    """Get organizations missing profile URLs"""
    query = "SELECT * FROM organizations WHERE profile_url IS NULL"
    return execute_query(query)


def get_all_organizations(status: Optional[int] = None) -> List[Dict[str, Any]]:
    """Get all organizations, optionally filtered by status"""
    if status is not None:
        query = "SELECT * FROM organizations WHERE status = %s ORDER BY created_at DESC"
        return execute_query(query, (status,))
    else:
        query = "SELECT * FROM organizations ORDER BY created_at DESC"
        return execute_query(query)


def update_organization_status(org_id: str, status: int) -> bool:
    """Update organization status (-1: rejected, 0: pending, 1: approved)"""
    query = "UPDATE organizations SET status = %s, updated_at = NOW() WHERE id = %s"
    return execute_update(query, (status, org_id)) > 0


def update_organization_profile_url(org_id: str, profile_url: str) -> bool:
    """Update organization profile URL"""
    query = """
        UPDATE organizations
        SET profile_url = %s,
            updated_at = NOW()
        WHERE id = %s
    """
    return execute_update(query, (profile_url, org_id)) > 0


def update_organization_instagram_details(
    org_id: str,
    instagram_handle: Optional[str],
    socials: Optional[str],
    confidence: float,
    status: int,
) -> bool:
    """Update organization Instagram metadata"""
    query = """
        UPDATE organizations
        SET instagram_handle = %s,
            socials = COALESCE(%s::jsonb, socials),
            confidence = %s,
            status = %s,
            updated_at = NOW()
        WHERE id = %s
    """
    return (
        execute_update(
            query,
            (instagram_handle, socials, confidence, status, org_id),
        )
        > 0
    )


def update_organization_stats(
    handle: str, total_posts: int, total_events: int, last_post_at: Optional[str] = None
) -> bool:
    """Update organization statistics after scraping"""
    query = """
        UPDATE organizations
        SET total_posts = %s,
            total_events = %s,
            last_post_at = COALESCE(%s::timestamptz, last_post_at),
            last_scraped_at = NOW(),
            updated_at = NOW()
        WHERE instagram_handle = %s
    """
    return execute_update(query, (total_posts, total_events, last_post_at, handle)) > 0


def update_raw_post_is_event(post_id: str, is_event: bool, evidence: Optional[str] = None) -> bool:
    """
    Update is_event flag for a raw post

    Args:
        post_id: Raw post ID
        is_event: True if post is an event, False if not
        evidence: Optional explanation of why this classification was made

    Returns:
        True if update was successful
    """
    if evidence is not None:
        query = """
            UPDATE raw_posts
            SET is_event = %s,
                evidence = %s,
                updated_at = NOW()
            WHERE id = %s
        """
        return execute_update(query, (is_event, evidence, post_id)) > 0
    else:
        query = """
            UPDATE raw_posts
            SET is_event = %s,
                updated_at = NOW()
            WHERE id = %s
        """
        return execute_update(query, (is_event, post_id)) > 0


def get_approved_organization_handles() -> List[str]:
    """Get approved Instagram handles (status=1)"""
    query = """
        SELECT instagram_handle
        FROM organizations
        WHERE status = 1
        ORDER BY name
    """
    results = execute_query(query)
    return [row["instagram_handle"] for row in results]


# ============================================================================
# RAW POSTS TABLE OPERATIONS
# ============================================================================


def insert_raw_post(post: Dict[str, Any]) -> str:
    """Insert raw post and return ID (skip if already exists based on shortcode in raw JSONB)"""
    # First check if post with same shortcode already exists
    check_query = """
        SELECT id FROM raw_posts
        WHERE raw->>'shortcode' = %(shortcode)s
        AND platform = %(platform)s
        LIMIT 1
    """

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            # Extract shortcode from raw field
            import json
            raw_data = json.loads(post.get('raw', '{}')) if isinstance(post.get('raw'), str) else post.get('raw', {})
            shortcode = raw_data.get('shortcode') or raw_data.get('external_id', '').split('_')[-1]

            # Check for existing post
            cur.execute(check_query, {
                'shortcode': shortcode,
                'platform': post.get('platform', 'instagram')
            })
            existing = cur.fetchone()

            from app.jobs.context import record_item, current_job_id

            if existing:
                logger.info(f"Raw post with shortcode '{shortcode}' already exists (duplicate), skipping")
                record_item("raw_post", "skipped", existing["id"], shortcode, "Already in database")
                return str(existing['id'])

            # Insert new post
            insert_query = """
                INSERT INTO raw_posts (
                    id, platform, handle, caption, media_urls, post_url,
                    posted_at, raw, organization_id, created_at, job_id
                ) VALUES (
                    %(id)s, %(platform)s, %(handle)s, %(caption)s, %(media_urls)s::jsonb,
                    %(post_url)s, %(posted_at)s::timestamptz, %(raw)s::jsonb, %(organization_id)s,
                    COALESCE(%(created_at)s::timestamptz, NOW()), %(job_id)s
                )
                RETURNING id
            """
            cur.execute(insert_query, {**post, "job_id": post.get("job_id") or current_job_id()})
            result = cur.fetchone()
            logger.info(f"Inserted new raw post with shortcode '{shortcode}': {post.get('post_url')}")
            record_item("raw_post", "created", result["id"], shortcode)
            return result["id"]


def get_all_raw_posts(limit: int = 50) -> List[Dict[str, Any]]:
    """Get all raw posts"""
    query = "SELECT * FROM raw_posts ORDER BY posted_at DESC LIMIT %s"
    return execute_query(query, (limit,))


def get_unprocessed_raw_posts(limit: int = 50) -> List[Dict[str, Any]]:
    """
    Get raw posts that haven't been processed for event extraction yet

    Returns posts where status is NULL or 'pending'
    Falls back to is_event IS NULL for backwards compatibility
    """
    query = """
        SELECT * FROM raw_posts
        WHERE (status IS NULL OR status = 'pending')
           OR (status IS NULL AND is_event IS NULL)
        ORDER BY posted_at DESC
        LIMIT %s
    """
    return execute_query(query, (limit,))


def get_raw_post_stats() -> List[Dict[str, Any]]:
    """Get raw post counts and last post per handle (handles JSONB arrays for collaborations)"""
    query = """
        SELECT jsonb_array_elements_text(handle) as handle,
               COUNT(*) AS total_posts,
               MAX(posted_at) AS last_post_at
        FROM raw_posts
        GROUP BY jsonb_array_elements_text(handle)
    """
    return execute_query(query)


def get_posts_by_status(status: str, limit: int = 50) -> List[Dict[str, Any]]:
    """
    Get raw posts by processing status

    Args:
        status: One of: pending, processing, completed, failed, rate_limited
        limit: Max number of posts to return

    Returns:
        List of raw posts with the given status
    """
    query = """
        SELECT * FROM raw_posts
        WHERE status = %s
        ORDER BY posted_at DESC
        LIMIT %s
    """
    return execute_query(query, (status, limit))


def get_failed_posts_for_retry(max_attempts: int = 3, limit: int = 50) -> List[Dict[str, Any]]:
    """
    Get posts that failed processing and are eligible for retry

    Args:
        max_attempts: Maximum retry attempts before giving up
        limit: Max number of posts to return

    Returns:
        Posts with status 'failed' or 'rate_limited' that haven't exceeded max attempts
    """
    query = """
        SELECT * FROM raw_posts
        WHERE (status = 'failed' OR status = 'rate_limited')
          AND (attempts IS NULL OR attempts < %s)
          AND (retry_after IS NULL OR retry_after <= NOW())
        ORDER BY posted_at DESC
        LIMIT %s
    """
    return execute_query(query, (max_attempts, limit))


def update_post_status(
    post_id: str,
    status: str,
    error_message: Optional[str] = None,
    increment_attempts: bool = False,
    retry_after_seconds: Optional[int] = None
) -> bool:
    """
    Update processing status for a raw post

    Args:
        post_id: Raw post ID
        status: One of: pending, processing, completed, failed, rate_limited
        error_message: Optional error message for failed/rate_limited posts
        increment_attempts: Whether to increment attempts counter
        retry_after_seconds: Seconds to wait before retry (for rate_limited status)

    Returns:
        True if update was successful
    """
    # Build dynamic query based on parameters
    updates = ["status = %s", "updated_at = NOW()"]
    params = [status]

    # Update timestamps based on status
    if status == "processing":
        updates.append("processing_started_at = NOW()")
    elif status in ("completed", "failed"):
        updates.append("processing_completed_at = NOW()")

    # Handle error message
    if error_message is not None:
        updates.append("error_message = %s")
        params.append(error_message)
    elif status == "pending":
        # Clear error message when resetting to pending
        updates.append("error_message = NULL")

    # Increment attempts counter
    if increment_attempts:
        updates.append("attempts = COALESCE(attempts, 0) + 1")

    # Set retry timestamp for rate-limited posts
    if retry_after_seconds is not None and status == "rate_limited":
        updates.append(f"retry_after = NOW() + INTERVAL '{retry_after_seconds} seconds'")

    # Build final query
    query = f"""
        UPDATE raw_posts
        SET {', '.join(updates)}
        WHERE id = %s
    """
    params.append(post_id)

    updated = execute_update(query, tuple(params)) > 0

    if updated:
        from app.jobs.context import record_item, bump

        if status == "completed":
            bump("posts_processed")
        elif status in ("failed", "rate_limited"):
            bump(f"posts_{status}")
            record_item("raw_post", status, post_id, detail=error_message)

    return updated


def get_queue_stats() -> Dict[str, Any]:
    """
    Get statistics about the processing queue

    Returns:
        Dict with counts for each processing status
    """
    query = """
        SELECT
            status,
            COUNT(*) as count,
            AVG(attempts) as avg_attempts
        FROM raw_posts
        GROUP BY status
    """
    results = execute_query(query)

    # Convert to dict
    stats = {
        "total": 0,
        "by_status": {},
    }

    for row in results:
        status_val = row.get("status") or "unknown"
        count = row.get("count", 0)
        stats["by_status"][status_val] = {
            "count": count,
            "avg_attempts": float(row.get("avg_attempts") or 0),
        }
        stats["total"] += count

    return stats


# ============================================================================
# EVENTS TABLE OPERATIONS
# ============================================================================


def insert_event(event: Dict[str, Any]) -> str:
    """Insert event and return ID (skip if already exists)"""
    query = """
        INSERT INTO events (
            id, title, start_at, end_at, location, description,
            organization, organization_id, post_url, image_urls, sources,
            confidence, evidence, created_at, updated_at
        ) VALUES (
            %(id)s, %(title)s, %(start_at)s::timestamptz, %(end_at)s::timestamptz,
            %(location)s, %(description)s, %(organization)s, %(organization_id)s,
            %(post_url)s, %(image_urls)s::jsonb, %(sources)s::jsonb,
            %(confidence)s::jsonb, %(evidence)s::jsonb,
            COALESCE(%(created_at)s::timestamptz, NOW()),
            COALESCE(%(updated_at)s::timestamptz, NOW())
        )
        ON CONFLICT (id) DO NOTHING
        RETURNING id
    """
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, event)
            result = cur.fetchone()
            # If conflict occurred, result will be None
            from app.jobs.context import record_item, bump

            if result is None:
                logger.info(f"Event {event.get('id')} already exists, skipping")
                return event.get('id')
            record_item("event", "created", result["id"], event.get("title"))
            bump("events_created")
            return result["id"]


def get_all_events(limit: int = 50) -> List[Dict[str, Any]]:
    """Get all events"""
    query = "SELECT * FROM events ORDER BY created_at DESC LIMIT %s"
    return execute_query(query, (limit,))


def get_event_stats() -> List[Dict[str, Any]]:
    """Get event counts per organization (handles multiple orgs per event via JSONB arrays)"""
    query = """
        SELECT jsonb_array_elements_text(organization) as organization,
               COUNT(*) AS total_events
        FROM events
        GROUP BY jsonb_array_elements_text(organization)
    """
    return execute_query(query)


def get_events_by_organization(
    organization: str, limit: int = 50
) -> List[Dict[str, Any]]:
    """Get events by organization Instagram handle (searches in organization array)"""
    query = """
        SELECT * FROM events
        WHERE organization::jsonb ? %s
        ORDER BY start_at DESC
        LIMIT %s
    """
    return execute_query(query, (organization, limit))
