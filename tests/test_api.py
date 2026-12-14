import asyncio

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.auth import require_admin
from app.jobs import store


@pytest.fixture
def client():
    # No `with` block, so the app lifespan (scheduler + job runner threads) does not start;
    # tests drive jobs by hand.
    import main

    return TestClient(main.app)


def test_require_admin_rejects_non_admin():
    with pytest.raises(HTTPException) as e:
        asyncio.run(require_admin({"sub": "u1", "role": "user"}))
    assert e.value.status_code == 403
    assert asyncio.run(require_admin({"sub": "u1", "role": "admin"}))["role"] == "admin"


def test_create_list_get_cancel_rerun(client):
    r = client.post("/api/jobs", json={"type": "instagram", "params": {"handles": ["alpha"], "max_posts": 2}})
    assert r.status_code == 202, r.text
    jid = r.json()["id"]
    assert client.get("/api/jobs").json()[0]["id"] == jid
    detail = client.get(f"/api/jobs/{jid}").json()
    assert detail["params"]["handles"] == ["alpha"] and detail["logs"] == []
    assert client.post(f"/api/jobs/{jid}/cancel").json()["status"] == "cancelled"
    assert client.post(f"/api/jobs/{jid}/cancel").status_code == 409
    rerun = client.post(f"/api/jobs/{jid}/rerun").json()
    assert rerun["id"] != jid and rerun["params"] == detail["params"]


def test_validation(client):
    assert client.post("/api/jobs", json={"type": "nope"}).status_code == 400
    assert client.post("/api/jobs", json={"type": "instagram", "params": {"handles": "alpha"}}).status_code == 400
    assert client.post("/api/jobs", json={"type": "highlanderlink", "params": {"rescrape_missing": ["x"]}}).status_code == 400
    assert client.post("/api/discover-orgs", json={"rescrape_missing": "instagram"}).status_code == 400


def test_legacy_endpoints_queue_jobs(client):
    assert store.get_job(client.post("/api/run").json()["job_id"])["type"] == "pipeline"
    assert store.get_job(client.post("/api/run?skip_ingestion=false").json()["job_id"])["type"] == "instagram"
    assert client.post("/api/run-all").status_code == 202
    assert store.get_job(client.post("/api/queue/retry").json()["job_id"])["type"] == "retry"
    assert store.get_job(client.post("/api/discover-orgs", json={}).json()["job_id"])["type"] == "highlanderlink"


def test_clear_is_disabled_by_default(client):
    assert client.post("/api/clear").status_code == 403


def test_scheduler_lists_all_jobs_and_controls(client):
    import app.scheduler as sch

    sch.start_scheduler()
    try:
        status = client.get("/api/scheduler").json()
        assert {j["id"] for j in status["jobs"]} == {"agent_pipeline", "org_discovery"}
        assert client.post("/api/scheduler/org_discovery/pause").json()["paused"] is True
        assert client.post("/api/scheduler/org_discovery/resume").json()["paused"] is False
        job = client.post("/api/scheduler/org_discovery/run-now").json()
        assert job["type"] == "highlanderlink" and job["trigger"] == "manual"
        assert client.post("/api/scheduler/org_discovery/run-now").status_code == 409
        assert client.post("/api/scheduler/nope/pause").status_code == 404
    finally:
        sch.stop_scheduler()


def test_console_and_insights(client):
    r = client.get("/console")
    assert r.status_code == 200 and "Scraper console" in r.text
    client.post("/api/jobs", json={"type": "retry"})
    ins = client.get("/api/jobs/insights?days=7").json()
    assert ins["by_type"][0]["type"] == "retry" and ins["by_type"][0]["active"] == 1
    assert client.get("/api/alerts").json() == []
