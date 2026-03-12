"""
AuthHandler — cookie-based session management with form login support.

Works against any standard HTML form-based authentication site. Cookies are
persisted to disk so subsequent runs can skip the login round-trip.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from playwright.async_api import (
    BrowserContext,
    Page,
    async_playwright,
)

from utils import human_delay, random_user_agent, random_viewport

logger = logging.getLogger(__name__)

# Selector heuristics used when explicit selectors are not provided.
_USERNAME_SELECTORS = [
    'input[name="acct"]',       # Hacker News
    'input[name="username"]',
    'input[name="user"]',
    'input[name="email"]',
    'input[type="email"]',
    'input[id*="user"]',
    'input[id*="email"]',
]
_PASSWORD_SELECTORS = [
    'input[name="pw"]',          # Hacker News
    'input[name="password"]',
    'input[type="password"]',
    'input[id*="pass"]',
]
_SUBMIT_SELECTORS = [
    'input[type="submit"]',
    'button[type="submit"]',
    "button:has-text('Login')",
    "button:has-text('Log in')",
    "button:has-text('Sign in')",
]


class LoginError(RuntimeError):
    """Raised when the login flow cannot be completed."""


class AuthHandler:
    """
    Handles form-based authentication and cookie persistence.

    Usage
    -----
    async with AuthHandler(cookies_path="cookies.json") as auth:
        context = await auth.get_authenticated_context(
            login_url="https://news.ycombinator.com/login",
            username="user",
            password="secret",
        )
        page = await context.new_page()
        await page.goto("https://news.ycombinator.com")
    """

    def __init__(
        self,
        cookies_path: str | Path = "cookies.json",
        headless: bool = True,
    ) -> None:
        self.cookies_path = Path(cookies_path)
        self.headless = headless
        self._playwright = None
        self._browser = None

    # ── Context manager ────────────────────────────────────────────────────────

    async def __aenter__(self) -> "AuthHandler":
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(headless=self.headless)
        return self

    async def __aexit__(self, *_: Any) -> None:
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()

    # ── Public API ─────────────────────────────────────────────────────────────

    async def get_authenticated_context(
        self,
        login_url: str,
        username: str,
        password: str,
        *,
        username_selector: str | None = None,
        password_selector: str | None = None,
        submit_selector: str | None = None,
        success_url_fragment: str | None = None,
        force_relogin: bool = False,
    ) -> BrowserContext:
        """
        Return a BrowserContext that is authenticated.

        Loads saved cookies if available (and *force_relogin* is False).
        Falls back to performing a full login and saving the resulting cookies.

        Args:
            login_url:             Full URL of the login page.
            username:              Account username / e-mail.
            password:              Account password.
            username_selector:     CSS selector for the username field.
                                   Auto-detected when omitted.
            password_selector:     CSS selector for the password field.
                                   Auto-detected when omitted.
            submit_selector:       CSS selector for the submit button.
                                   Auto-detected when omitted.
            success_url_fragment:  URL fragment that must appear in the
                                   post-login URL to confirm success.
            force_relogin:         Skip saved cookies and always re-authenticate.
        """
        assert self._browser is not None, "Use as async context manager"

        context = await self._new_context()

        if not force_relogin and await self._load_cookies(context):
            logger.info("Loaded saved cookies from %s", self.cookies_path)
            return context

        logger.info("Performing fresh login to %s", login_url)
        await self._do_login(
            context,
            login_url=login_url,
            username=username,
            password=password,
            username_selector=username_selector,
            password_selector=password_selector,
            submit_selector=submit_selector,
            success_url_fragment=success_url_fragment,
        )
        await self._save_cookies(context)
        return context

    def clear_saved_cookies(self) -> None:
        """Delete the persisted cookies file."""
        if self.cookies_path.exists():
            self.cookies_path.unlink()
            logger.info("Deleted %s", self.cookies_path)

    # ── Internal helpers ───────────────────────────────────────────────────────

    async def _new_context(self) -> BrowserContext:
        """Create a BrowserContext with randomised fingerprint."""
        return await self._browser.new_context(
            user_agent=random_user_agent(),
            viewport=random_viewport(),
            locale="en-US",
            timezone_id="America/New_York",
        )

    async def _do_login(
        self,
        context: BrowserContext,
        *,
        login_url: str,
        username: str,
        password: str,
        username_selector: str | None,
        password_selector: str | None,
        submit_selector: str | None,
        success_url_fragment: str | None,
    ) -> None:
        page: Page = await context.new_page()
        try:
            await page.goto(login_url, wait_until="networkidle")
            await human_delay(0.5, 1.5)

            # Locate username field
            u_sel = username_selector or await self._find_selector(
                page, _USERNAME_SELECTORS
            )
            if not u_sel:
                raise LoginError(f"Cannot find username field on {login_url}")

            # Locate password field
            p_sel = password_selector or await self._find_selector(
                page, _PASSWORD_SELECTORS
            )
            if not p_sel:
                raise LoginError(f"Cannot find password field on {login_url}")

            # Fill credentials with human-like typing
            await page.click(u_sel)
            await page.type(u_sel, username, delay=random_between(60, 130))
            await human_delay(0.3, 0.8)

            await page.click(p_sel)
            await page.type(p_sel, password, delay=random_between(60, 130))
            await human_delay(0.3, 0.8)

            # Submit
            s_sel = submit_selector or await self._find_selector(
                page, _SUBMIT_SELECTORS
            )
            if s_sel:
                await page.click(s_sel)
            else:
                await page.keyboard.press("Enter")

            await page.wait_for_load_state("networkidle")

            # Verify success
            if success_url_fragment and success_url_fragment not in page.url:
                raise LoginError(
                    f"Login may have failed — expected '{success_url_fragment}' "
                    f"in URL but got '{page.url}'"
                )

            logger.info("Login succeeded. Landing URL: %s", page.url)
        finally:
            await page.close()

    @staticmethod
    async def _find_selector(page: Page, candidates: list[str]) -> str | None:
        """Return the first selector from *candidates* that is visible on *page*."""
        for sel in candidates:
            try:
                loc = page.locator(sel).first
                if await loc.is_visible(timeout=500):
                    return sel
            except Exception:
                continue
        return None

    async def _load_cookies(self, context: BrowserContext) -> bool:
        """Load cookies from disk into *context*. Returns True on success."""
        if not self.cookies_path.exists():
            return False
        try:
            cookies: list[dict] = json.loads(self.cookies_path.read_text())
            await context.add_cookies(cookies)
            return True
        except Exception as exc:
            logger.warning("Could not load cookies: %s", exc)
            return False

    async def _save_cookies(self, context: BrowserContext) -> None:
        """Persist *context* cookies to disk."""
        try:
            cookies = await context.cookies()
            self.cookies_path.parent.mkdir(parents=True, exist_ok=True)
            self.cookies_path.write_text(json.dumps(cookies, indent=2))
            logger.info("Saved %d cookies to %s", len(cookies), self.cookies_path)
        except Exception as exc:
            logger.warning("Could not save cookies: %s", exc)


# ── Tiny utility ───────────────────────────────────────────────────────────────

def random_between(lo: int, hi: int) -> int:
    import random

    return random.randint(lo, hi)
