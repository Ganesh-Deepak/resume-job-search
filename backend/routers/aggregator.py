"""
Module 2: Job Aggregator API Endpoints — v2
- POST /scrape — trigger job scraping (with custom date range support)
- GET /jobs — paginated job feed with filters (including date filter)
- GET /jobs/{id} — single job with full JD
- PATCH /jobs/{id} — update job status
- DELETE /jobs/old — purge old jobs
"""
import uuid
import logging
from fastapi import APIRouter, HTTPException, Query, BackgroundTasks
from typing import Optional

from backend.db import get_db
from backend.models import (
    ScrapeRequest, ScrapeStatus, JobOut, JobUpdate,
)
from backend.services.scraper import run_scrapers
from backend.services.nlp import quick_ats_score
from backend.services.latex import read_master_cv

router = APIRouter()
logger = logging.getLogger(__name__)

# In-memory task tracking (simple approach for single-process app)
_scrape_tasks: dict[str, ScrapeStatus] = {}


async def _scrape_background(task_id: str, req: ScrapeRequest):
    """Background task to run scrapers and auto-score results."""
    try:
        _scrape_tasks[task_id] = ScrapeStatus(
            task_id=task_id, status="running", jobs_found=0, message="Scraping in progress..."
        )

        # Call run_scrapers with individual arguments (new async API)
        result = await run_scrapers(
            sources=req.sources,
            keywords=req.keywords,
            location=req.location,
            experience=req.experience,
            max_pages=req.max_pages,
            days_ago=req.days_ago,
        )

        jobs_found = result.get("stored", 0)
        total_found = result.get("total_found", 0)
        relevant = result.get("relevant", 0)

        # Auto-score new jobs against master CV
        cv_text = read_master_cv()
        scored = 0
        with get_db() as conn:
            rows = conn.execute(
                "SELECT id, jd_text FROM jobs WHERE ats_score IS NULL AND jd_text IS NOT NULL"
            ).fetchall()
            for row in rows:
                try:
                    score = quick_ats_score(row["jd_text"], cv_text)
                    conn.execute("UPDATE jobs SET ats_score = ? WHERE id = ?", (score, row["id"]))
                    scored += 1
                except Exception as e:
                    logger.debug(f"ATS scoring failed for job {row['id']}: {e}")

        _scrape_tasks[task_id] = ScrapeStatus(
            task_id=task_id,
            status="completed",
            jobs_found=jobs_found,
            message=f"Found {total_found} raw, {relevant} relevant, stored {jobs_found} new jobs. Scored {scored} against your CV.",
        )
    except Exception as e:
        logger.error(f"Scrape task {task_id} failed: {e}", exc_info=True)
        _scrape_tasks[task_id] = ScrapeStatus(
            task_id=task_id, status="failed", jobs_found=0, message=str(e)
        )


@router.post("/scrape", response_model=ScrapeStatus)
async def trigger_scrape(req: ScrapeRequest, background_tasks: BackgroundTasks):
    """Trigger job scraping across selected sources. Returns immediately with a task ID."""
    task_id = str(uuid.uuid4())[:8]
    logger.info(f"Starting scrape task {task_id}: sources={req.sources}, keywords={req.keywords}, days_ago={req.days_ago}")
    background_tasks.add_task(_scrape_background, task_id, req)
    return ScrapeStatus(task_id=task_id, status="running", message="Scraping started...")


@router.get("/scrape/status/{task_id}", response_model=ScrapeStatus)
async def scrape_status(task_id: str):
    """Check the status of a scrape task."""
    if task_id not in _scrape_tasks:
        raise HTTPException(404, "Task not found")
    return _scrape_tasks[task_id]


@router.get("/jobs", response_model=list[JobOut])
async def list_jobs(
    source: Optional[str] = None,
    status: Optional[str] = None,
    sort: str = Query("date_scraped", pattern="^(date_scraped|ats_score|date_posted|company)$"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    search: Optional[str] = None,
    max_age_days: Optional[int] = Query(None, ge=1, le=365, description="Only show jobs scraped within this many days"),
):
    """List jobs with filtering, sorting, pagination, and date filtering."""
    query = "SELECT * FROM jobs WHERE 1=1"
    params = []

    # Date filter — only show jobs scraped within max_age_days
    if max_age_days is not None:
        query += " AND date_scraped >= datetime('now', ?)"
        params.append(f"-{max_age_days} days")

    if source:
        query += " AND source = ?"
        params.append(source)
    if status:
        query += " AND status = ?"
        params.append(status)
    if search:
        query += " AND (title LIKE ? OR company LIKE ? OR jd_text LIKE ?)"
        params.extend([f"%{search}%"] * 3)

    query += f" ORDER BY {sort} {order} LIMIT ? OFFSET ?"
    params.extend([limit, offset])

    with get_db() as conn:
        rows = conn.execute(query, params).fetchall()
        return [JobOut(**dict(row)) for row in rows]


@router.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: int):
    """Get a single job with full JD text."""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Job not found")
        return JobOut(**dict(row))


@router.patch("/jobs/{job_id}")
async def update_job(job_id: int, update: JobUpdate):
    """Update job status or ATS score."""
    with get_db() as conn:
        row = conn.execute("SELECT id FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Job not found")

        updates = []
        params = []
        if update.status is not None:
            updates.append("status = ?")
            params.append(update.status)
        if update.ats_score is not None:
            updates.append("ats_score = ?")
            params.append(update.ats_score)

        if updates:
            params.append(job_id)
            conn.execute(f"UPDATE jobs SET {', '.join(updates)} WHERE id = ?", params)

    return {"ok": True}


@router.delete("/jobs/old")
async def delete_old_jobs(
    older_than_days: int = Query(30, ge=1, le=365, description="Delete jobs scraped more than N days ago"),
):
    """Purge old jobs from the database."""
    with get_db() as conn:
        result = conn.execute(
            "DELETE FROM jobs WHERE date_scraped < datetime('now', ?) AND status NOT IN ('queued', 'applied')",
            (f"-{older_than_days} days",)
        )
        deleted = result.rowcount
    logger.info(f"Purged {deleted} old jobs (older than {older_than_days} days)")
    return {"deleted": deleted, "message": f"Deleted {deleted} jobs older than {older_than_days} days"}
