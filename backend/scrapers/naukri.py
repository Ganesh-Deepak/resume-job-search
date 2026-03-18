"""
Naukri.com Scraper — Hybrid (requests + Playwright)
Primary: requests-based (fast, no browser overhead)
Secondary: Playwright (handles JS-rendered content)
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
rate_limiter = RateLimiter(default_delay=3.0)


def _days_to_naukri_filter(days_ago: int) -> str:
    """Convert days_ago to Naukri's jobAge parameter value."""
    if days_ago <= 1:
        return "1"
    elif days_ago <= 3:
        return "3"
    elif days_ago <= 7:
        return "7"
    elif days_ago <= 15:
        return "15"
    else:
        return "30"


def _naukri_headers():
    """Naukri-specific headers."""
    headers = get_random_headers()
    headers.update({
        "Referer": "https://www.naukri.com/",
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
    """Search Naukri.com — tries requests first, then Playwright, then Google."""
    jobs = []
    job_age = _days_to_naukri_filter(days_ago)

    for keyword in keywords:
        # Try 1: requests-based scraping (fast, lightweight)
        keyword_jobs = await asyncio.to_thread(
            _search_requests, keyword, location, experience, job_age, max_pages
        )

        # Try 2: Playwright if requests got nothing
        # Note: Naukri uses Akamai WAF which blocks headless browsers aggressively.
        # Playwright is still attempted but expected to fail on Naukri.
        if not keyword_jobs:
            logger.info(f"Naukri requests got 0 results for '{keyword}', trying Playwright")
            keyword_jobs = await _search_playwright(keyword, location, experience, job_age, max_pages)

        # Try 3: Google fallback (requests-based)
        if not keyword_jobs:
            logger.info(f"Naukri Playwright also failed for '{keyword}', trying Google fallback")
            keyword_jobs = await asyncio.to_thread(
                google_search_jobs, keyword, "naukri.com", location, days_ago, "naukri"
            )

        # Try 4: Google fallback via Playwright (if requests Google got 429'd)
        if not keyword_jobs:
            logger.info(f"Naukri Google requests also failed for '{keyword}', trying Playwright Google")
            keyword_jobs = await google_search_jobs_async(keyword, "naukri.com", location, days_ago, "naukri")

        jobs.extend(keyword_jobs)

    logger.info(f"Naukri total: {len(jobs)} jobs found")
    return jobs


def _search_requests(keyword: str, location: str, experience: str,
                     job_age: str, max_pages: int) -> list[RawJob]:
    """Requests-based Naukri scraping (primary path)."""
    jobs = []
    keyword_slug = keyword.lower().replace(" ", "-")
    location_slug = location.lower().replace(" ", "-")

    for page_num in range(1, max_pages + 1):
        try:
            rate_limiter.wait("naukri.com")

            url = f"https://www.naukri.com/{keyword_slug}-jobs-in-{location_slug}"
            params = {
                "k": keyword,
                "l": location,
                "jobAge": job_age,
            }
            if "-" in experience:
                params["experience"] = experience.split("-")[0]
            if page_num > 1:
                params["pageNo"] = str(page_num)

            logger.debug(f"Naukri requests: {url} params={params}")
            resp = req_lib.get(url, params=params, headers=_naukri_headers(), timeout=15)

            if resp.status_code == 403:
                logger.warning("Naukri returned 403 — blocked")
                break
            if resp.status_code != 200:
                logger.warning(f"Naukri returned {resp.status_code}")
                continue

            page_jobs = _parse_search_results(resp.text, keyword)
            jobs.extend(page_jobs)

            if not page_jobs:
                logger.debug(f"Naukri: no results on page {page_num}, stopping")
                break

            logger.info(f"Naukri (requests): '{keyword}' page {page_num} -> {len(page_jobs)} jobs")

        except req_lib.RequestException as e:
            logger.error(f"Naukri request failed: {e}")
            break

    return jobs


async def _search_playwright(keyword: str, location: str, experience: str,
                              job_age: str, max_pages: int) -> list[RawJob]:
    """Playwright-based Naukri scraping (secondary path)."""
    jobs = []

    try:
        from backend.scrapers.browser import BrowserManager

        keyword_slug = keyword.lower().replace(" ", "-")
        location_slug = location.lower().replace(" ", "-")

        for page_num in range(1, max_pages + 1):
            context = None
            try:
                url = f"https://www.naukri.com/{keyword_slug}-jobs-in-{location_slug}"
                params = f"?k={keyword}&l={location}&jobAge={job_age}"
                if "-" in experience:
                    params += f"&experience={experience.split('-')[0]}"
                if page_num > 1:
                    params += f"&pageNo={page_num}"

                full_url = url + params
                logger.debug(f"Naukri Playwright: fetching {full_url}")

                page, context = await BrowserManager.new_page()
                try:
                    # Naukri is a heavy SPA — use networkidle to wait for full render
                    await page.goto(full_url, wait_until="networkidle", timeout=45000)

                    # Wait for Naukri's job cards to appear (multiple selector variants)
                    try:
                        await page.wait_for_selector(
                            "article.jobTuple, div[class*='jobTuple'], div[class*='srp-jobtuple'], "
                            "div[class*='styles_jlc__'], div[class*='cust-job-tuple'], "
                            "div[data-job-id], script[type='application/ld+json']",
                            timeout=15000,
                        )
                    except Exception:
                        # If selectors don't match, scroll to trigger lazy loading
                        logger.debug("Naukri: primary selectors not found, scrolling to trigger load")
                        await page.evaluate("window.scrollTo(0, document.body.scrollHeight / 2)")
                        await asyncio.sleep(3)

                    # Extra wait for React hydration
                    await asyncio.sleep(3)
                    html = await page.content()
                    logger.debug(f"Naukri Playwright: got {len(html)} chars of HTML")
                finally:
                    await context.close()

                page_jobs = _parse_search_results(html, keyword)
                jobs.extend(page_jobs)

                if not page_jobs:
                    break

                logger.info(f"Naukri (Playwright): '{keyword}' page {page_num} -> {len(page_jobs)} jobs")
                await asyncio.sleep(2 + page_num)

            except Exception as e:
                logger.error(f"Naukri Playwright page {page_num} failed: {e}")
                if context:
                    try:
                        await context.close()
                    except Exception:
                        pass
                break

    except ImportError:
        logger.warning("Playwright not available for Naukri scraping")
    except Exception as e:
        logger.error(f"Naukri Playwright scraping failed: {e}")

    return jobs


def _parse_search_results(html: str, keyword: str) -> list[RawJob]:
    """Parse Naukri search results page."""
    soup = BeautifulSoup(html, "lxml")
    jobs = []

    # --- Try JSON-LD structured data first (most reliable) ---
    scripts = soup.find_all("script", type="application/ld+json")
    for script in scripts:
        try:
            data = json.loads(script.string)
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("@type") == "JobPosting":
                        jobs.append(_parse_jsonld_job(item))
            elif isinstance(data, dict) and data.get("@type") == "JobPosting":
                jobs.append(_parse_jsonld_job(data))
            elif isinstance(data, dict) and data.get("@type") == "ItemList":
                for item in data.get("itemListElement", []):
                    job_data = item.get("item", item)
                    if isinstance(job_data, dict) and job_data.get("@type") == "JobPosting":
                        jobs.append(_parse_jsonld_job(job_data))
        except (json.JSONDecodeError, AttributeError, TypeError):
            continue

    if jobs:
        logger.debug(f"Naukri: parsed {len(jobs)} jobs from JSON-LD")
        return jobs

    # --- Fallback: Naukri's React/embedded JSON data ---
    for script in soup.find_all("script"):
        text = script.string or ""
        if "window.__STARTER__" in text or "jobTupleList" in text or '"jobId"' in text:
            try:
                json_match = re.search(r'({.*"jobId".*})', text)
                if json_match:
                    data = json.loads(json_match.group(1))
                    if "jobTupleList" in data:
                        for item in data["jobTupleList"]:
                            jobs.append(RawJob(
                                title=item.get("title", ""),
                                company=item.get("companyName", "Unknown"),
                                location=item.get("placeholders", [{}])[0].get("label", "") if item.get("placeholders") else "",
                                apply_url=f"https://www.naukri.com{item.get('jdURL', '')}",
                                jd_text=clean_text(item.get("jobDescription", "")),
                                salary=item.get("placeholders", [{}])[1].get("label", "") if len(item.get("placeholders", [])) > 1 else "",
                                source="naukri",
                            ))
            except (json.JSONDecodeError, AttributeError, IndexError):
                continue

    if jobs:
        logger.debug(f"Naukri: parsed {len(jobs)} jobs from embedded JSON")
        return jobs

    # --- Fallback: HTML cards ---
    job_cards = (
        soup.select("article.jobTuple") or
        soup.select("div.srp-jobtuple-wrapper") or
        soup.select("div.cust-job-tuple") or
        soup.select("div[class*='jobTuple']") or
        soup.select("div[data-job-id]") or
        soup.select("div[class*='styles_jlc__']")
    )

    for card in job_cards:
        try:
            title_el = card.select_one("a.title, a.job-title-href, .row1 a, a[class*='title'], h2 a")
            if not title_el:
                continue
            title = clean_text(title_el.get_text())
            apply_url = title_el.get("href", "")
            if apply_url and not apply_url.startswith("http"):
                apply_url = f"https://www.naukri.com{apply_url}"

            company_el = card.select_one("a.subTitle, .comp-name, .row2 a, a[class*='comp'], span[class*='comp']")
            company = clean_text(company_el.get_text()) if company_el else "Unknown"

            loc_el = card.select_one(".locWdth, .loc-wrap, .row4 .loc, span[class*='loc']")
            location = clean_text(loc_el.get_text()) if loc_el else ""

            exp_el = card.select_one(".expwdth, .exp-wrap, .row4 .exp, span[class*='exp']")
            exp = clean_text(exp_el.get_text()) if exp_el else ""

            sal_el = card.select_one(".salary, .sal-wrap, .row4 .sal, span[class*='sal']")
            salary = clean_text(sal_el.get_text()) if sal_el else ""

            desc_el = card.select_one(".job-description, .row3, .job-desc, div[class*='desc']")
            jd_preview = clean_text(desc_el.get_text()) if desc_el else ""

            jobs.append(RawJob(
                title=title, company=company, location=location,
                apply_url=apply_url, salary=salary, experience_range=exp,
                jd_text=jd_preview, source="naukri",
            ))

        except Exception as e:
            logger.debug(f"Failed to parse Naukri card: {e}")
            continue

    if not jobs:
        logger.warning(f"Naukri: could not parse any jobs from HTML ({len(soup.get_text())} chars)")

    return jobs


def _parse_jsonld_job(data: dict) -> RawJob:
    """Parse a JSON-LD JobPosting object."""
    loc = data.get("jobLocation", {})
    if isinstance(loc, list):
        loc = loc[0] if loc else {}
    address = loc.get("address", {}) if isinstance(loc, dict) else {}
    location = address.get("addressLocality", "") if isinstance(address, dict) else ""

    return RawJob(
        title=data.get("title", ""),
        company=data.get("hiringOrganization", {}).get("name", "Unknown") if isinstance(data.get("hiringOrganization"), dict) else "Unknown",
        location=location,
        date_posted=data.get("datePosted", ""),
        jd_text=clean_text(data.get("description", "")),
        apply_url=data.get("url", ""),
        salary=str(data.get("baseSalary", {}).get("value", {}).get("value", "")) if isinstance(data.get("baseSalary"), dict) else "",
        source="naukri",
    )
