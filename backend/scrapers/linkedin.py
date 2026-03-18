"""
LinkedIn Scraper — async wrapper
Two modes:
1. Public job search (no login needed) — linkedin.com/jobs/search/
2. Hiring posts discovery via Google (site:linkedin.com/posts "hiring" "product manager")
Rate limiting is aggressive (8-12s between requests) to avoid IP blocks.
"""
import asyncio
import logging
import json
import re
import time
import random
import requests
from bs4 import BeautifulSoup
from typing import Optional

from backend.scrapers.base import RawJob, RateLimiter, get_random_headers, clean_text

logger = logging.getLogger(__name__)
rate_limiter = RateLimiter(default_delay=10.0)

BASE_URL = "https://www.linkedin.com"


def _linkedin_headers():
    headers = get_random_headers()
    headers.update({
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    })
    return headers


async def search_jobs(
    keywords: list[str],
    location: str = "India",
    experience: str = "0-3",
    max_pages: int = 2,
    days_ago: int = 7,
) -> list[RawJob]:
    """Search LinkedIn — async wrapper around sync requests."""
    return await asyncio.to_thread(
        _search_jobs_sync, keywords, location, experience, max_pages, days_ago
    )


def _search_jobs_sync(keywords, location, experience, max_pages, days_ago) -> list[RawJob]:
    """Sync implementation."""
    jobs = []

    for keyword in keywords:
        job_results = _search_public_jobs(keyword, location, experience, max_pages, days_ago)
        jobs.extend(job_results)

        post_results = _search_hiring_posts(keyword, location, days_ago)
        jobs.extend(post_results)

    logger.info(f"LinkedIn total: {len(jobs)} jobs found")
    return jobs


def _search_public_jobs(keyword, location, experience, max_pages, days_ago) -> list[RawJob]:
    jobs = []
    exp_levels = "1%2C2%2C3"
    seconds = days_ago * 86400
    time_filter = f"r{seconds}"

    for page in range(max_pages):
        try:
            rate_limiter.wait("linkedin.com", delay=random.uniform(8, 12))
            start = page * 25
            url = (
                f"{BASE_URL}/jobs/search/"
                f"?keywords={requests.utils.quote(keyword)}"
                f"&location={requests.utils.quote(location)}"
                f"&f_E={exp_levels}"
                f"&f_TPR={time_filter}"
                f"&start={start}"
            )

            resp = requests.get(url, headers=_linkedin_headers(), timeout=20)

            if resp.status_code == 429:
                logger.warning("LinkedIn rate limited (429). Backing off.")
                time.sleep(30)
                break
            if resp.status_code == 403:
                logger.warning("LinkedIn returned 403.")
                break
            if resp.status_code != 200:
                logger.warning(f"LinkedIn returned {resp.status_code}")
                break

            page_jobs = _parse_job_search(resp.text)
            jobs.extend(page_jobs)

            if not page_jobs:
                break

            logger.info(f"LinkedIn Jobs: '{keyword}' page {page + 1} → {len(page_jobs)} jobs")

        except requests.RequestException as e:
            logger.error(f"LinkedIn request failed: {e}")
            break

    return jobs


def _parse_job_search(html: str) -> list[RawJob]:
    soup = BeautifulSoup(html, "lxml")
    jobs = []

    # --- JSON-LD first ---
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string)
            if isinstance(data, dict) and data.get("@type") == "ItemList":
                for item in data.get("itemListElement", []):
                    if isinstance(item, dict):
                        job_data = item.get("item", item)
                        if job_data.get("@type") == "JobPosting":
                            jobs.append(_parse_jsonld_job(job_data))
            elif isinstance(data, dict) and data.get("@type") == "JobPosting":
                jobs.append(_parse_jsonld_job(data))
        except (json.JSONDecodeError, AttributeError, KeyError):
            continue

    if jobs:
        return jobs

    # --- HTML fallback ---
    cards = (
        soup.select("div.base-card") or
        soup.select("li.result-card") or
        soup.select("div.job-search-card") or
        soup.select("ul.jobs-search__results-list > li")
    )

    for card in cards:
        try:
            title_el = (
                card.select_one("h3.base-search-card__title") or
                card.select_one("h3.job-search-card__title") or
                card.select_one("a.base-card__full-link") or
                card.select_one("h3")
            )
            if not title_el:
                continue
            title = clean_text(title_el.get_text())

            link_el = (
                card.select_one("a.base-card__full-link") or
                card.select_one("a[href*='/jobs/view/']") or
                card.find("a", href=True)
            )
            apply_url = link_el["href"] if link_el and link_el.get("href") else ""
            if "?" in apply_url:
                apply_url = apply_url.split("?")[0]

            company_el = (
                card.select_one("h4.base-search-card__subtitle") or
                card.select_one("a.hidden-nested-link") or
                card.select_one("h4")
            )
            company = clean_text(company_el.get_text()) if company_el else "Unknown"

            loc_el = (
                card.select_one("span.job-search-card__location") or
                card.select_one("span.base-search-card__metadata")
            )
            location = clean_text(loc_el.get_text()) if loc_el else ""

            date_el = card.select_one("time")
            date_posted = date_el.get("datetime", "") if date_el else ""

            salary_el = card.select_one("span.job-search-card__salary-info")
            salary = clean_text(salary_el.get_text()) if salary_el else ""

            if title and company:
                jobs.append(RawJob(
                    title=title,
                    company=company,
                    location=location,
                    date_posted=date_posted,
                    apply_url=apply_url,
                    salary=salary,
                    source="linkedin",
                ))

        except Exception as e:
            logger.debug(f"Failed to parse LinkedIn card: {e}")
            continue

    return jobs


def _parse_jsonld_job(data: dict) -> RawJob:
    location = ""
    loc = data.get("jobLocation", {})
    if isinstance(loc, list):
        loc = loc[0] if loc else {}
    if isinstance(loc, dict):
        address = loc.get("address", {})
        if isinstance(address, dict):
            parts = [address.get("addressLocality", ""), address.get("addressRegion", ""), address.get("addressCountry", "")]
            location = ", ".join(p for p in parts if p)

    salary = ""
    base_salary = data.get("baseSalary", {})
    if isinstance(base_salary, dict):
        value = base_salary.get("value", {})
        if isinstance(value, dict):
            min_val = value.get("minValue", "")
            max_val = value.get("maxValue", "")
            if min_val or max_val:
                salary = f"{min_val}-{max_val}"

    return RawJob(
        title=data.get("title", ""),
        company=data.get("hiringOrganization", {}).get("name", "Unknown") if isinstance(data.get("hiringOrganization"), dict) else "Unknown",
        location=location,
        date_posted=data.get("datePosted", ""),
        jd_text=clean_text(data.get("description", "")),
        apply_url=data.get("url", ""),
        salary=salary,
        source="linkedin",
    )


def _search_hiring_posts(keyword, location, days_ago) -> list[RawJob]:
    """
    Find LinkedIn hiring posts via Google search.
    Uses multiple query patterns to catch posts from different contexts:
    - Direct hiring announcements in posts
    - Feed posts with "looking for" / "opening" language
    - Company page posts about roles
    """
    jobs = []
    seen_urls = set()

    # Multiple query patterns to capture more hiring posts
    queries = [
        f'site:linkedin.com/posts "hiring" "{keyword}" "{location}"',
        f'site:linkedin.com/posts "{keyword}" "looking for" "{location}"',
        f'site:linkedin.com/posts "{keyword}" "opening" India',
        f'site:linkedin.com/feed "hiring" "{keyword}" India',
    ]

    for query in queries:
        try:
            rate_limiter.wait("google.com", delay=random.uniform(5, 8))

            params = {
                "q": query,
                "num": 15,
                "tbs": f"qdr:d{days_ago}",
            }

            resp = requests.get("https://www.google.com/search", params=params,
                                headers=get_random_headers(), timeout=15)

            if resp.status_code != 200:
                logger.warning(f"Google search returned {resp.status_code}")
                continue

            soup = BeautifulSoup(resp.text, "lxml")
            results = soup.select("div.g") or soup.select("div[data-sokoban-container]")

            for result in results:
                try:
                    # Match both /posts/ and /feed/ URLs
                    link_el = (
                        result.select_one("a[href*='linkedin.com/posts/']") or
                        result.select_one("a[href*='linkedin.com/feed/']")
                    )
                    if not link_el:
                        continue

                    href = link_el.get("href", "")
                    if "/url?q=" in href:
                        href = href.split("/url?q=")[1].split("&")[0]

                    # Dedup across queries
                    if href in seen_urls:
                        continue
                    seen_urls.add(href)

                    title_el = result.select_one("h3")
                    title_text = clean_text(title_el.get_text()) if title_el else ""

                    snippet_el = result.select_one("div.VwiC3b, span.aCOpRe, div[data-snf]")
                    snippet = clean_text(snippet_el.get_text()) if snippet_el else ""

                    poster = ""
                    url_match = re.search(r'linkedin\.com/(?:posts|feed)/([^_/]+)', href)
                    if url_match:
                        poster = url_match.group(1).replace("-", " ").title()

                    if title_text or snippet:
                        jobs.append(RawJob(
                            title=f"[Hiring Post] {title_text[:80]}" if title_text else f"[Hiring Post] {keyword} role",
                            company=poster or "Via LinkedIn Post",
                            location=location,
                            jd_text=f"{title_text}\n\n{snippet}".strip(),
                            apply_url=href,
                            source="linkedin_post",
                        ))

                except Exception as e:
                    logger.debug(f"Failed to parse Google result: {e}")
                    continue

        except requests.RequestException as e:
            logger.error(f"Google search for LinkedIn posts failed: {e}")
            continue

    logger.info(f"LinkedIn Posts (via Google): '{keyword}' -> {len(jobs)} posts")
    return jobs
