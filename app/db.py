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
            return cur.fetchone()['id']


def get_organization_by_handle(handle: str) -> Optional[Dict[str, Any]]:
    """Get organization by Instagram handle"""
    query = "SELECT * FROM organizations WHERE instagram_handle = %s"
    results = execute_query(query, (handle,))
    return results[0] if results else None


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
            return cur.fetchone()['id']


def get_all_raw_posts(limit: int = 100) -> List[Dict[str, Any]]:
    """Get all raw posts"""
    query = "SELECT * FROM raw_posts ORDER BY posted_at DESC LIMIT %s"
    return execute_query(query, (limit,))


# ============================================================================
# EVENTS TABLE OPERATIONS
# ============================================================================

def insert_event(event: Dict[str, Any]) -> str:
    """Insert event and return ID"""
    query = """
        INSERT INTO events (
            id, title, start_at, end_at, location, description,
            club, organization_id, post_url, image_urls, sources,
            confidence, evidence, created_at, updated_at
        ) VALUES (
            %(id)s, %(title)s, %(start_at)s::timestamptz, %(end_at)s::timestamptz,
            %(location)s, %(description)s, %(club)s, %(organization_id)s,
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
            return cur.fetchone()['id']


def get_all_events(limit: int = 100) -> List[Dict[str, Any]]:
    """Get all events"""
    query = "SELECT * FROM events ORDER BY created_at DESC LIMIT %s"
    return execute_query(query, (limit,))


def get_events_by_club(club: str, limit: int = 100) -> List[Dict[str, Any]]:
    """Get events by club Instagram handle"""
    query = "SELECT * FROM events WHERE club = %s ORDER BY start_at DESC LIMIT %s"
    return execute_query(query, (club, limit))
