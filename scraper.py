#!/usr/bin/env python3
"""
scraper.py — CLI entry point for the Playwright Hacker News scraper.

Usage
-----
    python scraper.py --pages 3 --output output/
    python scraper.py --pages 5 --output output/ --no-headless
    python scraper.py --login --username myuser --password mypass

Environment variables (override CLI flags):
    HN_USERNAME, HN_PASSWORD
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from playwright.async_api import async_playwright

from auth import AuthHandler
from paginator import HackerNewsScraper
from utils import timestamp_slug

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("scraper")

LOGIN_URL = "https://news.ycombinator.com/login"


# ── CLI argument parsing ───────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="scraper",
        description="Playwright-based Hacker News scraper with auth + pagination.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument(
        "--pages",
        type=int,
        default=3,
        metavar="N",
        help="Number of /news pages to scrape.",
    )
    p.add_argument(
        "--output",
        default="output/",
        metavar="DIR",
        help="Directory to write CSV and JSON results.",
    )
    p.add_argument(
        "--cookies",
        default="cookies.json",
        metavar="FILE",
        help="Path to the cookies persistence file.",
    )
    p.add_argument(
        "--login",
        action="store_true",
        default=False,
        help="Perform login before scraping (requires --username / --password).",
    )
    p.add_argument(
        "--username",
        default=os.getenv("HN_USERNAME", ""),
        metavar="USER",
        help="HN username (or set HN_USERNAME env var).",
    )
    p.add_argument(
        "--password",
        default=os.getenv("HN_PASSWORD", ""),
        metavar="PASS",
        help="HN password (or set HN_PASSWORD env var).",
    )
    p.add_argument(
        "--force-relogin",
        action="store_true",
        default=False,
        help="Ignore saved cookies and re-authenticate.",
    )
    p.add_argument(
        "--no-headless",
        dest="headless",
        action="store_false",
        default=True,
        help="Run browser in headed mode (useful for debugging).",
    )
    p.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging verbosity.",
    )
    return p


# ── Output helpers ─────────────────────────────────────────────────────────────

def save_json(items: list[dict], path: Path) -> None:
    path.write_text(json.dumps(items, indent=2, ensure_ascii=False))
    logger.info("JSON saved → %s (%d items)", path, len(items))


def save_csv(items: list[dict], path: Path) -> None:
    if not items:
        logger.warning("No items to write to CSV.")
        return
    fieldnames = list(items[0].keys())
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(items)
    logger.info("CSV saved  → %s (%d rows)", path, len(items))


# ── Main async entry-point ─────────────────────────────────────────────────────

async def run(args: argparse.Namespace) -> list[dict]:
    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)
    slug = timestamp_slug()

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=args.headless)

        context = None

        # ── Optional authentication ────────────────────────────────────────────
        if args.login:
            if not args.username or not args.password:
                logger.error(
                    "--login requires --username and --password (or env vars "
                    "HN_USERNAME / HN_PASSWORD)."
                )
                sys.exit(1)

            logger.info("Authenticating as %s …", args.username)
            auth = AuthHandler(cookies_path=args.cookies, headless=args.headless)
            # Reuse the already-launched browser instead of spawning a second one.
            auth._browser = browser
            auth._playwright = playwright

            context = await auth.get_authenticated_context(
                login_url=LOGIN_URL,
                username=args.username,
                password=args.password,
                # HN-specific selectors (also work as auto-detect fallback)
                username_selector='input[name="acct"]',
                password_selector='input[name="pw"]',
                force_relogin=args.force_relogin,
            )
            logger.info("Authentication complete.")

        # ── Scrape ────────────────────────────────────────────────────────────
        scraper = HackerNewsScraper(
            max_pages=args.pages,
            context=context,
            browser=browser if context is None else None,
        )
        items = await scraper.scrape_all()

        await browser.close()

    if not items:
        logger.warning("No items were extracted.")
        return items

    # ── Persist results ────────────────────────────────────────────────────────
    save_json(items, output_dir / f"hn_{slug}.json")
    save_csv(items, output_dir / f"hn_{slug}.csv")

    # Print a brief summary table to stdout
    _print_summary(items)

    return items


def _print_summary(items: list[dict], top: int = 10) -> None:
    print(f"\n{'─'*72}")
    print(f"{'#':>4}  {'Title':<46}  {'Pts':>5}  {'Cmts':>5}")
    print(f"{'─'*72}")
    for item in items[:top]:
        title = item.get("title", "")[:45]
        print(
            f"{item.get('rank', '?'):>4}  {title:<46}  "
            f"{item.get('points', 0):>5}  {item.get('comments_count', 0):>5}"
        )
    if len(items) > top:
        print(f"     … {len(items) - top} more items")
    print(f"{'─'*72}\n")


# ── Entry point ────────────────────────────────────────────────────────────────

def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    logging.getLogger().setLevel(args.log_level)

    asyncio.run(run(args))


if __name__ == "__main__":
    main()
