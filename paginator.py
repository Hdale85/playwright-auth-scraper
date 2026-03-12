"""
PaginatedScraper — generic paginated listing scraper built on Playwright.

Subclass it and implement `extract_items` + `next_page_url` for any target site,
or use `HackerNewsScraper` which provides a ready-made Hacker News implementation.
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from typing import Any, AsyncIterator
from urllib.parse import urljoin

from playwright.async_api import Browser, BrowserContext, Page

from utils import async_retry, human_delay, random_user_agent, random_viewport

logger = logging.getLogger(__name__)


class PaginatedScraper(ABC):
    """
    Base class for paginated scrapers.

    Subclasses must implement:
      - ``extract_items(page)``  → list of dicts for the current page
      - ``next_page_url(page)``  → URL string or None when there is no next page

    Args:
        start_url:   URL of the first page to scrape.
        max_pages:   Maximum number of pages to visit (0 = unlimited).
        context:     Existing BrowserContext to reuse (e.g. from AuthHandler).
        browser:     Playwright Browser to create a fresh context from.
                     Ignored when *context* is provided.
    """

    def __init__(
        self,
        start_url: str,
        max_pages: int = 0,
        *,
        context: BrowserContext | None = None,
        browser: Browser | None = None,
    ) -> None:
        if context is None and browser is None:
            raise ValueError("Provide either 'context' or 'browser'")
        self.start_url = start_url
        self.max_pages = max_pages
        self._context = context
        self._browser = browser
        self._owns_context = context is None  # True when we created it ourselves

    # ── Public ─────────────────────────────────────────────────────────────────

    async def scrape_all(self) -> list[dict[str, Any]]:
        """
        Crawl pages starting from *start_url*, collecting items from each page.

        Returns a flat list of all extracted items.
        """
        context = await self._get_or_create_context()
        all_items: list[dict[str, Any]] = []
        url: str | None = self.start_url
        page_num = 0

        try:
            page = await context.new_page()
            async for page_items in self._iter_pages(page, url):
                page_num += 1
                logger.info(
                    "Page %d — extracted %d items", page_num, len(page_items)
                )
                all_items.extend(page_items)
                if self.max_pages and page_num >= self.max_pages:
                    logger.info("Reached max_pages=%d, stopping.", self.max_pages)
                    break
            await page.close()
        finally:
            if self._owns_context and context is not None:
                await context.close()

        logger.info("Total items extracted: %d", len(all_items))
        return all_items

    # ── Abstract interface ─────────────────────────────────────────────────────

    @abstractmethod
    async def extract_items(self, page: Page) -> list[dict[str, Any]]:
        """Return structured data for every item on the current *page*."""

    @abstractmethod
    async def next_page_url(self, page: Page) -> str | None:
        """Return the absolute URL of the next page, or None if done."""

    # ── Internal ───────────────────────────────────────────────────────────────

    async def _get_or_create_context(self) -> BrowserContext:
        if self._context is not None:
            return self._context
        assert self._browser is not None
        self._context = await self._browser.new_context(
            user_agent=random_user_agent(),
            viewport=random_viewport(),
            locale="en-US",
        )
        return self._context

    @async_retry(max_attempts=3, base_delay=2.0, exceptions=(Exception,))
    async def _load_page(self, page: Page, url: str) -> None:
        """Navigate to *url* with retry + back-off."""
        await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        await page.wait_for_load_state("networkidle", timeout=15_000)

    async def _iter_pages(
        self, page: Page, start_url: str
    ) -> AsyncIterator[list[dict[str, Any]]]:
        """Yield item lists page by page, following next-page links."""
        url: str | None = start_url
        while url:
            await self._load_page(page, url)
            await human_delay(1.0, 3.0)
            items = await self.extract_items(page)
            yield items
            url = await self.next_page_url(page)


# ── Hacker News implementation ─────────────────────────────────────────────────

_HN_BASE = "https://news.ycombinator.com"

# Regex to pull the time string from the "age" span title attribute, e.g.
# title="2024-01-15T12:34:56" → "2024-01-15T12:34:56"
_AGE_TITLE_RE = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")


class HackerNewsScraper(PaginatedScraper):
    """
    Scrapes the Hacker News /news listing page.

    Extracted fields per item:
        rank            int     — position on the page (1-based, cumulative)
        title           str     — story headline
        url             str     — story URL (HN link when it is a text post)
        points          int     — upvote score
        author          str     — submitter username
        comments_count  int     — number of comments
        posted_time     str     — ISO-8601 timestamp string or raw age text
        hn_item_url     str     — https://news.ycombinator.com/item?id=…
    """

    def __init__(
        self,
        max_pages: int = 3,
        *,
        context: BrowserContext | None = None,
        browser: Browser | None = None,
    ) -> None:
        super().__init__(
            start_url=f"{_HN_BASE}/news",
            max_pages=max_pages,
            context=context,
            browser=browser,
        )
        self._global_rank: int = 0

    async def extract_items(self, page: Page) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []

        # Each story row is a <tr class="athing">; the metadata follows in
        # the very next sibling <tr>.
        story_rows = await page.query_selector_all("tr.athing")

        for row in story_rows:
            try:
                item = await self._extract_single(page, row)
                if item:
                    items.append(item)
            except Exception as exc:
                logger.debug("Skipping row due to extraction error: %s", exc)

        return items

    async def _extract_single(
        self, page: Page, row: Any
    ) -> dict[str, Any] | None:
        self._global_rank += 1

        # ── Title row ──────────────────────────────────────────────────────────
        rank_el = await row.query_selector(".rank")
        rank_text = (await rank_el.inner_text()).rstrip(".") if rank_el else str(self._global_rank)

        title_el = await row.query_selector(".titleline > a")
        if not title_el:
            return None
        title = await title_el.inner_text()
        href = await title_el.get_attribute("href") or ""
        url = href if href.startswith("http") else urljoin(_HN_BASE, href)

        # hn_item_url
        item_id = await row.get_attribute("id") or ""
        hn_item_url = f"{_HN_BASE}/item?id={item_id}" if item_id else ""

        # ── Subtext row (next sibling) ─────────────────────────────────────────
        subtext_el = await page.evaluate_handle(
            "(el) => el.nextElementSibling", row
        )
        # subtext_el is the <tr> that contains <td class="subtext">
        score_el = await subtext_el.query_selector(".score")
        points_text = await score_el.inner_text() if score_el else "0 points"
        points = _parse_int(points_text)

        author_el = await subtext_el.query_selector(".hnuser")
        author = await author_el.inner_text() if author_el else ""

        # Comments link is the last <a> in subtext
        comment_links = await subtext_el.query_selector_all("a")
        comments_count = 0
        if comment_links:
            last_link_text = await comment_links[-1].inner_text()
            if "comment" in last_link_text:
                comments_count = _parse_int(last_link_text)

        # Age / posted time
        age_el = await subtext_el.query_selector(".age")
        posted_time = ""
        if age_el:
            title_attr = await age_el.get_attribute("title") or ""
            m = _AGE_TITLE_RE.search(title_attr)
            posted_time = m.group(1) if m else await age_el.inner_text()

        return {
            "rank": int(rank_text) if rank_text.isdigit() else self._global_rank,
            "title": title.strip(),
            "url": url,
            "points": points,
            "author": author.strip(),
            "comments_count": comments_count,
            "posted_time": posted_time,
            "hn_item_url": hn_item_url,
        }

    async def next_page_url(self, page: Page) -> str | None:
        more_el = await page.query_selector("a.morelink")
        if not more_el:
            return None
        href = await more_el.get_attribute("href") or ""
        return urljoin(_HN_BASE, href)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _parse_int(text: str, default: int = 0) -> int:
    """Extract the first integer from *text*."""
    m = re.search(r"\d+", text.replace(",", ""))
    return int(m.group()) if m else default
