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


def get_approved_organization_handles() -> List[str]:
    """Get approved Instagram handles (status=1)"""
    query = "SELECT instagram_handle FROM organizations WHERE status = 1"
    results = execute_query(query)
    return [row["instagram_handle"] for row in results]


# ============================================================================
# RAW POSTS TABLE OPERATIONS
# ============================================================================


def insert_raw_post(post: Dict[str, Any]) -> str:
    """Insert raw post and return ID"""
    query = """
        INSERT INTO raw_posts (
            id, platform, handle, caption, media_urls, post_url,
            posted_at, raw, organization_id, created_at
        ) VALUES (
            %(id)s, %(platform)s, %(handle)s, %(caption)s, %(media_urls)s::jsonb,
            %(post_url)s, %(posted_at)s::timestamptz, %(raw)s::jsonb, %(organization_id)s,
            COALESCE(%(created_at)s::timestamptz, NOW())
        )
        RETURNING id
    """
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, post)
            return cur.fetchone()["id"]


def get_all_raw_posts(limit: int = 50) -> List[Dict[str, Any]]:
    """Get all raw posts"""
    query = "SELECT * FROM raw_posts ORDER BY posted_at DESC LIMIT %s"
    return execute_query(query, (limit,))


def get_raw_post_stats() -> List[Dict[str, Any]]:
    """Get raw post counts and last post per handle"""
    query = """
        SELECT handle,
               COUNT(*) AS total_posts,
               MAX(posted_at) AS last_post_at
        FROM raw_posts
        GROUP BY handle
    """
    return execute_query(query)


# ============================================================================
# EVENTS TABLE OPERATIONS
# ============================================================================


def insert_event(event: Dict[str, Any]) -> str:
    """Insert event and return ID"""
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
        RETURNING id
    """
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, event)
            return cur.fetchone()["id"]


def get_all_events(limit: int = 50) -> List[Dict[str, Any]]:
    """Get all events"""
    query = "SELECT * FROM events ORDER BY created_at DESC LIMIT %s"
    return execute_query(query, (limit,))


def get_event_stats() -> List[Dict[str, Any]]:
    """Get event counts per organization"""
    query = """
        SELECT organization,
               COUNT(*) AS total_events
        FROM events
        GROUP BY organization
    """
    return execute_query(query)


def get_events_by_organization(
    organization: str, limit: int = 50
) -> List[Dict[str, Any]]:
    """Get events by organization Instagram handle"""
    query = (
        "SELECT * FROM events WHERE organization = %s ORDER BY start_at DESC LIMIT %s"
    )
    return execute_query(query, (organization, limit))
