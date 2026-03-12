# playwright-auth-scraper

A production-quality Python scraper built with [Playwright](https://playwright.dev/python/) that demonstrates:

- **Cookie-based session management** with form login (works on any standard auth site)
- **Paginated listing scraping** with automatic next-page following
- **Anti-detection**: random delays, user-agent rotation, viewport randomisation
- **Resilience**: exponential back-off with jitter, up to 3 retries per page
- **Structured output**: timestamped JSON + CSV in `output/`

Target: Hacker News `/news` — scrapes rank, title, URL, points, author, comment count, and post timestamp.

---

## Quick start

### 1. Install dependencies

```bash
pip install -r requirements.txt
playwright install chromium
```

### 2. (Optional) Configure credentials

```bash
cp .env.example .env
# Edit .env and set HN_USERNAME / HN_PASSWORD
```

### 3. Run

```bash
# Scrape 3 pages (default), save to output/
python scraper.py

# Scrape 5 pages
python scraper.py --pages 5

# Scrape with login (HN login is optional but the flow is fully implemented)
python scraper.py --login --username myuser --password mypass

# Run in headed browser (good for debugging)
python scraper.py --no-headless

# Full help
python scraper.py --help
```

---

## CLI reference

```
usage: scraper [-h] [--pages N] [--output DIR] [--cookies FILE]
               [--login] [--username USER] [--password PASS]
               [--force-relogin] [--no-headless]
               [--log-level {DEBUG,INFO,WARNING,ERROR}]

options:
  --pages N          Number of /news pages to scrape (default: 3)
  --output DIR       Directory to write CSV and JSON results (default: output/)
  --cookies FILE     Path to the cookies persistence file (default: cookies.json)
  --login            Perform login before scraping
  --username USER    HN username (or set HN_USERNAME env var)
  --password PASS    HN password (or set HN_PASSWORD env var)
  --force-relogin    Ignore saved cookies and re-authenticate
  --no-headless      Run browser in headed mode
  --log-level        Logging verbosity (default: INFO)
```

---

## Output

Two files are written to `--output` on every run, both named with a UTC timestamp:

```
output/
  hn_20240418_153042.json   ← all items as a JSON array
  hn_20240418_153042.csv    ← same data as a flat CSV
```

### JSON schema (one item)

```json
{
  "rank":           1,
  "title":          "Llama 3: Meta's Most Capable Open Source LLM Yet",
  "url":            "https://ai.meta.com/blog/meta-llama-3/",
  "points":         1847,
  "author":         "meetpateltech",
  "comments_count": 612,
  "posted_time":    "2024-04-18T14:22:10",
  "hn_item_url":    "https://news.ycombinator.com/item?id=40077533"
}
```

See [`output/example-output.json`](output/example-output.json) for a sample with 5 items.

---

## Architecture

```
scraper.py          CLI entry point — argument parsing, output formatting
auth.py             AuthHandler — login flow + cookie persistence
paginator.py        PaginatedScraper (base) + HackerNewsScraper (concrete)
utils.py            User-agent pool, viewport pool, backoff decorator, helpers
```

### AuthHandler

```python
async with AuthHandler(cookies_path="cookies.json") as auth:
    context = await auth.get_authenticated_context(
        login_url="https://example.com/login",
        username="user",
        password="secret",
    )
    page = await context.new_page()
```

- Auto-detects username / password / submit fields via selector heuristics
- Saves cookies to disk; skips re-login on subsequent runs
- `force_relogin=True` bypasses saved cookies

### PaginatedScraper

Subclass and implement two methods:

```python
class MyScraper(PaginatedScraper):
    async def extract_items(self, page) -> list[dict]:
        ...

    async def next_page_url(self, page) -> str | None:
        ...
```

Then call:

```python
scraper = MyScraper(start_url="https://…", max_pages=5, browser=browser)
items = await scraper.scrape_all()
```

### Rate-limit handling

The `@async_retry` decorator in `utils.py` wraps every page load with exponential back-off:

| Attempt | Delay before retry          |
|---------|-----------------------------|
| 1 → 2   | ~2 s  + up to 0.5 s jitter  |
| 2 → 3   | ~4 s  + up to 1.0 s jitter  |
| 3       | raises the original error   |

Between pages the scraper also sleeps a random 1–3 seconds (`human_delay`).

---

## Adapting to other sites

1. Subclass `PaginatedScraper` and implement `extract_items` + `next_page_url`.
2. Pass custom CSS selectors to `AuthHandler.get_authenticated_context` if the
   auto-detection heuristics don't find the login form fields.
3. Adjust `_USERNAME_SELECTORS` / `_PASSWORD_SELECTORS` lists in `auth.py` to
   add site-specific patterns.
