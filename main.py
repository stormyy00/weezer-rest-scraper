from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
import logging

from app.config import Config
from app.scheduler import start_scheduler, stop_scheduler

# Configure logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifespan event handler for startup/shutdown"""
    # Startup
    logging.info("Starting up application...")

    # Organizations are sourced from the database
    from app.memory import sync_organizations_from_config

    sync_organizations_from_config()

    # Background job runner: picks up queued/paused jobs from scrape_jobs
    from app.jobs.runner import runner

    runner.start()

    # Scheduler only queues jobs; the runner does the work
    start_scheduler()
    yield
    # Shutdown
    logging.info("Shutting down application...")
    stop_scheduler()
    runner.stop()


app = FastAPI(
    title="DJ Event Extractor API",
    description="Extract structured event data from Instagram posts",
    version="0.1.0",
    lifespan=lifespan,
)

# CORS middleware — allows the TanStack Start frontend to call the API
app.add_middleware(
    CORSMiddleware,
    allow_origins=[Config.FRONTEND_URL],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Public health check (outside protected router)
@app.get("/api/")
async def health_check():
    """Health check endpoint (always public, no auth required)"""
    return {"status": "healthy", "service": "Highlander Events API", "version": "0.1.0"}


# Test console: a single static page for trying endpoints and watching jobs.
# The page itself has no auth; the API calls it makes go through the normal
# /api auth (paste a token in the page header when AUTH_ENABLED=true).
# Set ENABLE_CONSOLE=false to hide it in production.
from pathlib import Path
from fastapi.responses import FileResponse

_CONSOLE = Path(__file__).parent / "app" / "static" / "console.html"


@app.get("/console", include_in_schema=False)
async def console():
    if not Config.ENABLE_CONSOLE:
        from fastapi import HTTPException

        raise HTTPException(status_code=404)
    return FileResponse(_CONSOLE)


# Import and mount protected routes
from app import routes

app.include_router(routes.router, prefix="/api")

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
