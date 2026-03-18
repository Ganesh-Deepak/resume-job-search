"""
Module 3: Dashboard API Endpoints
- Application CRUD
- Dashboard stats
"""
from fastapi import APIRouter, HTTPException, Query
from typing import Optional

from backend.db import get_db
from backend.models import (
    ApplicationCreate, ApplicationOut, ApplicationUpdate, DashboardStats,
)

router = APIRouter()


@router.get("/applications", response_model=list[ApplicationOut])
async def list_applications(
    status: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """List all tracked applications."""
    query = "SELECT * FROM applications WHERE 1=1"
    params = []

    if status:
        query += " AND status = ?"
        params.append(status)

    query += " ORDER BY date_applied DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])

    with get_db() as conn:
        rows = conn.execute(query, params).fetchall()
        return [ApplicationOut(**dict(row)) for row in rows]


@router.post("/applications", response_model=ApplicationOut)
async def create_application(app: ApplicationCreate):
    """Create a new application entry."""
    with get_db() as conn:
        cursor = conn.execute(
            """INSERT INTO applications (job_id, company, role, source, status, score,
               resume_version, contact, notes, follow_up_date)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (app.job_id, app.company, app.role, app.source, app.status, app.score,
             app.resume_version, app.contact, app.notes, app.follow_up_date),
        )
        new_id = cursor.lastrowid

        # Also update job status if linked
        if app.job_id:
            conn.execute("UPDATE jobs SET status = 'applied' WHERE id = ?", (app.job_id,))

        row = conn.execute("SELECT * FROM applications WHERE id = ?", (new_id,)).fetchone()
        return ApplicationOut(**dict(row))


@router.get("/applications/{app_id}", response_model=ApplicationOut)
async def get_application(app_id: int):
    """Get a single application."""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Application not found")
        return ApplicationOut(**dict(row))


@router.patch("/applications/{app_id}")
async def update_application(app_id: int, update: ApplicationUpdate):
    """Update application status, notes, etc."""
    with get_db() as conn:
        row = conn.execute("SELECT id FROM applications WHERE id = ?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Application not found")

        updates = []
        params = []
        for field in ["status", "score", "contact", "notes", "follow_up_date", "resume_version"]:
            val = getattr(update, field, None)
            if val is not None:
                updates.append(f"{field} = ?")
                params.append(val)

        if updates:
            params.append(app_id)
            conn.execute(f"UPDATE applications SET {', '.join(updates)} WHERE id = ?", params)

    return {"ok": True}


@router.delete("/applications/{app_id}")
async def delete_application(app_id: int):
    """Delete an application entry."""
    with get_db() as conn:
        row = conn.execute("SELECT id FROM applications WHERE id = ?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Application not found")
        conn.execute("DELETE FROM applications WHERE id = ?", (app_id,))
    return {"ok": True}


@router.get("/stats", response_model=DashboardStats)
async def get_stats():
    """Get dashboard statistics."""
    with get_db() as conn:
        total_jobs = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]

        # Application stats
        apps = conn.execute("SELECT status, COUNT(*) as cnt FROM applications GROUP BY status").fetchall()
        apps_by_status = {row["status"]: row["cnt"] for row in apps}

        total_applied = sum(apps_by_status.values())
        total_interviews = apps_by_status.get("Interview", 0)
        total_offers = apps_by_status.get("Offer", 0)
        total_rejected = apps_by_status.get("Rejected", 0)
        response_rate = (
            ((total_interviews + total_offers + total_rejected) / total_applied * 100)
            if total_applied > 0 else 0.0
        )

        # Jobs by source
        sources = conn.execute("SELECT source, COUNT(*) as cnt FROM jobs GROUP BY source").fetchall()
        jobs_by_source = {row["source"]: row["cnt"] for row in sources}

    return DashboardStats(
        total_jobs=total_jobs,
        total_applied=total_applied,
        total_interviews=total_interviews,
        total_offers=total_offers,
        total_rejected=total_rejected,
        response_rate=round(response_rate, 1),
        jobs_by_source=jobs_by_source,
        applications_by_status=apps_by_status,
    )
