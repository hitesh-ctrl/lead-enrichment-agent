"""Headless browser access. Every failure becomes a PageRecord, never an exception."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from playwright.async_api import Browser, BrowserContext, Error, Playwright, TimeoutError, async_playwright

from .config import Settings
from .models import PageRecord

log = logging.getLogger(__name__)

SKIPPED_RESOURCES = {"image", "media", "font"}
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
BLOCK_PATTERN = re.compile(
    r"just a moment|attention required|verify you are (a )?human|access denied|checking your browser", re.I
)


@dataclass
class FetchedPage:
    record: PageRecord
    html: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)  # (absolute URL, link text)

    @property
    def ok(self) -> bool:
        return self.record.status == "ok"


def classify(http_status: int | None, title: str, text: str) -> tuple[str, str | None]:
    """Map a response to a page status. Challenge pages can be served as HTTP 200."""
    if http_status in (404, 410):
        return "not_found", f"HTTP {http_status}"
    challenged = BLOCK_PATTERN.search(title) or (len(text) < 1500 and BLOCK_PATTERN.search(text))
    if http_status in (401, 403, 429) or challenged:
        return "blocked", f"bot protection or access denied (HTTP {http_status})"
    if http_status and http_status >= 400:
        return "error", f"HTTP {http_status}"
    if not text.strip():
        return "error", "page rendered no text"
    return "ok", None


class BrowserSession:
    """Async context manager around one Chromium instance."""

    def __init__(self, settings: Settings, concurrency: int = 3) -> None:
        self.settings = settings
        self._slots = asyncio.Semaphore(concurrency)
        self._robots: dict[str, RobotFileParser | None] = {}
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None

    async def __aenter__(self) -> "BrowserSession":
        self._playwright = await async_playwright().start()
        try:
            self._browser = await self._playwright.chromium.launch(channel=self.settings.browser_channel)
            self._context = await self._browser.new_context(locale="en-US")
            await self._context.route("**/*", self._skip_heavy_resources)
        except BaseException:
            await self.__aexit__()
            raise
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()

    @staticmethod
    async def _skip_heavy_resources(route) -> None:  # noqa: ANN001
        try:
            if route.request.resource_type in SKIPPED_RESOURCES:
                await route.abort()
            else:
                await route.continue_()
        except Error:
            pass  # the page closed while the request was in flight

    async def fetch(self, url: str, attempts: int = 2) -> FetchedPage:
        """Render a page, retrying timeouts and transient server errors once."""
        if not await self._allowed(url):
            return FetchedPage(PageRecord(url=url, status="disallowed", detail="robots.txt"))
        page = FetchedPage(PageRecord(url=url, status="error"))
        for attempt in range(1, attempts + 1):
            async with self._slots:
                page = await self._load(url)
            transient = page.record.status in ("timeout", "error") and (
                page.record.http_status is None or page.record.http_status in RETRYABLE_STATUS
            )
            if not (transient or page.record.http_status == 429) or attempt == attempts:
                break
            await asyncio.sleep(2**attempt)
        log.info("  %-10s %s", page.record.status, url)
        return page

    async def fetch_all(self, urls: list[str]) -> list[FetchedPage]:
        return list(await asyncio.gather(*(self.fetch(url) for url in urls)))

    async def _load(self, url: str) -> FetchedPage:
        assert self._context is not None
        tab = None
        try:
            tab = await self._context.new_page()
            response = await tab.goto(url, wait_until="domcontentloaded", timeout=self.settings.page_timeout_ms)
            try:  # let client-side rendering settle; analytics can keep the network busy forever
                await tab.wait_for_load_state("networkidle", timeout=5_000)
            except TimeoutError:
                pass
            http_status = response.status if response else None
            text = await tab.evaluate("document.body ? document.body.innerText : ''")
            status, detail = classify(http_status, await tab.title(), text)
            record = PageRecord(url=tab.url, status=status, http_status=http_status, detail=detail)
            links = await tab.evaluate(
                "[...document.querySelectorAll('a[href]')].map(a => [a.href, (a.innerText || '').trim()])"
            )
            return FetchedPage(record, await tab.content(), [(str(h), str(t)) for h, t in links])
        except TimeoutError:
            return FetchedPage(PageRecord(url=url, status="timeout", detail="page load timed out"))
        except Error as exc:
            return FetchedPage(PageRecord(url=url, status="error", detail=exc.message.splitlines()[0][:200]))
        finally:
            if tab:
                try:
                    await tab.close()
                except Error:
                    pass

    async def _allowed(self, url: str) -> bool:
        """Respect robots.txt. A missing or unreadable file allows everything."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            self._robots[origin] = None
            tab = None
            try:
                assert self._context is not None
                tab = await self._context.new_page()
                response = await tab.goto(f"{origin}/robots.txt", timeout=10_000)
                if response and response.ok and "text/plain" in response.headers.get("content-type", ""):
                    parser = RobotFileParser()
                    parser.parse((await response.text()).splitlines())
                    self._robots[origin] = parser
            except Error:
                pass
            finally:
                if tab:
                    await tab.close()
        parser = self._robots[origin]
        return parser is None or parser.can_fetch("*", url)
