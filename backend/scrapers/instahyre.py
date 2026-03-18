"""
Instahyre Scraper — Hybrid (requests + Playwright)
Primary: requests-based
Secondary: Playwright
Tertiary: Google search fallback
"""
import asyncio
import logging
import json
import re
import requests as req_lib
from bs4 import BeautifulSoup

from backend.scrapers.base import RawJob, RateLimiter, get_random_headers, clean_text, google_search_jobs, google_search_jobs_async

logger = logging.getLogger(__name__)
rate_limiter = RateLimiter(default_delay=4.0)

BASE_URL = "https://www.instahyre.com"


def _instahyre_headers():
    """Instahyre-specific headers."""
    headers = get_random_headers()
    headers.update({
        "Referer": "https://www.instahyre.com/",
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
    """Search Instahyre — tries requests, then Playwright, then Google."""
    jobs = []

    for keyword in keywords:
        # Try 1: requests-based
        keyword_jobs = await asyncio.to_thread(
            _search_requests, keyword, location
        )

        # Try 2: Playwright
        if not keyword_jobs:
            logger.info(f"Instahyre requests got 0 for '{keyword}', trying Playwright")
            keyword_jobs = await _search_playwright(keyword, location)

        # Try 3: Google fallback (requests)
        if not keyword_jobs:
            logger.info(f"Instahyre Playwright also failed for '{keyword}', trying Google")
            keyword_jobs = await asyncio.to_thread(
                google_search_jobs, keyword, "instahyre.com", location, days_ago, "instahyre"
            )

        # Try 4: Google fallback via Playwright
        if not keyword_jobs:
            keyword_jobs = await google_search_jobs_async(keyword, "instahyre.com", location, days_ago, "instahyre")

        jobs.extend(keyword_jobs)

    logger.info(f"Instahyre total: {len(jobs)} jobs found")
    return jobs


def _search_requests(keyword: str, location: str) -> list[RawJob]:
    """Requests-based Instahyre scraping."""
    keyword_slug = keyword.lower().replace(" ", "-")
    urls_to_try = [
        f"{BASE_URL}/job/{keyword_slug}-jobs-in-india",
        f"{BASE_URL}/search-jobs/?job_title={keyword_slug}&location=india",
    ]

    for url in urls_to_try:
        try:
            rate_limiter.wait("instahyre.com")
            logger.debug(f"Instahyre requests: trying {url}")

            resp = req_lib.get(url, headers=_instahyre_headers(), timeout=15, allow_redirects=True)

            if resp.status_code == 200:
                page_jobs = _parse_results(resp.text)
                if page_jobs:
                    logger.info(f"Instahyre (requests): '{keyword}' -> {len(page_jobs)} jobs")
                    return page_jobs
            else:
                logger.debug(f"Instahyre: {url} returned {resp.status_code}")

        except req_lib.RequestException as e:
            logger.error(f"Instahyre request failed: {e}")
            continue

    return []


async def _search_playwright(keyword: str, location: str) -> list[RawJob]:
    """Playwright-based Instahyre scraping."""
    try:
        from backend.scrapers.browser import BrowserManager

        keyword_slug = keyword.lower().replace(" ", "-")
        urls_to_try = [
            f"{BASE_URL}/job/{keyword_slug}-jobs-in-india",
            f"{BASE_URL}/search-jobs/?job_title={keyword_slug}&location=india",
        ]

        for url in urls_to_try:
            context = None
            try:
                logger.debug(f"Instahyre Playwright: trying {url}")

                page, context = await BrowserManager.new_page()
                try:
                    await page.goto(url, wait_until="networkidle", timeout=45000)
                    try:
                        await page.wait_for_selector(
                            "div.job-card, div.opportunity-card, article, "
                            "script[type='application/ld+json']",
                            timeout=15000,
                        )
                    except Exception:
                        await page.evaluate("window.scrollTo(0, document.body.scrollHeight / 2)")
                        await asyncio.sleep(2)

                    await asyncio.sleep(3)
                    html = await page.content()
                    logger.debug(f"Instahyre Playwright: got {len(html)} chars from {url}")
                finally:
                    await context.close()

                page_jobs = _parse_results(html)
                if page_jobs:
                    logger.info(f"Instahyre (Playwright): '{keyword}' -> {len(page_jobs)} jobs")
                    return page_jobs

                await asyncio.sleep(2)

            except Exception as e:
                logger.debug(f"Instahyre Playwright: {url} failed: {e}")
                if context:
                    try:
                        await context.close()
                    except Exception:
                        pass
                continue

    except ImportError:
        logger.warning("Playwright not available for Instahyre")
    except Exception as e:
        logger.error(f"Instahyre Playwright failed: {e}")

    return []


def _parse_results(html: str) -> list[RawJob]:
    """Parse Instahyre search results."""
    soup = BeautifulSoup(html, "lxml")
    jobs = []

    # --- JSON-LD first ---
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string)
            if isinstance(data, dict) and data.get("@type") == "JobPosting":
                jobs.append(_parse_jsonld(data))
            elif isinstance(data, dict) and data.get("@type") == "ItemList":
                # Instahyre uses ItemList with ListItem entries: "Title at Company"
                for item in data.get("itemListElement", []):
                    if isinstance(item, dict) and item.get("@type") == "ListItem":
                        name = item.get("name", "")
                        url = item.get("url", "")
                        if " at " in name:
                            title, company = name.rsplit(" at ", 1)
                        else:
                            title, company = name, "Unknown"
                        if title:
                            jobs.append(RawJob(
                                title=title.strip(),
                                company=company.strip(),
                                apply_url=url,
                                source="instahyre",
                            ))
            elif isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("@type") == "JobPosting":
                        jobs.append(_parse_jsonld(item))
        except (json.JSONDecodeError, AttributeError):
            continue

    if jobs:
        logger.debug(f"Instahyre: parsed {len(jobs)} jobs from JSON-LD")
        return jobs

    # --- Embedded JSON ---
    for script in soup.find_all("script"):
        text = script.string or ""
        if '"job_title"' in text or '"company_name"' in text:
            try:
                json_match = re.search(r'(\[{.*"job_title".*}\])', text, re.DOTALL)
                if json_match:
                    data = json.loads(json_match.group(1))
                    for item in data:
                        if isinstance(item, dict):
                            jobs.append(RawJob(
                                title=item.get("job_title", "") or item.get("title", ""),
                                company=item.get("company_name", "Unknown"),
                                location=item.get("location", ""),
                                jd_text=clean_text(item.get("description", "")),
                                apply_url=item.get("url", "") or f"{BASE_URL}/job/{item.get('id', '')}",
                                source="instahyre",
                            ))
            except (json.JSONDecodeError, AttributeError):
                continue

    if jobs:
        return jobs

    # --- HTML fallback: employer-job-name elements ---
    job_name_els = soup.select(".employer-job-name")
    if job_name_els:
        # Instahyre uses AngularJS — employer-job-name has "Company - Title" or just "Title"
        # They appear in pairs: first is "Company - Title", second is just "Title"
        seen = set()
        for el in job_name_els:
            text = clean_text(el.get_text())
            if not text or text in seen:
                continue
            seen.add(text)

            # Find the parent link for the job URL
            parent_link = el.find_parent("a", href=True)
            apply_url = ""
            if parent_link:
                href = parent_link.get("href", "")
                apply_url = f"{BASE_URL}{href}" if href.startswith("/") else href

            if " - " in text:
                company, title = text.split(" - ", 1)
            else:
                title = text
                company = "Unknown"

            # Skip if it looks like just a company name (too short, no role words)
            if len(title) > 3:
                jobs.append(RawJob(
                    title=title.strip(), company=company.strip(),
                    apply_url=apply_url, source="instahyre",
                ))

    if jobs:
        logger.debug(f"Instahyre: parsed {len(jobs)} jobs from HTML employer-job-name")
        return jobs

    # --- Generic HTML cards fallback ---
    cards = (
        soup.select("div.job-card") or
        soup.select("div.opportunity-card") or
        soup.select("article") or
        soup.select("div.candidate-opportunities > div")
    )

    for card in cards:
        try:
            title_el = card.select_one("h2 a, h3 a, .job-title a, a[class*='title'], .employer-job-name")
            if not title_el:
                continue

            title = clean_text(title_el.get_text())
            href = title_el.get("href", "")
            apply_url = f"{BASE_URL}{href}" if href.startswith("/") else href

            company_el = card.select_one(".company-name, .employer-name, span[class*='company']")
            company = clean_text(company_el.get_text()) if company_el else "Unknown"

            loc_el = card.select_one(".location, .job-location, span[class*='location']")
            location = clean_text(loc_el.get_text()) if loc_el else ""

            exp_el = card.select_one(".experience, .job-experience, span[class*='exp']")
            experience = clean_text(exp_el.get_text()) if exp_el else ""

            jobs.append(RawJob(
                title=title, company=company, location=location,
                apply_url=apply_url, experience_range=experience,
                source="instahyre",
            ))

        except Exception as e:
            logger.debug(f"Failed to parse Instahyre card: {e}")
            continue

    return jobs


def _parse_jsonld(data: dict) -> RawJob:
    """Parse JSON-LD JobPosting."""
    loc = data.get("jobLocation", {})
    if isinstance(loc, list):
        loc = loc[0] if loc else {}
    address = loc.get("address", {}) if isinstance(loc, dict) else {}

    return RawJob(
        title=data.get("title", ""),
        company=data.get("hiringOrganization", {}).get("name", "Unknown") if isinstance(data.get("hiringOrganization"), dict) else "Unknown",
        location=address.get("addressLocality", "") if isinstance(address, dict) else "",
        date_posted=data.get("datePosted", ""),
        jd_text=clean_text(data.get("description", "")),
        apply_url=data.get("url", ""),
        source="instahyre",
    )
