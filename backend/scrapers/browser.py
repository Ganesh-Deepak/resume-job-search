"""
Playwright Browser Manager — Singleton async browser for JS-rendered scraping.
Provides a shared Chromium instance that stays alive for the server's lifetime.

Usage:
    page, context = await BrowserManager.new_page()
    try:
        await page.goto(url)
        html = await page.content()
    finally:
        await context.close()  # closes page + context together
"""
import asyncio
import logging
import random
from typing import Optional

logger = logging.getLogger(__name__)

# User agents — modern Chrome 2025/2026
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.3 Safari/605.1.15",
]

# JS to inject before page load — hides automation signals
STEALTH_JS = """
() => {
    // Override navigator.webdriver
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });

    // Override chrome runtime
    window.chrome = { runtime: {} };

    // Override permissions query
    const originalQuery = window.navigator.permissions.query;
    window.navigator.permissions.query = (parameters) =>
        parameters.name === 'notifications'
            ? Promise.resolve({ state: Notification.permission })
            : originalQuery(parameters);

    // Override plugins
    Object.defineProperty(navigator, 'plugins', {
        get: () => [1, 2, 3, 4, 5],
    });

    // Override languages
    Object.defineProperty(navigator, 'languages', {
        get: () => ['en-US', 'en'],
    });
}
"""


class BrowserManager:
    """Singleton Playwright browser manager."""
    _browser = None
    _playwright = None
    _lock = asyncio.Lock()

    @classmethod
    async def get_browser(cls):
        """Get or create the shared browser instance."""
        async with cls._lock:
            if cls._browser is None or not cls._browser.is_connected():
                try:
                    from playwright.async_api import async_playwright
                    cls._playwright = await async_playwright().start()
                    cls._browser = await cls._playwright.chromium.launch(
                        headless=True,
                        args=[
                            "--no-sandbox",
                            "--disable-blink-features=AutomationControlled",
                            "--disable-dev-shm-usage",
                            "--disable-infobars",
                            "--window-size=1920,1080",
                        ],
                    )
                    logger.info("Playwright browser launched successfully")
                except Exception as e:
                    logger.error(f"Failed to launch Playwright browser: {e}")
                    logger.info("Hint: Run 'playwright install chromium' to install the browser")
                    raise
        return cls._browser

    @classmethod
    async def new_page(cls):
        """
        Create a new browser page with randomized fingerprint and stealth.

        Returns:
            tuple: (page, context) — caller MUST close context when done.
        """
        browser = await cls.get_browser()
        context = await browser.new_context(
            user_agent=random.choice(USER_AGENTS),
            viewport={"width": 1920, "height": 1080},
            locale="en-US",
            timezone_id="Asia/Kolkata",
        )

        # Inject stealth JS before any page navigation
        await context.add_init_script(STEALTH_JS)

        # Block heavy resources to speed up scraping
        page = await context.new_page()
        await page.route("**/*.{png,jpg,jpeg,gif,svg,ico,woff,woff2,ttf,eot}", lambda route: route.abort())
        await page.route("**/{analytics,tracking,ads,pixel,doubleclick,google-analytics,facebook}**", lambda route: route.abort())

        return page, context

    @classmethod
    async def close(cls):
        """Clean up browser resources."""
        async with cls._lock:
            if cls._browser:
                try:
                    await cls._browser.close()
                except Exception:
                    pass
                cls._browser = None
            if cls._playwright:
                try:
                    await cls._playwright.stop()
                except Exception:
                    pass
                cls._playwright = None
                logger.info("Playwright browser closed")

    @classmethod
    async def scrape_page(cls, url: str, wait_selector: Optional[str] = None,
                          wait_ms: int = 5000, timeout: int = 45000) -> str:
        """
        High-level helper: navigate to URL, wait for content, return HTML.

        Args:
            url: URL to scrape
            wait_selector: CSS selector to wait for (ensures JS rendered)
            wait_ms: Additional milliseconds to wait after page load
            timeout: Navigation timeout in ms

        Returns:
            Full page HTML content
        """
        page, context = await cls.new_page()
        try:
            # Use networkidle for SPAs — waits for all network requests to settle
            await page.goto(url, wait_until="networkidle", timeout=timeout)

            if wait_selector:
                try:
                    await page.wait_for_selector(wait_selector, timeout=15000)
                except Exception:
                    logger.debug(f"Selector '{wait_selector}' not found on {url}, continuing...")

            # Extra wait for JS rendering (React/Angular hydration)
            await asyncio.sleep(wait_ms / 1000)

            return await page.content()
        except Exception as e:
            logger.warning(f"Failed to scrape {url}: {e}")
            return ""
        finally:
            await context.close()
