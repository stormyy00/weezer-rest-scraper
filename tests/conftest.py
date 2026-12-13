"""
Tests run against a real Postgres that already has weezer's schema applied
(`bun run db:push` or `db:migrate` in the weezer repo). Point TEST_DATABASE_URL
at a throwaway database: the tests truncate job, alert, raw post and org tables.
"""

import os

import pytest

TEST_DB = os.getenv("TEST_DATABASE_URL")
if TEST_DB:
    os.environ["DATABASE_URL"] = TEST_DB
os.environ.setdefault("AUTH_ENABLED", "false")
os.environ.setdefault("INSTAGRAM_COOLDOWNS", "900,1800")
os.environ.setdefault("INSTAGRAM_HANDLE_DELAY", "0")

pytestmark = pytest.mark.skipif(not TEST_DB, reason="TEST_DATABASE_URL not set")


@pytest.fixture(autouse=True)
def clean_db():
    if not TEST_DB:
        pytest.skip("TEST_DATABASE_URL not set")
    from app.db import execute_update

    execute_update(
        "TRUNCATE scrape_job_items, scrape_job_logs, alerts, notification_rules, scrape_jobs, "
        "raw_posts, events, organizations RESTART IDENTITY CASCADE"
    )
    yield
