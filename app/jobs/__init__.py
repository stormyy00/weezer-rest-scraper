"""
Tracked scraper jobs.

Every scraper run (Instagram, HighlanderLink, LLM pipeline, retry) is a row in
`scrape_jobs`. A single background thread (JobRunner) picks queued jobs up one at
a time, so runs never overlap and never block the FastAPI event loop.

Tables are owned by the weezer repo (Drizzle schema + migrations). This package
only reads and writes rows.
"""
