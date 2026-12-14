# UCR Events Extraction Pipeline

An intelligent event extraction system that scrapes Instagram posts from UC Riverside student organizations, extracts event information using OCR and LLM, and provides a REST API for management and monitoring.

## Features

- **Instagram Ingestion**: Automatically scrape posts from tracked student organization accounts
- **OCR & LLM Extraction**: Extract text from flyers and parse structured event data using AI
- **Organization Discovery**: Find new organizations via HighlanderLink scraping
- **Deduplication**: Intelligent detection of duplicate events across organizations
- **Queue Processing**: Async processing with retry logic and exponential backoff
- **R2 Storage**: Archive flyer images to Cloudflare R2
- **REST API**: Full control and monitoring via FastAPI endpoints


1. **Ingest**: Fetch recent posts from Instagram handles via Instaloader
2. **Process**: OCR text extraction → LLM event parsing → Deduplication → R2 upload
3. **Retry**: Retry failed posts with exponential backoff (5min → 30min → 1hr)
4. **Update**: Calculate organization statistics and cleanup

## Tech Stack

| Category | Technology |
|----------|------------|
| **Backend** | Python 3.13+, FastAPI |
| **Database** | PostgreSQL (Neon) |
| **Storage** | Cloudflare R2 (S3-compatible) |
| **OCR** | Tesseract |
| **LLM** | OpenRouter, Google Gemini |
| **Scraping** | Instaloader (Instagram), Playwright (HighlanderLink) |
| **Scheduling** | APScheduler |
| **Image Processing** | Pillow |

## Getting Started

### Prerequisites

- Python 3.13+
- PostgreSQL database
- Tesseract OCR (`brew install tesseract` on macOS)


### Environment Variables

Create a `.env` file with the following:

```env
# Database
DATABASE_URL=postgresql://user:pass@host/db

# LLM APIs
OPENROUTER_API_KEY=sk-or-v1-...
OPENROUTER_API_KEY_ALT=...
GEMINI_API_KEY=...

# Cloudflare R2 Storage
R2_ACCOUNT_ID=...
R2_ACCESS_KEY_ID=...
R2_SECRET_ACCESS_KEY=...
R2_BUCKET_NAME=flyers

# Processing Settings (optional)
ENABLE_BATCH_EXTRACTION=true
BATCH_EXTRACTION_SIZE=8
QUEUE_BATCH_SIZE=5
QUEUE_MAX_ATTEMPTS=3
SCHEDULER_INTERVAL_HOURS=24

# Instagram rate limits (optional)
INSTAGRAM_HANDLE_DELAY=2.5            # base wait between handles; actual wait is random 1x-2x
INSTAGRAM_COOLDOWNS=900,1800,3600     # pause lengths (s) after each rate limit; job fails after the last
INSTAGRAM_MAX_CONNECTION_ATTEMPTS=2

# Jobs / safety (optional)
JOB_POLL_SECONDS=5
ALLOW_CLEAR_ENDPOINT=false            # POST /api/clear wipes every table; local testing only
```

### Running

```bash
# Start the server
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```


## Jobs

Every scraper run is a tracked row in `scrape_jobs` (schema and migrations live in the
weezer repo: `src/db/schemas/jobs.ts`; run its migrations before starting this service).
One background thread runs jobs one at a time, so runs never overlap or block the API.

| Type | What it does | Params |
| --- | --- | --- |
| `instagram` | Fetch posts for chosen handles or every approved org | `handles`, `max_posts`, `days_back`, `run_pipeline` |
| `highlanderlink` | Discover orgs, backfill missing fields | `discover_new`, `rescrape_missing: ["instagram","profile_url"]` |
| `pipeline` | OCR + LLM over pending posts, then retry failures | `batch_size`, `whole_queue`, `retry_failed` |
| `retry` | Retry failed / rate-limited posts | none |

Endpoints (admin role required when `AUTH_ENABLED=true`):

- `POST /api/jobs` `{type, params}`, `GET /api/jobs`, `GET /api/jobs/{id}` (with logs, items, alerts)
- `POST /api/jobs/{id}/cancel`, `POST /api/jobs/{id}/rerun`
- `GET /api/scheduler`, `POST /api/scheduler/{id}/run-now|pause|resume` (pauses reset on restart)
- `/run`, `/run-all`, `/discover-orgs`, `/queue/retry` still work and now queue a job and return its id

**Instagram rate limits.** A 429 or "Please wait a few minutes" pauses the job at the
handle that was refused (that handle is retried, not skipped) and it resumes on its own after
15, 30, then 60 minutes. If it is still blocked after the last cooldown the job fails with a
`job_blocked` alert. Finishing any handle after a resume resets the cooldown ladder.

**Alerts** are rows in `alerts` (shown in the weezer notification bell): `job_succeeded`,
`job_partial`, `job_failed`, `rate_limited`, `job_blocked`. A row in `notification_rules`
with `in_app = false` mutes that kind.

### Test console

Open `http://localhost:8000/console` to try every endpoint (the list comes from
`/openapi.json`), start jobs, watch a job's live log and items, use the schedule
controls, and see insights (success rate, average duration and rate limits by job
type, and the handles that keep failing). The page has no login. When
`AUTH_ENABLED=true`, paste a bearer token in its header. Set `ENABLE_CONSOLE=false`
to hide it.

### Tests

```bash
# Needs a throwaway Postgres with weezer's schema applied (bun run db:push there)
TEST_DATABASE_URL=postgresql://... uv run pytest tests
```

CI (`.github/workflows/ci.yml`) runs on every PR and on pushes to `main`: `ruff check .` and `pylint --errors-only`, then a build check (install with uv, compile and import the app, `uv build`). The DB tests above are local only.
