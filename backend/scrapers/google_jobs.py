"""
Google Jobs Scraper via SerpAPI or direct Google search.
No Playwright needed — SerpAPI returns structured JSON and direct Google search works with requests.
"""
import asyncio
import logging
import json
import requests
from bs4 import BeautifulSoup

from backend.config import SERPAPI_KEY
from backend.scrapers.base import RawJob, RateLimiter, get_random_headers, clean_text

logger = logging.getLogger(__name__)
rate_limiter = RateLimiter(default_delay=5.0)

SERPAPI_URL = "https://serpapi.com/search"


def _days_to_serpapi_chip(days_ago: int) -> str:
    """Convert days_ago to SerpAPI's date filter chip."""
    if days_ago <= 1:
        return "date_posted:today"
    elif days_ago <= 3:
        return "date_posted:3days"
    elif days_ago <= 7:
        return "date_posted:week"
    else:
        return "date_posted:month"


async def search_jobs(
    keywords: list[str],
    location: str = "India",
    experience: str = "0-3",
    max_pages: int = 1,
    days_ago: int = 7,
) -> list[RawJob]:
    """Search Google Jobs via SerpAPI or direct Google scraping."""
    if SERPAPI_KEY:
        return await asyncio.to_thread(
            _search_via_serpapi, keywords, location, experience, max_pages, days_ago
        )
    else:
        logger.info("No SERPAPI_KEY set — using direct Google Jobs scraping")
        return await asyncio.to_thread(
            _search_via_google, keywords, location, days_ago
        )


def _search_via_serpapi(keywords, location, experience, max_pages, days_ago) -> list[RawJob]:
    """Search Google Jobs via SerpAPI (free tier: 100/month)."""
    jobs = []
    date_chip = _days_to_serpapi_chip(days_ago)

    for keyword in keywords:
        for page in range(max_pages):
            try:
                params = {
                    "engine": "google_jobs",
                    "q": f"{keyword}",
                    "location": location,
                    "api_key": SERPAPI_KEY,
                    "hl": "en",
                    "start": page * 10,
                    "chips": date_chip,
                }

                resp = requests.get(SERPAPI_URL, params=params, timeout=20)
                if resp.status_code != 200:
                    logger.warning(f"SerpAPI returned {resp.status_code}")
                    break

                data = resp.json()
                results = data.get("jobs_results", [])

                if not results:
                    break

                for item in results:
                    jobs.append(_parse_serpapi_result(item))

                logger.info(f"Google Jobs (SerpAPI): '{keyword}' → {len(results)} jobs")

            except requests.RequestException as e:
                logger.error(f"SerpAPI request failed: {e}")
                break

    logger.info(f"Google Jobs total: {len(jobs)} jobs found")
    return jobs


def _search_via_google(keywords, location, days_ago) -> list[RawJob]:
    """Fallback: Search Google directly for job postings."""
    jobs = []

    for keyword in keywords:
        try:
            rate_limiter.wait("google.com")

            # Use multiple query patterns for broader coverage
            queries = [
                f'"{keyword}" jobs {location}',
                f'{keyword} hiring {location} site:linkedin.com/jobs OR site:naukri.com',
            ]

            for query in queries:
                params = {
                    "q": query,
                    "num": 15,
                    "tbs": f"qdr:d{days_ago}",
                }

                resp = requests.get(
                    "https://www.google.com/search",
                    params=params,
                    headers=get_random_headers(),
                    timeout=15,
                )

                if resp.status_code != 200:
                    logger.warning(f"Google search returned {resp.status_code}")
                    continue

                soup = BeautifulSoup(resp.text, "lxml")
                results = soup.select("div.g") or soup.select("div[data-sokoban-container]")

                for result in results:
                    try:
                        link_el = result.select_one("a[href]")
                        if not link_el:
                            continue

                        href = link_el.get("href", "")
                        if "/url?q=" in href:
                            href = href.split("/url?q=")[1].split("&")[0]

                        title_el = result.select_one("h3")
                        title_text = clean_text(title_el.get_text()) if title_el else ""

                        snippet_el = result.select_one("div.VwiC3b, span.aCOpRe")
                        snippet = clean_text(snippet_el.get_text()) if snippet_el else ""

                        company = "Unknown"
                        if " - " in title_text:
                            parts = title_text.split(" - ")
                            title_text = parts[0].strip()
                            company = parts[1].strip() if len(parts) > 1 else "Unknown"

                        if title_text:
                            jobs.append(RawJob(
                                title=title_text,
                                company=company,
                                location=location,
                                jd_text=snippet,
                                apply_url=href,
                                source="google_jobs",
                            ))

                    except Exception as e:
                        logger.debug(f"Failed to parse Google result: {e}")
                        continue

                rate_limiter.wait("google.com", delay=3.0)

            logger.info(f"Google Jobs (direct): '{keyword}' → {len(jobs)} jobs")

        except requests.RequestException as e:
            logger.error(f"Google search failed: {e}")
            continue

    return jobs


def _parse_serpapi_result(item: dict) -> RawJob:
    """Parse a SerpAPI Google Jobs result."""
    salary = ""
    detected_extensions = item.get("detected_extensions", {})
    if detected_extensions.get("salary"):
        salary = detected_extensions["salary"]

    apply_url = ""
    apply_options = item.get("apply_options", [])
    if apply_options:
        apply_url = apply_options[0].get("link", "")

    location = item.get("location", "")

    return RawJob(
        title=item.get("title", ""),
        company=item.get("company_name", "Unknown"),
        location=location,
        date_posted=detected_extensions.get("posted_at", ""),
        jd_text=clean_text(item.get("description", "")),
        apply_url=apply_url,
        salary=salary,
        source="google_jobs",
    )
