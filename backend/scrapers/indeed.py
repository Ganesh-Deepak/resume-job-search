"""
Indeed India Scraper — Hybrid (requests + Playwright)
Primary: requests-based (fast)
Secondary: Playwright (handles JS rendering)
Tertiary: Google search fallback
"""
import asyncio
import logging
import json
import re
import requests as req_lib
from typing import Optional

from bs4 import BeautifulSoup

from backend.scrapers.base import RawJob, RateLimiter, get_random_headers, clean_text, google_search_jobs, google_search_jobs_async

logger = logging.getLogger(__name__)
rate_limiter = RateLimiter(default_delay=5.0)

BASE_URL = "https://in.indeed.com"


def _indeed_headers():
    """Indeed-specific headers."""
    headers = get_random_headers()
    headers.update({
        "Referer": "https://in.indeed.com/",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    })
    return headers


async def search_jobs(
    keywords: list[str],
    location: str = "India",
    experience: str = "0-3",
    max_pages: int = 3,
    days_ago: int = 7,
) -> list[RawJob]:
    """Search Indeed India — tries requests first, then Playwright, then Google."""
    jobs = []

    for keyword in keywords:
        # Try 1: requests-based
        keyword_jobs = await asyncio.to_thread(
            _search_requests, keyword, location, days_ago, max_pages
        )

        # Try 2: Playwright
        if not keyword_jobs:
            logger.info(f"Indeed requests got 0 for '{keyword}', trying Playwright")
            keyword_jobs = await _search_playwright(keyword, location, days_ago, max_pages)

        # Try 3: Google fallback (requests)
        if not keyword_jobs:
            logger.info(f"Indeed Playwright also failed for '{keyword}', trying Google")
            keyword_jobs = await asyncio.to_thread(
                google_search_jobs, keyword, "indeed.com", location, days_ago, "indeed"
            )

        # Try 4: Google fallback via Playwright
        if not keyword_jobs:
            keyword_jobs = await google_search_jobs_async(keyword, "indeed.com", location, days_ago, "indeed")

        jobs.extend(keyword_jobs)

    logger.info(f"Indeed total: {len(jobs)} jobs found")
    return jobs


def _search_requests(keyword: str, location: str, days_ago: int,
                     max_pages: int) -> list[RawJob]:
    """Requests-based Indeed scraping."""
    jobs = []

    for page_num in range(max_pages):
        try:
            rate_limiter.wait("indeed.com")

            params = {
                "q": keyword,
                "l": location,
                "fromage": days_ago,
                "start": page_num * 10,
            }

            logger.debug(f"Indeed requests: page {page_num + 1} for '{keyword}'")
            resp = req_lib.get(f"{BASE_URL}/jobs", params=params,
                               headers=_indeed_headers(), timeout=15)

            if resp.status_code == 403:
                logger.warning("Indeed returned 403 — blocked")
                break
            if resp.status_code != 200:
                logger.warning(f"Indeed returned {resp.status_code}")
                break

            page_jobs = _parse_search_results(resp.text)
            jobs.extend(page_jobs)

            if not page_jobs:
                logger.debug(f"Indeed: no results on page {page_num + 1}")
                break

            logger.info(f"Indeed (requests): '{keyword}' page {page_num + 1} -> {len(page_jobs)} jobs")

        except req_lib.RequestException as e:
            logger.error(f"Indeed request failed: {e}")
            break

    return jobs


async def _search_playwright(keyword: str, location: str, days_ago: int,
                              max_pages: int) -> list[RawJob]:
    """Playwright-based Indeed scraping."""
    jobs = []

    try:
        from backend.scrapers.browser import BrowserManager

        for page_num in range(max_pages):
            context = None
            try:
                start = page_num * 10
                url = f"{BASE_URL}/jobs?q={keyword}&l={location}&fromage={days_ago}&start={start}"

                logger.debug(f"Indeed Playwright: page {page_num + 1}")

                page, context = await BrowserManager.new_page()
                try:
                    # Indeed often blocks/times out — use shorter timeout with domcontentloaded
                    # then wait for networkidle separately
                    await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    try:
                        await page.wait_for_load_state("networkidle", timeout=15000)
                    except Exception:
                        pass  # Continue even if networkidle times out

                    try:
                        await page.wait_for_selector(
                            "div.job_seen_beacon, div[class*='jobsearch-ResultsList'], "
                            "td.resultContent, div[data-jk], script[type='application/ld+json']",
                            timeout=10000,
                        )
                    except Exception:
                        await page.evaluate("window.scrollTo(0, document.body.scrollHeight / 2)")
                        await asyncio.sleep(2)

                    await asyncio.sleep(3)
                    html = await page.content()
                    logger.debug(f"Indeed Playwright: got {len(html)} chars of HTML")
                finally:
                    await context.close()

                page_jobs = _parse_search_results(html)
                jobs.extend(page_jobs)

                if not page_jobs:
                    break

                logger.info(f"Indeed (Playwright): '{keyword}' page {page_num + 1} -> {len(page_jobs)} jobs")
                await asyncio.sleep(3 + page_num)

            except Exception as e:
                logger.error(f"Indeed Playwright page {page_num + 1} failed: {e}")
                if context:
                    try:
                        await context.close()
                    except Exception:
                        pass
                break

    except ImportError:
        logger.warning("Playwright not available for Indeed")
    except Exception as e:
        logger.error(f"Indeed Playwright failed: {e}")

    return jobs


def _parse_search_results(html: str) -> list[RawJob]:
    """Parse Indeed search results page."""
    soup = BeautifulSoup(html, "lxml")
    jobs = []

    # --- JSON-LD first ---
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string)
            if isinstance(data, dict) and data.get("@type") == "JobPosting":
                jobs.append(_parse_jsonld(data))
            elif isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("@type") == "JobPosting":
                        jobs.append(_parse_jsonld(item))
        except (json.JSONDecodeError, AttributeError):
            continue

    if jobs:
        return jobs

    # --- Embedded JSON (window.mosaic) ---
    for script in soup.find_all("script"):
        text = script.string or ""
        if "window.mosaic" in text or "jobKeysWithInfo" in text:
            try:
                json_match = re.search(r'"results"\s*:\s*(\[.*?\])\s*[,}]', text, re.DOTALL)
                if json_match:
                    results = json.loads(json_match.group(1))
                    for item in results:
                        title = item.get("title", "")
                        company = item.get("company", "Unknown")
                        loc = item.get("formattedLocation", "")
                        job_key = item.get("jobkey", "")
                        apply_url = f"{BASE_URL}/viewjob?jk={job_key}" if job_key else ""
                        snippet = item.get("snippet", "")

                        if title:
                            jobs.append(RawJob(
                                title=title, company=company, location=loc,
                                jd_text=clean_text(snippet), apply_url=apply_url,
                                source="indeed",
                            ))
            except (json.JSONDecodeError, AttributeError):
                continue

    if jobs:
        return jobs

    # --- HTML cards fallback ---
    cards = (
        soup.select("div.job_seen_beacon") or
        soup.select("div.jobsearch-ResultsList > div") or
        soup.select("td.resultContent") or
        soup.select("div[class*='job_seen']") or
        soup.select("div[data-jk]")
    )

    for card in cards:
        try:
            title_el = card.select_one("h2.jobTitle a, a.jcs-JobTitle, a[data-jk]")
            if not title_el:
                continue

            title = clean_text(title_el.get_text())
            job_id = title_el.get("data-jk", "") or title_el.get("href", "").split("jk=")[-1].split("&")[0]
            apply_url = f"{BASE_URL}/viewjob?jk={job_id}" if job_id else ""

            company_el = card.select_one("span.css-1h7lukg, span[data-testid='company-name'], span.companyName")
            company = clean_text(company_el.get_text()) if company_el else "Unknown"

            loc_el = card.select_one("div.css-1restlb, div[data-testid='text-location'], div.companyLocation")
            location = clean_text(loc_el.get_text()) if loc_el else ""

            salary_el = card.select_one("div.salary-snippet-container, div[data-testid='attribute_snippet_testid']")
            salary = clean_text(salary_el.get_text()) if salary_el else ""

            snippet_el = card.select_one("div.job-snippet, table.jobCardShelfContainer")
            snippet = clean_text(snippet_el.get_text()) if snippet_el else ""

            jobs.append(RawJob(
                title=title, company=company, location=location,
                jd_text=snippet, apply_url=apply_url, salary=salary,
                source="indeed",
            ))

        except Exception as e:
            logger.debug(f"Failed to parse Indeed card: {e}")
            continue

    if not jobs:
        logger.warning("Indeed: could not parse any jobs from HTML")

    return jobs


def _parse_jsonld(data: dict) -> RawJob:
    """Parse JSON-LD JobPosting."""
    loc = data.get("jobLocation", {})
    if isinstance(loc, list):
        loc = loc[0] if loc else {}
    address = loc.get("address", {}) if isinstance(loc, dict) else {}

    return RawJob(
        title=data.get("title", ""),
        company=data.get("hiringOrganization", {}).get("name", "Unknown"),
        location=address.get("addressLocality", "") if isinstance(address, dict) else "",
        date_posted=data.get("datePosted", ""),
        jd_text=clean_text(data.get("description", "")),
        apply_url=data.get("url", ""),
        source="indeed",
    )
