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
```

### Running

```bash
# Start the server
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```
