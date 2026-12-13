import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.config import Config
from app.db import execute_query, execute_update
from app.exceptions import InstagramRateLimitError
from app.jobs import store
from app.jobs.runner import JobRunner


def _org(name, handle, status=1):
    org_id = str(uuid.uuid4())
    execute_update(
        """INSERT INTO organizations (id, name, instagram_handle, status, socials, source)
           VALUES (%s, %s, %s, %s, '{}'::jsonb, 'manual')""",
        (org_id, name, handle, status),
    )
    return org_id


class FakeIngester:
    """Stands in for InstagramIngester; rate-limits the handles listed in `blocked`."""

    blocked: set = set()
    calls: list = []

    def fetch_posts_from_handle(self, handle, max_posts=3, days_back=3):
        FakeIngester.calls.append(handle)
        if handle in FakeIngester.blocked:
            raise InstagramRateLimitError(handle, "401 Please wait a few minutes")
        return []


@pytest.fixture
def fake_instagram(monkeypatch):
    import app.ingest.instagram as ig

    FakeIngester.blocked = set()
    FakeIngester.calls = []
    monkeypatch.setattr(ig, "InstagramIngester", FakeIngester)
    monkeypatch.setattr(ig, "handle_delay", lambda: 0)
    return FakeIngester


def _run_next(runner):
    job = store.claim_next_job()
    assert job is not None
    runner.run_job(job)
    return store.get_job(str(job["id"]))


def test_instagram_job_succeeds_and_records_items(fake_instagram):
    _org("Alpha Club", "alpha")
    _org("Beta Club", "beta")
    _org("Pending Club", "pending", status=0)
    job = store.create_job("instagram", {})
    done = _run_next(JobRunner())

    assert done["status"] == "succeeded"
    assert fake_instagram.calls == ["alpha", "beta"]
    assert done["progress_current"] == 2 and done["progress_total"] == 2
    assert done["counts"]["handles_scraped"] == 2
    items = store.get_items(str(job["id"]))
    assert [i["action"] for i in items] == ["scraped", "scraped"]
    alerts = store.get_job_alerts(str(job["id"]))
    assert [a["kind"] for a in alerts] == ["job_succeeded"]
    assert store.get_logs(str(job["id"])), "app.* log lines should be copied into the job log"


def test_rate_limit_pauses_then_resumes_at_same_handle(fake_instagram):
    for name, handle in [("A", "a"), ("B", "b"), ("C", "c")]:
        _org(name, handle)
    fake_instagram.blocked = {"b"}
    job = store.create_job("instagram", {})
    jid = str(job["id"])
    runner = JobRunner()

    paused = _run_next(runner)
    assert paused["status"] == "paused"
    assert paused["cursor"]["next_index"] == 1  # b, not c
    assert paused["cooldowns"] == 1  # first cooldown (15 min) used
    assert paused["resume_at"] > datetime.now(timezone.utc) + timedelta(seconds=800)
    kinds = [a["kind"] for a in store.get_job_alerts(jid)]
    assert kinds == ["rate_limited"]

    # Not due yet
    assert store.claim_next_job() is None

    # Cooldown passes, Instagram lets us back in
    fake_instagram.blocked = set()
    execute_update("UPDATE scrape_jobs SET resume_at = NOW() - INTERVAL '1 second' WHERE id = %s", (jid,))
    done = _run_next(runner)
    assert done["status"] == "succeeded"
    assert fake_instagram.calls == ["a", "b", "b", "c"]
    actions = [(i["label"], i["action"]) for i in store.get_items(jid)]
    assert ("B", "rate_limited") in actions and ("B", "scraped") in actions


def test_rate_limit_gives_up_after_last_cooldown(fake_instagram):
    _org("A", "a")
    fake_instagram.blocked = {"a"}
    job = store.create_job("instagram", {})
    jid = str(job["id"])
    runner = JobRunner()

    for expected_cooldowns in (1, 2):
        paused = _run_next(runner)
        assert paused["status"] == "paused"
        assert paused["cooldowns"] == expected_cooldowns
        execute_update("UPDATE scrape_jobs SET resume_at = NOW() - INTERVAL '1 second' WHERE id = %s", (jid,))

    failed = _run_next(runner)
    assert failed["status"] == "failed"
    assert "Still blocked" in failed["error"]
    kinds = [a["kind"] for a in store.get_job_alerts(jid)]
    assert kinds.count("rate_limited") == 2 and "job_blocked" in kinds


def test_specific_handles_and_child_pipeline(fake_instagram):
    _org("Alpha", "alpha")
    job = store.create_job("instagram", {"handles": ["@alpha", "unknown"], "run_pipeline": True})
    done = _run_next(JobRunner())
    assert done["status"] == "succeeded"
    assert fake_instagram.calls == ["alpha", "unknown"]
    children = execute_query("SELECT * FROM scrape_jobs WHERE parent_job_id = %s", (job["id"],))
    assert len(children) == 1 and children[0]["type"] == "pipeline"


def test_cancel_queued_and_running(fake_instagram):
    queued = store.create_job("retry", {})
    assert store.request_cancel(str(queued["id"]))["status"] == "cancelled"
    assert store.claim_next_job() is None

    _org("A", "a")
    job = store.create_job("instagram", {})
    claimed = store.claim_next_job()
    store.request_cancel(str(claimed["id"]))  # flag only; it's running
    assert store.get_job(str(job["id"]))["status"] == "running"
    JobRunner().run_job(claimed)
    assert store.get_job(str(job["id"]))["status"] == "cancelled"
    assert fake_instagram.calls == []


def test_failure_creates_alert(monkeypatch):
    from app.jobs import handlers

    def boom(ctx):
        raise RuntimeError("OCR binary missing")

    monkeypatch.setitem(handlers.HANDLERS, "retry", boom)
    import app.jobs.runner as r

    monkeypatch.setattr(r, "HANDLERS", handlers.HANDLERS)
    job = store.create_job("retry", {})
    done = _run_next(JobRunner())
    assert done["status"] == "failed" and "OCR binary missing" in done["error"]
    assert [a["kind"] for a in store.get_job_alerts(str(job["id"]))] == ["job_failed"]


def test_notification_rule_can_mute_alerts(monkeypatch):
    execute_update("INSERT INTO notification_rules (kind, in_app) VALUES ('job_succeeded', false)")
    from app.jobs import handlers

    monkeypatch.setitem(handlers.HANDLERS, "retry", lambda ctx: {})
    job = store.create_job("retry", {})
    _run_next(JobRunner())
    assert store.get_job_alerts(str(job["id"])) == []


def test_interrupted_jobs_fail_on_startup():
    job = store.create_job("retry", {})
    store.claim_next_job()
    assert store.fail_interrupted_jobs() == 1
    assert store.get_job(str(job["id"]))["status"] == "failed"


def test_raw_post_insert_is_tagged_with_job():
    from app.jobs.context import JobContext, current_job
    from app.memory import RawPost, add_raw_post

    _org("Alpha", "alpha")
    job = store.create_job("instagram", {})
    ctx = JobContext(job)
    token = current_job.set(ctx)
    try:
        post = RawPost(
            id="ig_alpha_XYZ", platform="instagram", handle=["alpha"], caption="Club night",
            media_urls=[], posted_at=datetime.now(timezone.utc),
            raw={"shortcode": "XYZ", "post_url": "https://instagram.com/p/XYZ"},
        )
        add_raw_post(post)
        add_raw_post(post)  # duplicate
    finally:
        current_job.reset(token)
    rows = execute_query("SELECT job_id FROM raw_posts")
    assert len(rows) == 1 and str(rows[0]["job_id"]) == str(job["id"])
    assert [i["action"] for i in store.get_items(str(job["id"]))] == ["created", "skipped"]
