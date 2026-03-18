from pydantic import BaseModel
from typing import Optional


# --- Optimizer ---
class OptimizeRequest(BaseModel):
    jd_text: str
    cv_text: Optional[str] = None  # If None, uses master CV


class KeywordResult(BaseModel):
    keyword: str
    category: str  # matched | missing_applicable | missing_stretch
    importance: float  # 0-1 score


class OptimizeResponse(BaseModel):
    ats_score_before: float
    ats_score_after: float
    matched: list[str]
    missing_applicable: list[str]
    missing_stretch: list[str]
    total_jd_keywords: int
    keyword_details: list[KeywordResult]


class GenerateRequest(BaseModel):
    jd_text: str
    missing_keywords: list[str]
    cv_text: Optional[str] = None


class GenerateResponse(BaseModel):
    latex_source: str
    pdf_available: bool
    pdf_filename: Optional[str] = None
    tex_filename: Optional[str] = None
    changes_made: list[str]
    compilation_error: Optional[str] = None


# --- Jobs ---
class JobCreate(BaseModel):
    title: str
    company: str
    location: Optional[str] = None
    date_posted: Optional[str] = None
    jd_text: Optional[str] = None
    apply_url: Optional[str] = None
    salary: Optional[str] = None
    source: str
    experience_range: Optional[str] = None


class JobOut(BaseModel):
    id: int
    title: str
    company: str
    location: Optional[str] = None
    date_posted: Optional[str] = None
    date_scraped: Optional[str] = None
    jd_text: Optional[str] = None
    apply_url: Optional[str] = None
    salary: Optional[str] = None
    source: str
    experience_range: Optional[str] = None
    ats_score: Optional[float] = None
    status: str = "new"


class JobUpdate(BaseModel):
    status: Optional[str] = None
    ats_score: Optional[float] = None


# --- Applications ---
class ApplicationCreate(BaseModel):
    job_id: Optional[int] = None
    company: str
    role: str
    source: Optional[str] = None
    status: str = "Applied"
    score: Optional[float] = None
    resume_version: Optional[str] = None
    contact: Optional[str] = None
    notes: Optional[str] = None
    follow_up_date: Optional[str] = None


class ApplicationOut(BaseModel):
    id: int
    job_id: Optional[int] = None
    date_applied: Optional[str] = None
    status: str
    resume_version: Optional[str] = None
    score: Optional[float] = None
    contact: Optional[str] = None
    notes: Optional[str] = None
    follow_up_date: Optional[str] = None
    company: str
    role: str
    source: Optional[str] = None


class ApplicationUpdate(BaseModel):
    status: Optional[str] = None
    score: Optional[float] = None
    contact: Optional[str] = None
    notes: Optional[str] = None
    follow_up_date: Optional[str] = None
    resume_version: Optional[str] = None


# --- Scraper ---
class ScrapeRequest(BaseModel):
    sources: list[str] = ["naukri", "indeed", "google_jobs", "linkedin", "wellfound", "instahyre"]
    keywords: list[str] = ["product manager", "associate product manager", "APM"]
    location: str = "India"
    experience: str = "0-3"
    max_pages: int = 3
    days_ago: int = 7  # Only fetch jobs posted within this many days


class ScrapeStatus(BaseModel):
    task_id: str
    status: str  # running | completed | failed
    jobs_found: int = 0
    message: str = ""


# --- Stats ---
class DashboardStats(BaseModel):
    total_jobs: int
    total_applied: int
    total_interviews: int
    total_offers: int
    total_rejected: int
    response_rate: float
    jobs_by_source: dict[str, int]
    applications_by_status: dict[str, int]
