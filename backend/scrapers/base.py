"""
Base scraper interface and shared utilities.
Supports both requests-based and Playwright-based scraping.
"""
import time
import random
import logging
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse

logger = logging.getLogger(__name__)

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:134.0) Gecko/20100101 Firefox/134.0",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Safari/605.1.15",
]


@dataclass
class RawJob:
    title: str
    company: str
    location: str = ""
    date_posted: str = ""
    jd_text: str = ""
    apply_url: str = ""
    salary: str = ""
    source: str = ""
    experience_range: str = ""


class RateLimiter:
    """Per-domain rate limiter."""

    def __init__(self, default_delay: float = 3.0):
        self._last_request: dict[str, float] = {}
        self._default_delay = default_delay

    def wait(self, domain: str, delay: Optional[float] = None):
        delay = delay or self._default_delay
        last = self._last_request.get(domain, 0)
        elapsed = time.time() - last
        if elapsed < delay:
            jitter = random.uniform(0.5, 1.5)
            time.sleep(delay - elapsed + jitter)
        self._last_request[domain] = time.time()


def get_random_headers() -> dict:
    return {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate",
        "Connection": "keep-alive",
    }


def normalize_url(url: str) -> str:
    """Strip tracking parameters for deduplication."""
    parsed = urlparse(url)
    params = parse_qs(parsed.query)
    tracking_keys = {"utm_source", "utm_medium", "utm_campaign", "utm_content",
                     "utm_term", "ref", "source", "sid", "click_id", "fbclid",
                     "gclid", "mc_cid", "mc_eid"}
    cleaned = {k: v for k, v in params.items() if k.lower() not in tracking_keys}
    new_query = urlencode(cleaned, doseq=True)
    return urlunparse(parsed._replace(query=new_query))


def clean_text(html_text: str) -> str:
    """Clean HTML remnants from scraped text."""
    text = re.sub(r'<[^>]+>', ' ', html_text)
    text = re.sub(r'&[a-z]+;', ' ', text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


def google_search_jobs(keyword: str, site: str, location: str, days_ago: int,
                        source_name: str, max_results: int = 15) -> list[RawJob]:
    """
    Shared Google fallback: find jobs from a specific site via Google search.
    Used by multiple scrapers as a last-resort fallback.
    Tries requests first, then uses multiple query variants for broader coverage.
    """
    import requests
    from bs4 import BeautifulSoup

    jobs = []
    seen_urls = set()
    rate_limiter_g = RateLimiter(default_delay=8.0)

    # Multiple query patterns for broader coverage
    queries = [
        f'site:{site} "{keyword}" jobs "{location}"',
        f'site:{site} "{keyword}" hiring India',
    ]

    for query in queries:
        try:
            rate_limiter_g.wait("google.com", delay=random.uniform(8, 12))

            params = {
                "q": query,
                "num": max_results,
                "tbs": f"qdr:d{days_ago}",
            }

            resp = requests.get("https://www.google.com/search", params=params,
                                headers=get_random_headers(), timeout=15)
            if resp.status_code == 429:
                logger.warning(f"Google 429 for {site} — rate limited, skipping")
                break  # Don't retry other queries if rate limited
            if resp.status_code != 200:
                logger.warning(f"Google search for {site} returned {resp.status_code}")
                continue

            soup = BeautifulSoup(resp.text, "lxml")
            results = soup.select("div.g") or soup.select("div[data-sokoban-container]")

            for result in results:
                try:
                    link_el = result.select_one(f"a[href*='{site}']")
                    if not link_el:
                        link_el = result.select_one("a[href]")
                    if not link_el:
                        continue

                    href = link_el.get("href", "")
                    if "/url?q=" in href:
                        href = href.split("/url?q=")[1].split("&")[0]
                    if site not in href:
                        continue

                    # Dedup
                    if href in seen_urls:
                        continue
                    seen_urls.add(href)

                    title_el = result.select_one("h3")
                    title_text = clean_text(title_el.get_text()) if title_el else ""

                    snippet_el = result.select_one("div.VwiC3b, span.aCOpRe, div[data-snf]")
                    snippet = clean_text(snippet_el.get_text()) if snippet_el else ""

                    # Extract company from title patterns like "Role at Company" or "Role - Company"
                    company = "Unknown"
                    if " at " in title_text:
                        parts = title_text.split(" at ")
                        title_text = parts[0].strip()
                        company = parts[1].split(" - ")[0].strip() if len(parts) > 1 else "Unknown"
                    elif " - " in title_text:
                        parts = title_text.split(" - ")
                        # Skip if last part is the site name
                        if site.split(".")[0].lower() not in parts[-1].lower():
                            title_text = parts[0].strip()
                            company = parts[1].strip() if len(parts) > 1 else "Unknown"
                        else:
                            title_text = parts[0].strip()

                    if title_text:
                        jobs.append(RawJob(
                            title=title_text,
                            company=company,
                            location=location,
                            jd_text=snippet,
                            apply_url=href,
                            source=source_name,
                        ))

                except Exception as e:
                    logger.debug(f"Failed to parse Google result for {site}: {e}")
                    continue

            if jobs:
                logger.info(f"Google fallback for {site}: '{keyword}' → {len(jobs)} jobs")
                break  # Got results, stop trying more queries

        except Exception as e:
            logger.error(f"Google search for {site} failed: {e}")

    return jobs


async def google_search_jobs_async(keyword: str, site: str, location: str, days_ago: int,
                                     source_name: str, max_results: int = 15) -> list[RawJob]:
    """
    Async Google fallback using Playwright browser.
    Used when requests-based Google search gets 429'd.
    Playwright-based Google searches are less likely to be blocked.
    """
    import asyncio
    from bs4 import BeautifulSoup

    jobs = []
    try:
        from backend.scrapers.browser import BrowserManager

        query = f'site:{site} "{keyword}" jobs India'
        url = f"https://www.google.com/search?q={query}&num={max_results}&tbs=qdr:d{days_ago}"

        page, context = await BrowserManager.new_page()
        try:
            await page.goto(url, wait_until="networkidle", timeout=30000)
            await asyncio.sleep(3)

            # Check for CAPTCHA
            content = await page.content()
            if "unusual traffic" in content.lower() or "captcha" in content.lower():
                logger.warning("Google CAPTCHA detected in Playwright search")
                return jobs

            html = content
        finally:
            await context.close()

        soup = BeautifulSoup(html, "lxml")
        results = soup.select("div.g") or soup.select("div[data-sokoban-container]")

        seen_urls = set()
        for result in results:
            try:
                link_el = result.select_one(f"a[href*='{site}']") or result.select_one("a[href]")
                if not link_el:
                    continue

                href = link_el.get("href", "")
                if "/url?q=" in href:
                    href = href.split("/url?q=")[1].split("&")[0]
                if site not in href or href in seen_urls:
                    continue
                seen_urls.add(href)

                title_el = result.select_one("h3")
                title_text = clean_text(title_el.get_text()) if title_el else ""

                snippet_el = result.select_one("div.VwiC3b, span.aCOpRe, div[data-snf]")
                snippet = clean_text(snippet_el.get_text()) if snippet_el else ""

                company = "Unknown"
                if " at " in title_text:
                    parts = title_text.split(" at ")
                    title_text = parts[0].strip()
                    company = parts[1].split(" - ")[0].strip() if len(parts) > 1 else "Unknown"
                elif " - " in title_text:
                    parts = title_text.split(" - ")
                    if site.split(".")[0].lower() not in parts[-1].lower():
                        title_text = parts[0].strip()
                        company = parts[1].strip() if len(parts) > 1 else "Unknown"
                    else:
                        title_text = parts[0].strip()

                if title_text:
                    jobs.append(RawJob(
                        title=title_text, company=company, location=location,
                        jd_text=snippet, apply_url=href, source=source_name,
                    ))

            except Exception as e:
                logger.debug(f"Failed to parse Playwright Google result: {e}")
                continue

        if jobs:
            logger.info(f"Google Playwright fallback for {site}: '{keyword}' → {len(jobs)} jobs")

    except ImportError:
        logger.debug("Playwright not available for Google search fallback")
    except Exception as e:
        logger.error(f"Google Playwright search for {site} failed: {e}")

    return jobs
