"""
Scraper Orchestration Service — v2

Manages all available scrapers, runs them concurrently (async),
filters results by title relevance, deduplicates, and stores to DB.

All scrapers are now async — either natively (Playwright-based)
or wrapped in asyncio.to_thread (requests-based).
"""
import asyncio
import re
import logging
from datetime import datetime

from backend.db import get_db
from backend.scrapers.base import RawJob, normalize_url

logger = logging.getLogger(__name__)

# ============================================================
# Available scrapers registry (all async)
# ============================================================

SCRAPERS = {}


def _register_scrapers():
    """Lazily import and register all available scrapers."""
    if SCRAPERS:
        return

    from backend.scrapers import naukri, indeed, google_jobs, linkedin, wellfound, instahyre

    SCRAPERS["naukri"] = naukri.search_jobs
    SCRAPERS["indeed"] = indeed.search_jobs
    SCRAPERS["google_jobs"] = google_jobs.search_jobs
    SCRAPERS["linkedin"] = linkedin.search_jobs
    SCRAPERS["wellfound"] = wellfound.search_jobs
    SCRAPERS["instahyre"] = instahyre.search_jobs


# ============================================================
# Job Title Relevance Detection (v3 — fixed)
# ============================================================

# Positive PM title patterns — if ANY matches, the title is relevant
# All patterns use \b word boundaries (no ^ anchoring)
PM_TITLE_PATTERNS = [
    # Core Product Management — "product" + role word
    r"\bproduct\s*manager\b",
    r"\bproduct\s*owner\b",
    r"\bproduct\s*lead\b",
    r"\bproduct\s*head\b",
    r"\bproduct\s*director\b",
    r"\bproduct\s*analyst\b",
    r"\bproduct\s*strategist\b",
    r"\bproduct\s*consultant\b",
    r"\bproduct\s*specialist\b",
    r"\bproduct\s*evangelist\b",
    r"\bproduct\s*operations?\b",
    r"\bproduct\s*ops\b",
    r"\bproduct\s*marketing\b",

    # Seniority variants (explicit)
    r"\bassociate\s*product\s*manager\b",
    r"\bsenior\s*product\s*manager\b",
    r"\bsr\.?\s*product\s*manager\b",
    r"\blead\s*product\s*manager\b",
    r"\bprincipal\s*product\s*manager\b",
    r"\bstaff\s*product\s*manager\b",
    r"\bgroup\s*product\s*manager\b",
    r"\bjunior\s*product\s*manager\b",

    # Leadership
    r"\bvp\s*(?:of\s*)?product\b",
    r"\bhead\s*of\s*product\b",
    r"\bchief\s*product\s*officer\b",
    r"\bcpo\b",
    r"\bdirector.*\bproduct\b",

    # Specific PM types
    r"\btechnical\s*product\s*manager\b",
    r"\bgrowth\s*product\s*manager\b",
    r"\bdigital\s*product\s*(?:manager|owner)\b",
    r"\bplatform\s*product\s*manager\b",
    r"\bdata\s*product\s*manager\b",
    r"\bai\s*product\s*manager\b",
    r"\bb2[bc]\s*product\s*manager\b",
    r"\bsaas\s*product\s*manager\b",
    r"\bmobile\s*product\s*manager\b",
    r"\bfintech\s*product\s*manager\b",

    # Compound titles: "Manager, Product" / "Lead - Product"
    r"\bmanager[\s,\-–]+product\b",
    r"\blead[\s,\-–]+product\b",

    # APM abbreviation (strict word boundary)
    r"\bapm\b",
]

# Explicit rejections — high-confidence non-PM roles
# NO ^ anchors — these match ANYWHERE in the title using \b boundaries
REJECT_PATTERNS = [
    # Engineering
    r"\bsoftware\s*(?:engineer|developer|architect)\b",
    r"\bfrontend\s*(?:engineer|developer)\b",
    r"\bbackend\s*(?:engineer|developer)\b",
    r"\bfull\s*stack\s*(?:developer|engineer)\b",
    r"\bplatform\s*engineer\b",
    r"\bdevops\s*engineer\b",
    r"\b(?:site\s*reliability|sre)\b",
    r"\bdata\s*engineer\b",
    r"\bml\s*engineer\b",
    r"\bmachine\s*learning\s*engineer\b",
    r"\bengineering\s*manager\b",
    r"\b(?:cloud|infrastructure)\s*(?:engineer|architect)\b",
    r"\bembedded\s*(?:engineer|developer)\b",
    r"\b(?:network|system|database)\s*(?:admin|engineer)\b",

    # Data / ML / AI (without "product")
    r"\bdata\s*scientist\b",
    r"\bdata\s*analyst\b",

    # QA / Testing
    r"\bqa\s*(?:engineer|lead|manager|analyst)\b",
    r"\btest\s*(?:engineer|lead|manager)\b",
    r"\bsdet\b",

    # Design
    r"\b(?:ui|ux|ui/ux)\s*(?:designer|researcher)\b",
    r"\bgraphic\s*designer\b",

    # Sales / Marketing / HR / Finance (non-product)
    r"\bsales\s*(?:manager|executive|representative|lead)\b",
    r"\baccount\s*(?:manager|executive)\b",
    r"\b(?:hr|human\s*resources)\s*(?:manager|executive|generalist|business\s*partner)\b",
    r"\brecruit(?:er|ment)\b",
    r"\b(?:finance|accounting)\s*(?:manager|analyst)\b",
    r"\baccountant\b",
    r"\blegal\s*(?:counsel|advisor|manager)\b",

    # Support / Service
    r"\bcustomer\s*(?:support|service|success)\s*(?:manager|executive|lead)?\b",

    # Content / Social
    r"\b(?:content|social\s*media)\s*(?:manager|writer|strategist)\b",

    # IT / Security
    r"\b(?:cyber|information)\s*security\b",
    r"\bsecurity\s*engineer\b",

    # Dev roles (language-specific)
    r"\b(?:ios|android|react|java|python|node|golang|ruby)\s*(?:developer|engineer)\b",

    # Specific non-PM titles
    r"\bscrum\s*master\b",
    r"\bagile\s*coach\b",
    r"\bdelivery\s*manager\b",
    r"\bsupply\s*chain\s*manager\b",

    # Project Manager (without "product" — NOT the same as Product Manager)
    r"\bproject\s*manager\b",
]


def _is_title_relevant(title: str) -> bool:
    """
    Check if a job title is relevant to Product Management roles.

    Strategy (v3 — fixed):
    1. Check positive PM patterns first (fast accept for obvious PM roles)
    2. Check explicit rejections (fast fail for obvious non-PM roles)
    3. For ambiguous titles with "product", accept only if it's PM-adjacent
    4. Default: reject unknown titles to keep results clean
    """
    if not title:
        return False

    title_lower = title.lower().strip()

    # --- Step 1: Check positive PM patterns (highest priority) ---
    for pattern in PM_TITLE_PATTERNS:
        if re.search(pattern, title_lower):
            return True

    # --- Step 2: Check explicit rejections ---
    for pattern in REJECT_PATTERNS:
        if re.search(pattern, title_lower):
            # Exception: if "product" appears AND it's in a PM-like context
            # e.g. "Software Engineer - Product Team" might be relevant
            # But "Product Support Engineer" is NOT relevant
            if "product" in title_lower:
                # Check if "product" is near a PM-role word
                if re.search(r"\bproduct\s*(?:manager|owner|lead|head|director|analyst|strategist|ops|operations|marketing)\b", title_lower):
                    return True
            return False

    # --- Step 3: Hiring posts — always keep ---
    if "[hiring post]" in title_lower:
        return True

    # --- Step 4: "product" in title but no explicit PM pattern matched ---
    if "product" in title_lower:
        # Reject "production" false positives
        if re.search(r"\bproduction\b", title_lower):
            return False
        # Reject clearly non-PM "product" titles
        if re.search(r"\bproduct\s*(?:support|engineer|design|designer|photographer|marketing\s*(?:exec|specialist|analyst|coordinator))\b", title_lower):
            return False
        # Accept — likely PM-adjacent ("product" without being engineering/support/design)
        return True

    # --- Step 5: Default — reject unknown titles ---
    return False


def _dedup_jobs(jobs: list[RawJob]) -> list[RawJob]:
    """Deduplicate jobs by normalized URL or (title + company)."""
    seen_urls = set()
    seen_title_company = set()
    unique = []

    for job in jobs:
        # URL dedup
        if job.apply_url:
            norm_url = normalize_url(job.apply_url)
            if norm_url in seen_urls:
                continue
            seen_urls.add(norm_url)

        # Title + Company dedup (catches same job from different sources)
        key = (job.title.lower().strip(), job.company.lower().strip())
        if key in seen_title_company:
            continue
        seen_title_company.add(key)

        unique.append(job)

    return unique


# ============================================================
# Main Orchestrator
# ============================================================

async def run_scrapers(
    sources: list[str],
    keywords: list[str],
    location: str = "India",
    experience: str = "0-3",
    max_pages: int = 3,
    days_ago: int = 7,
) -> dict:
    """
    Run selected scrapers concurrently, filter, dedup, and store results.

    All scrapers are now async — they handle their own event loop integration
    (either native async for Playwright, or asyncio.to_thread for sync).

    args:
        sources: list of source names (e.g. ["linkedin", "naukri", "indeed"])
        keywords: search keywords
        location: target location
        experience: experience range string
        max_pages: max pages per keyword per source
        days_ago: how many days back to search (custom date filter)

    Returns:
        {"total_found": int, "relevant": int, "stored": int, "sources": dict}
    """
    _register_scrapers()

    # Validate sources
    valid_sources = [s for s in sources if s in SCRAPERS]
    if not valid_sources:
        logger.warning(f"No valid sources in {sources}. Available: {list(SCRAPERS.keys())}")
        return {"total_found": 0, "relevant": 0, "stored": 0, "sources": {}}

    logger.info(f"Starting scrape: sources={valid_sources}, keywords={keywords}, days_ago={days_ago}")

    # Run all scrapers concurrently
    tasks = []
    task_names = []

    for source in valid_sources:
        scraper_fn = SCRAPERS[source]
        task = asyncio.create_task(
            _run_single_scraper(scraper_fn, source, keywords, location, experience, max_pages, days_ago)
        )
        tasks.append(task)
        task_names.append(source)

    results = await asyncio.gather(*tasks, return_exceptions=True)

    # Aggregate results
    all_jobs = []
    source_counts = {}

    for source_name, result in zip(task_names, results):
        if isinstance(result, Exception):
            logger.error(f"Scraper {source_name} failed: {result}")
            source_counts[source_name] = {"found": 0, "error": str(result)}
        else:
            all_jobs.extend(result)
            source_counts[source_name] = {"found": len(result)}
            logger.info(f"  {source_name}: {len(result)} raw jobs")

    total_found = len(all_jobs)

    # Filter by title relevance
    relevant_jobs = [j for j in all_jobs if _is_title_relevant(j.title)]
    relevant_count = len(relevant_jobs)
    filtered_count = total_found - relevant_count

    # Log some rejected titles for debugging
    if filtered_count > 0:
        rejected = [j.title for j in all_jobs if not _is_title_relevant(j.title)][:10]
        logger.info(f"Title filtering: {total_found} raw -> {relevant_count} relevant ({filtered_count} filtered)")
        logger.debug(f"  Sample rejected titles: {rejected}")

    # Deduplicate
    unique_jobs = _dedup_jobs(relevant_jobs)
    dedup_removed = relevant_count - len(unique_jobs)
    logger.info(f"Dedup: {relevant_count} -> {len(unique_jobs)} ({dedup_removed} duplicates)")

    # Store to database
    stored_count = _store_jobs(unique_jobs)
    logger.info(f"Stored {stored_count} new jobs to database")

    return {
        "total_found": total_found,
        "relevant": relevant_count,
        "stored": stored_count,
        "sources": source_counts,
    }


async def _run_single_scraper(scraper_fn, source_name, keywords, location,
                               experience, max_pages, days_ago) -> list[RawJob]:
    """Run a single scraper with error handling."""
    try:
        results = await scraper_fn(
            keywords=keywords,
            location=location,
            experience=experience,
            max_pages=max_pages,
            days_ago=days_ago,
        )
        return results
    except Exception as e:
        logger.error(f"Scraper {source_name} threw: {e}", exc_info=True)
        return []


def _store_jobs(jobs: list[RawJob]) -> int:
    """Store jobs to database. Returns count of newly inserted jobs."""
    stored = 0
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with get_db() as conn:
        for job in jobs:
            try:
                # Check for duplicate (by URL or title+company)
                if job.apply_url:
                    existing = conn.execute(
                        "SELECT id FROM jobs WHERE apply_url = ?",
                        (job.apply_url,)
                    ).fetchone()
                    if existing:
                        continue

                existing = conn.execute(
                    "SELECT id FROM jobs WHERE title = ? AND company = ?",
                    (job.title, job.company)
                ).fetchone()
                if existing:
                    continue

                conn.execute("""
                    INSERT INTO jobs (title, company, location, date_posted, jd_text,
                                     apply_url, salary, source, experience_range, status, date_scraped)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?)
                """, (
                    job.title, job.company, job.location, job.date_posted,
                    job.jd_text, job.apply_url, job.salary, job.source,
                    job.experience_range, now,
                ))
                stored += 1

            except Exception as e:
                logger.debug(f"Failed to store job '{job.title}': {e}")
                continue

    return stored
