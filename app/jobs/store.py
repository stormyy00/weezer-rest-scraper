"""
DB access for scrape_jobs, scrape_job_logs, scrape_job_items, alerts and
notification_rules. Schema lives in weezer (src/db/schemas/jobs.ts).
"""

import json
import logging
from typing import Any, Dict, List, Optional

from psycopg.types.json import Jsonb as _Jsonb

from app.db import execute_query, execute_update, get_db_connection

logger = logging.getLogger(__name__)


def Jsonb(value: Any) -> _Jsonb:
    """JSONB param that also accepts UUIDs and datetimes (stored as strings)."""
    return _Jsonb(value, dumps=lambda obj: json.dumps(obj, default=str))

JOB_TYPES = {"instagram", "highlanderlink", "pipeline", "retry"}
ACTIVE_STATUSES = ("queued", "running", "paused")
FINAL_STATUSES = ("succeeded", "partial", "failed", "cancelled")

_JSON_FIELDS = {"params", "cursor", "counts"}
_UPDATABLE = {
    "status",
    "params",
    "cursor",
    "counts",
    "progress_current",
    "progress_total",
    "cooldowns",
    "resume_at",
    "cancel_requested",
    "error",
    "started_at",
    "finished_at",
}


# ---------------------------------------------------------------- jobs ----
def create_job(
    job_type: str,
    params: Optional[Dict[str, Any]] = None,
    trigger: str = "manual",
    requested_by: Optional[str] = None,
    parent_job_id: Optional[str] = None,
) -> Dict[str, Any]:
    if job_type not in JOB_TYPES:
        raise ValueError(f"Unknown job type: {job_type}")
    rows = execute_query(
        """
        INSERT INTO scrape_jobs (type, status, trigger, requested_by, params, parent_job_id)
        VALUES (%s, 'queued', %s, %s, %s, %s)
        RETURNING *
        """,
        (job_type, trigger, requested_by, Jsonb(params or {}), parent_job_id),
    )
    return rows[0]


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    rows = execute_query("SELECT * FROM scrape_jobs WHERE id = %s", (job_id,))
    return rows[0] if rows else None


def list_jobs(
    status: Optional[str] = None,
    job_type: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> List[Dict[str, Any]]:
    where, params = [], []
    if status:
        where.append("status = %s")
        params.append(status)
    if job_type:
        where.append("type = %s")
        params.append(job_type)
    sql = "SELECT * FROM scrape_jobs"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC LIMIT %s OFFSET %s"
    params.extend([limit, offset])
    return execute_query(sql, tuple(params))


def update_job(job_id: str, **fields: Any) -> None:
    sets, params = ["updated_at = NOW()"], []
    for key, value in fields.items():
        if key not in _UPDATABLE:
            raise ValueError(f"Cannot update scrape_jobs.{key}")
        if key in _JSON_FIELDS and value is not None:
            value = Jsonb(value)
        sets.append(f"{key} = %s")
        params.append(value)
    params.append(job_id)
    execute_update(f"UPDATE scrape_jobs SET {', '.join(sets)} WHERE id = %s", tuple(params))


def claim_next_job() -> Optional[Dict[str, Any]]:
    """
    Atomically take the oldest runnable job: queued, or paused with resume_at
    passed. Marks it running. Returns None if nothing is due.
    """
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE scrape_jobs SET
                    status = 'running',
                    started_at = COALESCE(started_at, NOW()),
                    resume_at = NULL,
                    updated_at = NOW()
                WHERE id = (
                    SELECT id FROM scrape_jobs
                    WHERE (status = 'queued')
                       OR (status = 'paused' AND resume_at IS NOT NULL AND resume_at <= NOW())
                    ORDER BY created_at
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                RETURNING *
                """
            )
            return cur.fetchone()


def is_cancel_requested(job_id: str) -> bool:
    rows = execute_query("SELECT cancel_requested FROM scrape_jobs WHERE id = %s", (job_id,))
    return bool(rows and rows[0]["cancel_requested"])


def request_cancel(job_id: str) -> Optional[Dict[str, Any]]:
    """
    Queued/paused jobs are cancelled immediately. Running jobs get a flag and
    stop at their next checkpoint.
    """
    rows = execute_query(
        """
        UPDATE scrape_jobs SET
            cancel_requested = TRUE,
            status = CASE WHEN status IN ('queued', 'paused') THEN 'cancelled' ELSE status END,
            finished_at = CASE WHEN status IN ('queued', 'paused') THEN NOW() ELSE finished_at END,
            resume_at = CASE WHEN status IN ('queued', 'paused') THEN NULL ELSE resume_at END,
            updated_at = NOW()
        WHERE id = %s AND status IN ('queued', 'running', 'paused')
        RETURNING *
        """,
        (job_id,),
    )
    return rows[0] if rows else None


def fail_interrupted_jobs() -> int:
    """Jobs left 'running' by a crash or restart can never finish; mark them failed."""
    rows = execute_query(
        """
        UPDATE scrape_jobs SET status = 'failed', finished_at = NOW(), updated_at = NOW(),
            error = 'Interrupted: the scraper restarted while this job was running'
        WHERE status = 'running'
        RETURNING id, type
        """
    )
    return len(rows)


def has_active_job(job_type: str) -> bool:
    rows = execute_query(
        "SELECT 1 FROM scrape_jobs WHERE type = %s AND status IN ('queued','running','paused') LIMIT 1",
        (job_type,),
    )
    return bool(rows)


# ---------------------------------------------------------------- logs ----
def insert_logs(job_id: str, rows: List[tuple]) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO scrape_job_logs (job_id, level, message) VALUES (%s, %s, %s)",
                [(job_id, level, message) for level, message in rows],
            )


def get_logs(job_id: str, limit: int = 500) -> List[Dict[str, Any]]:
    return execute_query(
        "SELECT * FROM scrape_job_logs WHERE job_id = %s ORDER BY id LIMIT %s",
        (job_id, limit),
    )


# --------------------------------------------------------------- items ----
def insert_item(
    job_id: str,
    kind: str,
    action: str,
    entity_id: Optional[str] = None,
    label: Optional[str] = None,
    detail: Optional[str] = None,
) -> None:
    execute_update(
        """
        INSERT INTO scrape_job_items (job_id, kind, entity_id, label, action, detail)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (job_id, kind, str(entity_id) if entity_id is not None else None, label, action, detail),
    )


def get_items(job_id: str, limit: int = 1000) -> List[Dict[str, Any]]:
    return execute_query(
        "SELECT * FROM scrape_job_items WHERE job_id = %s ORDER BY id LIMIT %s",
        (job_id, limit),
    )


# -------------------------------------------------------------- alerts ----
def alert_enabled(kind: str) -> bool:
    rows = execute_query("SELECT in_app FROM notification_rules WHERE kind = %s", (kind,))
    return rows[0]["in_app"] if rows else True


def create_alert(
    kind: str,
    title: str,
    body: Optional[str] = None,
    severity: str = "info",
    job_id: Optional[str] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    if not alert_enabled(kind):
        return None
    rows = execute_query(
        """
        INSERT INTO alerts (kind, severity, title, body, job_id, meta)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING *
        """,
        (kind, severity, title, body, job_id, Jsonb(meta or {})),
    )
    return rows[0]


def get_job_alerts(job_id: str) -> List[Dict[str, Any]]:
    return execute_query(
        "SELECT * FROM alerts WHERE job_id = %s ORDER BY created_at DESC", (job_id,)
    )
