"""
arq worker configuration and entry point.

Run with: arq worker.WorkerSettings

Concurrency is kept low to respect Gemini rate limits:
  - extraction tasks run 1 at a time (LLM rate limits)
  - storage tasks can run 3 at a time (R2 uploads are I/O-bound, no LLM)
"""
from arq.connections import RedisSettings

from app.config import Config
from app.tasks import ingest_handle, extract_post, store_event


class WorkerSettings:
    functions = [ingest_handle, extract_post, store_event]
    redis_settings = RedisSettings.from_dsn(Config.REDIS_URL)
    max_jobs = 1  # Keep at 1 to respect Gemini rate limits on extraction
    job_timeout = 300  # 5 minutes per job
    max_tries = Config.QUEUE_MAX_ATTEMPTS
    health_check_interval = 30
    retry_jobs = True
