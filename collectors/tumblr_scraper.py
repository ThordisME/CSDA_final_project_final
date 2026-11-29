#!/usr/bin/env python3
"""
Collects public Tumblr posts returned by the v2 /tagged API.

Only Python's standard library is required. Python 3.9+.
Posts are retained in SQLite with tag matches and observed versions.

An OAuth consumer key is needed to run this (only that for read-only access). 
Do this in Powershell:
    $env:TUMBLR_API_KEY = '{your key}'

Example TEST usage (to run for 3 hours):
    python tumblr_scraper.py --once --max-pages 1
    python tumblr_scraper.py --hours 3

Stop with "Ctrl+C". 
Re-running resumes in the same database.

API documentation: https://www.tumblr.com/docs/en/api/v2
Also: https://github.com/tumblr/docs/blob/master/api.md#tagged-method

----------------------------------------------------

Basically:
- Checks the defined tags every 300 seconds, up to three 20-post pagesper tag. 

----------------------------------------------------

Basically:
- Fetches the MOST RECENT posts for each tag.
- Requests additional pages of older posts, too.
- Saves new posts.
- Skips duplicates.
- Repeats every five minutes. (Checks each listed tag every 300 seconds, up to 3 20-post pages per tag).


Default settings:
- Poll interval:                                5 minutes
- Pages per tag per cycle:                      3
- Maximum posts returned per tag per cycle:     60
- Maximum requests per normal cycle:            9
- Database:                                     data/tumblr.sqlite3
- TAGS:                                         2026 midterms, us midterm elections, midterms 2026
(So that's about 2592 requests per day (big number), but that's okay because the limit is 5000 per day).

Notes for the paper's "limitations" section:
- The /tagged endpoint isn't an exhaustive archive. 
  Stuff like pagination, indexing, and reblog visibility may make some public posts impossible to discover.
- Saves the JSON returned by the endpoint, does NOT downloaded media files.

"""
# --------------------------------------------------

# TODO: Move sql logic here


# IMPORTS ------------------------------------------
from __future__ import annotations
import argparse
import hashlib
import json
import logging
import os
import random
import signal
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen



# GLOBALS ------------------------------------------
API_KEY = os.environ.get("TUMBLR_API_KEY", "OAUTH_CONSUMER_KEY_PLACEHOLDER") # Set it as an env variable
API_URL = "https://api.tumblr.com/v2/tagged"
DEFAULT_TAGS = ("2026 midterms", "us midterm elections", "midterms 2026")
USER_AGENT = "AcademicMidtermsResearchCollector/1.0 (public Tumblr API; Python urllib)" # :)
STOP = False



# GENERAL HELPERS ----------------------------------
def now_utc() -> str:
    """Returns the current time."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def request_stop(_signal_number, _frame) -> None:
    """Ceases the scraping operation."""
    global STOP
    STOP = True
    logging.info("Shutdown requested; finishing current request.")



# DATABASE HELPERS ---------------------------------
def init_db(path: Path) -> sqlite3.Connection:
    """Initializing/opening the database. 30 second timeout."""

    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=30000")

    db.executescript("""
        CREATE TABLE IF NOT EXISTS posts (
            post_id TEXT PRIMARY KEY,
            blog_name TEXT,
            posted_at INTEGER,
            post_url TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            raw_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_posts_posted_at ON posts(posted_at);
        CREATE INDEX IF NOT EXISTS idx_posts_blog_name ON posts(blog_name);

        -- One post may appear in several of the monitored tag searches.
        CREATE TABLE IF NOT EXISTS tag_matches (
            post_id TEXT NOT NULL,
            query_tag TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            PRIMARY KEY (post_id, query_tag),
            FOREIGN KEY (post_id) REFERENCES posts(post_id)
        );
        CREATE INDEX IF NOT EXISTS idx_tag_matches_tag ON tag_matches(query_tag);

        -- Preserve the raw versions observed over time (e.g. changed note counts).
        CREATE TABLE IF NOT EXISTS post_versions (
            post_id TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            first_observed_at TEXT NOT NULL,
            raw_json TEXT NOT NULL,
            PRIMARY KEY (post_id, content_hash)
        );

        -- Audit log: a row per HTTP request, including failed requests.
        CREATE TABLE IF NOT EXISTS polls (
            poll_id INTEGER PRIMARY KEY AUTOINCREMENT,
            requested_at TEXT NOT NULL,
            query_tag TEXT NOT NULL,
            before_timestamp INTEGER,
            http_status INTEGER,
            returned_count INTEGER,
            error TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_polls_time ON polls(requested_at);
    """)
    db.commit()
    return db



# API (GENERAL) ------------------------------------
class TumblrAPIClient:
    """One global (across tags) rate limiter (with conditional GET support)."""

    def __init__(self, api_key: str, min_delay: float = 1.1):
        self.api_key = api_key
        self.min_delay = max(1.0, min_delay)
        self.next_allowed = 0.0

    def fetch_tag(self, tag: str, before: int | None = None) -> tuple[int, list[dict] | None, str | None]:
        """Returns (HTTP status, posts, safe error). Never logging the full URL/key."""
        
        params = {"tag": tag, "limit": 20, "api_key": self.api_key}
        if (before is not None):
            params["before"] = before
        url = f"{API_URL}?{urlencode(params)}"

        for attempt in range(3):
            if STOP:
                return 0, None, "Stopped"
            
            delay = (self.next_allowed - time.monotonic())
            if (delay > 0):
                time.sleep(delay)
            self.next_allowed = (time.monotonic() + self.min_delay)

            # --------------------------------------

            try:
                request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
                with urlopen(request, timeout=30) as response:
                    payload = json.load(response)
                    status = int(payload.get("meta", {}).get("status", response.status))

                    posts = payload.get("response")
                    if ((status != 200) or not isinstance(posts, list)):
                        return status, None, "Unexpected Tumblr API response"
                    return status, posts, None
                
            except HTTPError as exc:
                status = exc.code
                if (status == 400): # I did something wrong.
                    return status, None, "Bad request: check tag/parameters"
                if (status in (401, 403)): # Unauthorized or fobidden. Why??
                    return status, None, "Authentication denied: check Consumer Key"
                if (status not in (429, 500, 502, 503, 504)):
                    return status, None, f"HTTP {status}"

                # ----------------------------------
                
                retry_after = exc.headers.get("Retry-After")
                try:
                    retry_after = max(0.0, float(retry_after)) if retry_after else 0.0
                except ValueError:
                    retry_after = 0.0

                logging.warning("HTTP %s for tag %r (attempt %d/3)", status, tag, (attempt + 1))
                
                if (attempt == 2):
                    return status, None, f"HTTP {status}; retries exhausted"
                
                time.sleep(max(retry_after, 60.0 if status == 429 else 2 ** attempt)) # NEVER tight-looping on rate limiting...
            
            except (URLError, TimeoutError, OSError, ValueError) as exc:
                logging.warning("Network/JSON error for tag %r (attempt %d/3): %s", tag, (attempt + 1), type(exc).__name__)
                if (attempt == 2):
                    return 0, None, f"{type(exc).__name__}; retries exhausted"
                time.sleep(2 ** attempt + random.random())
        return 0, None, "Retries exhausted"


def save_posts(db: sqlite3.Connection, tag: str, posts: list[dict]) -> tuple[int, int]:
    """Saves originals and matches, 
    returns (new unique posts, new tag matches)."""
    
    seen_at = now_utc()
    new_posts = 0
    new_matches = 0

    with db:
        for post in posts:
            if not isinstance(post, dict) or post.get("id") is None:
                logging.warning("Skipping an API item without a post ID")
                continue

            post_id = str(post["id"])
            raw = json.dumps(post, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            
            blog_name = post.get("blog_name")
            posted_at = post.get("timestamp")
            post_url = post.get("post_url")

            # TODO: Maybe I should re-factor a bit and move these into a helper...

            cursor = db.execute("""
                INSERT OR IGNORE INTO posts
                    (post_id, blog_name, posted_at, post_url, first_seen_at,
                     last_seen_at, content_hash, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (post_id, blog_name, posted_at, post_url, seen_at, seen_at, digest, raw))

            new_posts += int(cursor.rowcount > 0)
            
            db.execute("""
                UPDATE posts SET
                    blog_name=?, posted_at=?, post_url=?, last_seen_at=?,
                    content_hash=?, raw_json=?
                WHERE post_id=? AND content_hash<>?
            """, (blog_name, posted_at, post_url, seen_at, digest, raw, post_id, digest))
            
            db.execute("""
                UPDATE posts SET last_seen_at=? WHERE post_id=? AND last_seen_at<>?
            """, (seen_at, post_id, seen_at))
            
            db.execute("""
                INSERT OR IGNORE INTO post_versions
                    (post_id, content_hash, first_observed_at, raw_json)
                VALUES (?, ?, ?, ?)
            """, (post_id, digest, seen_at, raw))
            
            # ----------
            cursor = db.execute("""
                INSERT OR IGNORE INTO tag_matches
                    (post_id, query_tag, first_seen_at, last_seen_at)
                VALUES (?, ?, ?, ?)
            """, (post_id, tag, seen_at, seen_at))

            new_matches += int(cursor.rowcount > 0)

            # ---
            db.execute("""
                UPDATE tag_matches SET last_seen_at=?
                WHERE post_id=? AND query_tag=? AND last_seen_at<>?
            """, (seen_at, post_id, tag, seen_at))

    return new_posts, new_matches


def record_poll(db: sqlite3.Connection, tag: str, before: int | None, status: int, count: int, error: str | None) -> None:
    with db:
        db.execute("""
            INSERT INTO polls (requested_at, query_tag, before_timestamp,
                               http_status, returned_count, error)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (now_utc(), tag, before, status, count, error))


def collect_tag(db: sqlite3.Connection, client: TumblrAPIClient, tag: str, max_pages: int) -> tuple[int, int]:
    """Fetches multiple tagged pages, deduplicating against prior runs.

    The endpoint's timestamp ordering can be imperfect. We follow the
    documented last-post pagination cursor but limit pages and guard loops.
    """
    before: int | None = None
    prior_cursors: set[int] = set()

    new_total = 0
    returned_total = 0

    for page_num in range(1, max_pages + 1):
        if STOP:
            break

        status, posts, error = client.fetch_tag(tag, before)
        record_poll(db, tag, before, status, len(posts) if posts is not None else 0, error)
        
        if posts is None:
            logging.error("[%s] request failed (status=%s): %s", tag, status, error)
            if status in (401, 403):
                raise RuntimeError("Tumblr rejected the API key. Check TUMBLR_API_KEY.")
            if status == 429:
                raise RuntimeError("Tumblr rate limit reached; stopping this run to protect your quota.")
            break
        
        if not posts:
            logging.info("[%s] no posts returned (page %d)", tag, page_num)
            break

        new_posts, new_matches = save_posts(db, tag, posts)
        new_total += new_posts
        returned_total += len(posts)

        logging.info("[%s] page %d: %d returned, %d new posts, %d new tag matches", tag, page_num, len(posts), new_posts, new_matches)

        # If featured_timestamp is there then we'll use that for pagnation,
        # else just whatever comes before the last timestamp.
        last = posts[-1]
        cursor = last.get("featured_timestamp", last.get("timestamp"))
        try:
            next_before = int(cursor)
        except (TypeError, ValueError):
            logging.warning("[%s] missing pagination timestamp; stopping tag", tag)
            break

        if (next_before in prior_cursors or (before is not None and (next_before >= before))):
            logging.warning("[%s] repeated/non-decreasing pagination cursor; stopping tag", tag)
            break

        prior_cursors.add(next_before)
        before = next_before

    return new_total, returned_total


def run(db: sqlite3.Connection, client: TumblrAPIClient, tags: tuple[str, ...], interval: float, max_pages: int, once: bool, hours: float | None) -> None:
    deadline = ((time.monotonic() + hours * 3600) if hours is not None else None)
    cycle = 0

    while (not STOP and ((deadline is None) or (time.monotonic() < deadline))):
        cycle += 1
        started = time.monotonic()

        logging.info("Starting poll cycle #%d", cycle)

        try:
            for tag in tags:
                if (STOP or (deadline is not None and (time.monotonic() >= deadline))):
                    break

                fresh, returned = collect_tag(db, client, tag, max_pages)
                logging.info("[%s] cycle totals: %d posts returned, %d new unique", tag, returned, fresh)
        
        except RuntimeError as exc:
            logging.error("Stopping collector: %s", exc)
            return

        counts = db.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
        logging.info("Cycle #%d complete; total distinct posts stored: %d", cycle, counts)
        
        if once:
            return

        # ---
        # Polling should occur at a fixed min interval (measured from cycle start).
        # If fetching took longer than that, starting again immediately.
        remaining = max(0.0, interval - (time.monotonic() - started))
        if (deadline is not None):
            remaining = min(remaining, max(0.0, deadline - time.monotonic()))
        end_wait = (time.monotonic() + remaining)
        while (not STOP and (time.monotonic() < end_wait)):
            time.sleep(min(1.0, end_wait - time.monotonic()))


def main() -> None:
    # Parser specifications ------------------------
    parser = argparse.ArgumentParser(description="Collect public Tumblr posts by tag")
    parser.add_argument("--db", type=Path, default=Path("data/tumblr.sqlite3"), help="SQLite output file (relative to terminal working directory)")
    parser.add_argument("--tags", nargs="+", default=list(DEFAULT_TAGS), help="Tags to monitor (quote tags with spaces)")
    parser.add_argument("--interval", type=float, default=300, help="Seconds between poll cycle starts (default: 300)")
    parser.add_argument("--once", action="store_true", help="Perform one cycle and exit")
    parser.add_argument("--max-pages", type=int, default=3, help="Maximum pages of 20 posts per tag per cycle (default: 3)")
    parser.add_argument("--min-delay", type=float, default=1.1, help="Minimum seconds between API requests (default: 1.1)")
    parser.add_argument("--hours", type=float, help="Stop after this many hours")

    args = parser.parse_args()
    if ((args.interval <= 0) or (args.max_pages < 1) or (args.min_delay <= 0)):
        parser.error("--interval, --max-pages, and --min-delay must be positive")
    if (args.hours is not None and (args.hours <= 0)):
        parser.error("--hours must be positive")
    if (not API_KEY or (API_KEY == "OAUTH_CONSUMER_KEY_PLACEHOLDER")):
        parser.error("Set the TUMBLR_API_KEY environment variable. (OR fill in API_KEY, if you really want to).")
    
    
    signal.signal(signal.SIGINT, request_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_stop)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


    # Okay let's get this party started ------------
    db = init_db(args.db)
    tags = tuple(args.tags)
    try:
        logging.info("Database: %s", args.db.resolve())
        logging.info("Monitoring tags: %s", ", ".join(args.tags))
        run(db, TumblrAPIClient(API_KEY, args.min_delay), tags, args.interval, args.max_pages, args.once, args.hours)
    finally:
        db.close()
        logging.info("Database closed")


if __name__ == "__main__":
    main()
