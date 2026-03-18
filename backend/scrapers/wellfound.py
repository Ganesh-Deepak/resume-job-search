"""
Wellfound (AngelList) Scraper — Hybrid (requests + Playwright)
Primary: requests-based (Next.js data extraction)
Secondary: Playwright (full JS rendering)
Tertiary: Google search fallback
"""
import asyncio
import logging
import json
import requests as req_lib
from bs4 import BeautifulSoup

from backend.scrapers.base import RawJob, RateLimiter, get_random_headers, clean_text, google_search_jobs, google_search_jobs_async

logger = logging.getLogger(__name__)
rate_limiter = RateLimiter(default_delay=5.0)

BASE_URL = "https://wellfound.com"


def _wellfound_headers():
    """Wellfound-specific headers."""
    headers = get_random_headers()
    headers.update({
        "Referer": "https://wellfound.com/",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
    })
    return headers


async def search_jobs(
    keywords: list[str],
    location: str = "India",
    experience: str = "0-3",
    max_pages: int = 2,
    days_ago: int = 7,
) -> list[RawJob]:
    """Search Wellfound — tries requests, then Playwright, then Google."""
    jobs = []

    for keyword in keywords:
        # Try 1: requests-based
        keyword_jobs = await asyncio.to_thread(
            _search_requests, keyword, location
        )

        # Try 2: Playwright
        if not keyword_jobs:
            logger.info(f"Wellfound requests got 0 for '{keyword}', trying Playwright")
            keyword_jobs = await _search_playwright(keyword, location)

        # Try 3: Google fallback (requests)
        if not keyword_jobs:
            logger.info(f"Wellfound Playwright also failed for '{keyword}', trying Google")
            keyword_jobs = await asyncio.to_thread(
                google_search_jobs, keyword, "wellfound.com", location, days_ago, "wellfound"
            )

        # Try 4: Google fallback via Playwright
        if not keyword_jobs:
            keyword_jobs = await google_search_jobs_async(keyword, "wellfound.com", location, days_ago, "wellfound")

        jobs.extend(keyword_jobs)

    logger.info(f"Wellfound total: {len(jobs)} jobs found")
    return jobs


def _search_requests(keyword: str, location: str) -> list[RawJob]:
    """Requests-based Wellfound scraping."""
    keyword_slug = keyword.lower().replace(" ", "-")
    urls_to_try = [
        f"{BASE_URL}/role/{keyword_slug}",
        f"{BASE_URL}/jobs/{keyword_slug}",
        f"{BASE_URL}/role/l/{keyword_slug}/india",
    ]

    for url in urls_to_try:
        try:
            rate_limiter.wait("wellfound.com")
            logger.debug(f"Wellfound requests: trying {url}")

            resp = req_lib.get(url, headers=_wellfound_headers(), timeout=15, allow_redirects=True)

            if resp.status_code == 200:
                page_jobs = _parse_results(resp.text)
                if page_jobs:
                    logger.info(f"Wellfound (requests): '{keyword}' via {url} -> {len(page_jobs)} jobs")
                    return page_jobs
            elif resp.status_code == 404:
                continue
            else:
                logger.debug(f"Wellfound: {url} returned {resp.status_code}")

        except req_lib.RequestException as e:
            logger.error(f"Wellfound request failed: {e}")
            continue

    return []


async def _search_playwright(keyword: str, location: str) -> list[RawJob]:
    """Playwright-based Wellfound scraping."""
    try:
        from backend.scrapers.browser import BrowserManager

        keyword_slug = keyword.lower().replace(" ", "-")
        urls_to_try = [
            f"{BASE_URL}/role/{keyword_slug}",
            f"{BASE_URL}/jobs/{keyword_slug}",
            f"{BASE_URL}/role/l/{keyword_slug}/india",
        ]

        for url in urls_to_try:
            context = None
            try:
                logger.debug(f"Wellfound Playwright: trying {url}")

                page, context = await BrowserManager.new_page()
                try:
                    await page.goto(url, wait_until="networkidle", timeout=45000)
                    try:
                        await page.wait_for_selector(
                            "div[data-test='StartupResult'], div[class*='jobListing'], "
                            "div[class*='JobCard'], script#__NEXT_DATA__",
                            timeout=15000,
                        )
                    except Exception:
                        await page.evaluate("window.scrollTo(0, document.body.scrollHeight / 2)")
                        await asyncio.sleep(2)

                    await asyncio.sleep(3)
                    html = await page.content()
                    logger.debug(f"Wellfound Playwright: got {len(html)} chars from {url}")
                finally:
                    await context.close()

                page_jobs = _parse_results(html)
                if page_jobs:
                    logger.info(f"Wellfound (Playwright): '{keyword}' -> {len(page_jobs)} jobs")
                    return page_jobs

                await asyncio.sleep(2)

            except Exception as e:
                logger.debug(f"Wellfound Playwright: {url} failed: {e}")
                if context:
                    try:
                        await context.close()
                    except Exception:
                        pass
                continue

    except ImportError:
        logger.warning("Playwright not available for Wellfound")
    except Exception as e:
        logger.error(f"Wellfound Playwright failed: {e}")

    return []


def _parse_results(html: str) -> list[RawJob]:
    """Parse Wellfound search results."""
    soup = BeautifulSoup(html, "lxml")
    jobs = []

    # --- Next.js data payload ---
    next_data = soup.find("script", id="__NEXT_DATA__")
    if next_data:
        try:
            data = json.loads(next_data.string)
            props = data.get("props", {}).get("pageProps", {})
            listings = (
                props.get("listings", []) or
                props.get("jobListings", []) or
                props.get("jobs", []) or
                props.get("results", []) or
                []
            )

            for listing in listings:
                if isinstance(listing, dict):
                    startup = listing.get("startup", {}) or listing.get("company", {}) or {}
                    loc = listing.get("locationNames", "")
                    if isinstance(loc, list):
                        loc = ", ".join(loc)
                    title = listing.get("title", "") or listing.get("name", "")
                    slug = listing.get("slug", "") or listing.get("id", "")

                    if title:
                        jobs.append(RawJob(
                            title=title,
                            company=startup.get("name", "Unknown") if isinstance(startup, dict) else "Unknown",
                            location=loc,
                            jd_text=clean_text(listing.get("description", "") or listing.get("body", "")),
                            apply_url=f"{BASE_URL}/jobs/{slug}" if slug else "",
                            salary=str(listing.get("compensation", "")) if listing.get("compensation") else "",
                            source="wellfound",
                        ))

            if jobs:
                return jobs
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            logger.debug(f"Failed to parse Wellfound Next.js data: {e}")

    # --- HTML cards fallback ---
    cards = (
        soup.select("div[data-test='StartupResult']") or
        soup.select("div.styles_jobListing__") or
        soup.select("div[class*='jobListing']") or
        soup.select("div[class*='JobCard']")
    )

    for card in cards:
        try:
            title_el = card.select_one("a[data-test='startup-link'], h2 a, a.styles_component__, a[class*='title']")
            if not title_el:
                continue

            title = clean_text(title_el.get_text())
            href = title_el.get("href", "")
            apply_url = f"{BASE_URL}{href}" if href.startswith("/") else href

            company_el = card.select_one("h2, .styles_startupName__, span[class*='company']")
            company = clean_text(company_el.get_text()) if company_el else "Unknown"

            loc_el = card.select_one("span.styles_location__, .location, span[class*='location']")
            location = clean_text(loc_el.get_text()) if loc_el else ""

            salary_el = card.select_one("span.styles_compensation__, .compensation, span[class*='salary']")
            salary = clean_text(salary_el.get_text()) if salary_el else ""

            jobs.append(RawJob(
                title=title, company=company, location=location,
                apply_url=apply_url, salary=salary, source="wellfound",
            ))

        except Exception as e:
            logger.debug(f"Failed to parse Wellfound card: {e}")
            continue

    return jobs
