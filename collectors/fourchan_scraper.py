#!/usr/bin/env python3
"""
Collecting publicly available posts from 4Chan's /pol/ and /news/ boards.
This is done via the 4Chan JSON API.

Only Python's standard library is required. 
Full post objects are stored in SQLite, with one row per unique (board, post ID). 
Changed versions are retained. <--

Usage:
    python3 fourchan_scraper.py
    python3 fourchan_scraper.py --once
    python3 fourchan_scraper.py --db ./data/4chan.sqlite3 --interval 120

Stop with "Ctrl+C". 
Re-running resumes in the same database.

API documentation: https://github.com/4chan/4chan-API

----------------------------------------------------

Basically:
- Monitors all specified boards (/news/ and /pol/ for now), retrieves all pages of their catalogs.
- Downloads the complete threads, including the original post and all available replies. No duplicates since the post ID used as a unique identifier.
- Detects updated threads and captures new replies. Retains changed post versions.
- DOESN'T SPECIFICALLY FILTER FOR MIDTERM DISCUSSIONS, I'll have to do this myself in pre-processing.
- Preserves raw JSON, plus original posting timestamps and first-observed timestamps.
- RESPECTS API RATE LIMITS, always at least 1.05 seconds between requests.
- Uses existing SQLite database when restarted.
"""
# --------------------------------------------------

# TODO: Move sql logic here


# IMPORTS ------------------------------------------
from __future__ import annotations
import argparse
import hashlib
import json
import logging
import random
import signal
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen



# GLOBALS ------------------------------------------
API_ROOT = "https://a.4cdn.org"
DEFAULT_BOARDS = ("pol", "news")
USER_AGENT = "AcademicMessageResearchCollector/1.0 (public 4chan API; Python urllib)" # :)
STOP = False



# GENERAL HELPERS ----------------------------------

def utc_now() -> str:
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
            board TEXT NOT NULL,
            post_id INTEGER NOT NULL,
            thread_id INTEGER NOT NULL,
            posted_at INTEGER,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            raw_json TEXT NOT NULL,
            PRIMARY KEY (board, post_id)
        );
        CREATE INDEX IF NOT EXISTS idx_posts_thread
            ON posts(board, thread_id);
        CREATE INDEX IF NOT EXISTS idx_posts_time
            ON posts(board, posted_at);

        CREATE TABLE IF NOT EXISTS post_versions (
            board TEXT NOT NULL,
            post_id INTEGER NOT NULL,
            content_hash TEXT NOT NULL,
            first_observed_at TEXT NOT NULL,
            raw_json TEXT NOT NULL,
            PRIMARY KEY (board, post_id, content_hash)
        );

        CREATE TABLE IF NOT EXISTS threads (
            board TEXT NOT NULL,
            thread_id INTEGER NOT NULL,
            first_seen_at TEXT NOT NULL,
            last_catalog_seen_at TEXT NOT NULL,
            catalog_last_modified INTEGER,
            fetched_last_modified INTEGER,
            last_fetched_at TEXT,
            last_attempt_at TEXT,
            active INTEGER NOT NULL DEFAULT 1,
            catalog_json TEXT,
            PRIMARY KEY (board, thread_id)
        );
        CREATE INDEX IF NOT EXISTS idx_threads_active
            ON threads(board, active);

        CREATE TABLE IF NOT EXISTS http_cache (
            url TEXT PRIMARY KEY,
            last_modified TEXT,
            etag TEXT
        );
    """)
    db.commit()
    return db



# API (GENERAL) ------------------------------------
class ChanAPIClient:
    """One global (across boards) rate limiter (with conditional GET support)."""

    def __init__(self, db: sqlite3.Connection, min_delay: float = 1.1):
        self.db = db
        self.min_delay = max(1.05, min_delay)  # The API maximum is 1 request/second >:(
        self.next_allowed = 0.0

    def get_json(self, url: str) -> tuple[int, object | None]:
        cache = self.db.execute("SELECT last_modified, etag FROM http_cache WHERE url=?", (url,)).fetchone()
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if cache:
            if cache[0]:
                headers["If-Modified-Since"] = cache[0]
            if cache[1]:
                headers["If-None-Match"] = cache[1]

        for attempt in range(4):
            if STOP:
                return 0, None
            
            delay = (self.next_allowed - time.monotonic())
            if (delay > 0):
                time.sleep(delay)
            self.next_allowed = (time.monotonic() + self.min_delay)

            # --------------------------------------
            
            try:
                with urlopen(Request(url, headers=headers), timeout=25) as response:
                    payload = json.load(response)
                    status = response.status

                    modified = response.headers.get("Last-Modified")
                    etag = response.headers.get("ETag")
                    if modified or etag:
                        self.db.execute(
                            "INSERT INTO http_cache(url, last_modified, etag) VALUES (?,?,?) "
                            "ON CONFLICT(url) DO UPDATE SET "
                            "last_modified=excluded.last_modified, etag=excluded.etag",
                            (url, modified, etag),
                        )
                        self.db.commit()

                    return status, payload
                
            except HTTPError as exc:
                if (exc.code == 304):
                    return 304, None
                if (exc.code == 404):
                    return 404, None
                if exc.code not in (429, 500, 502, 503, 504):
                    logging.error("HTTP %d: %s", exc.code, url)
                    return exc.code, None

                # ----------------------------------
                
                retry_after = exc.headers.get("Retry-After")
                try:
                    retry_after = max(0.0, float(retry_after)) if retry_after else 0.0
                except ValueError:
                    retry_after = 0.0

                logging.warning("HTTP %d: %s (attempt %d/4)", exc.code, url, (attempt + 1))

            except (URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
                retry_after = 0.0
                logging.warning("Request failed: %s (%s, attempt %d/4)", url, exc, (attempt + 1))
            if (attempt < 3):
                time.sleep(max(retry_after, min(30.0, 2 ** attempt + random.random())))

        return 0, None


def update_catalog(db: sqlite3.Connection, board: str, data: object) -> int:
    """Updates the catalog. Records all of the catalog pages, won't erase historic thread/post records."""
    if not isinstance(data, list):
        raise ValueError(f"Unexpected /{board}/ catalog response: expected a list")
    
    seen_at = utc_now()
    count = 0

    with db:
        db.execute("UPDATE threads SET active=0 WHERE board=?", (board,))
        for page in data:
            for item in page.get("threads", []):
                thread_id = int(item["no"])
                modified = item.get("last_modified")

                db.execute("""
                    INSERT INTO threads (
                        board, thread_id, first_seen_at, last_catalog_seen_at,
                        catalog_last_modified, active, catalog_json
                    ) VALUES (?,?,?,?,?,1,?)
                    ON CONFLICT(board, thread_id) DO UPDATE SET
                        last_catalog_seen_at=excluded.last_catalog_seen_at,
                        catalog_last_modified=excluded.catalog_last_modified,
                        active=1,
                        catalog_json=excluded.catalog_json
                """, (board, thread_id, seen_at, seen_at, modified, json.dumps(item, ensure_ascii=False)))

                count += 1

    return count


def needed_threads(db: sqlite3.Connection, boards: tuple[str, ...], refresh_seconds: int) -> list[tuple[str, int, int | None]]:
    """Downloading unseen/modified threads, occasionally refreshing even if nothing's changed."""
    
    placeholders = ",".join("?" for _ in boards)
    rows = db.execute(f"""
        SELECT board, thread_id, catalog_last_modified, fetched_last_modified,
               last_fetched_at, last_attempt_at
        FROM threads WHERE active=1 AND board IN ({placeholders})
    """, boards).fetchall()

    now = datetime.now(timezone.utc)
    queue = []

    for board, tid, modified, fetched_modified, last_fetched, last_attempt in rows:
        # (delaying retries after failures, but never delaying an ordinary updated thread):
        if (last_attempt and (not last_fetched or last_attempt > last_fetched)):
            elapsed = (now - datetime.fromisoformat(last_attempt)).total_seconds()
            if (elapsed < 60):
                continue
            
        stale = (not last_fetched or (now - datetime.fromisoformat(last_fetched)).total_seconds() >= refresh_seconds)
        if (stale or modified is None or modified != fetched_modified):
            queue.append((board, tid, modified))

    # Fetching recently active/new threads first, this should also work for initial backfill...
    queue.sort(key=lambda x: (x[2] or 0, x[1]), reverse=True)

    return queue


def save_thread(db: sqlite3.Connection, board: str, thread_id: int, posts: list[dict], catalog_modified: int | None) -> tuple[int, int]:
    """Saving a given thread to the DB."""
    observed_at = utc_now()
    added = 0
    changed = 0

    with db:
        for post in posts:
            post_id = int(post["no"])
            raw = json.dumps(post, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            old = db.execute("SELECT content_hash FROM posts WHERE board=? AND post_id=?", (board, post_id)).fetchone()
            
            if (old is None):
                added += 1
            elif (old[0] != digest):
                changed += 1
            
            db.execute("""
                INSERT INTO posts (board, post_id, thread_id, posted_at,
                                   first_seen_at, last_seen_at, content_hash, raw_json)
                VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(board, post_id) DO UPDATE SET
                    last_seen_at=excluded.last_seen_at,
                    content_hash=excluded.content_hash,
                    raw_json=excluded.raw_json
            """, (board, post_id, thread_id, post.get("time"), observed_at, observed_at, digest, raw))
            
            if (old is None or (old[0] != digest)):
                db.execute("""
                    INSERT OR IGNORE INTO post_versions
                    (board, post_id, content_hash, first_observed_at, raw_json)
                    VALUES (?,?,?,?,?)
                """, (board, post_id, digest, observed_at, raw))

        db.execute("""
            UPDATE threads SET fetched_last_modified=?, last_fetched_at=?,
                               last_attempt_at=?
            WHERE board=? AND thread_id=?
        """, (catalog_modified, observed_at, observed_at, board, thread_id))

    return added, changed


def mark_attempt(db: sqlite3.Connection, board: str, thread_id: int) -> None:
    """Marks that an attempt to scrape thread was made, even if the board vanishes or server crashes or something."""
    with db:
        db.execute("UPDATE threads SET last_attempt_at=? WHERE board=? AND thread_id=?", (utc_now(), board, thread_id))


def collect_cycle(db: sqlite3.Connection, client: ChanAPIClient, boards: tuple[str, ...], refresh_seconds: int, max_threads: int | None = None) -> None:
    """Scraping event. This event will e repeated many, many times..."""

    logging.info("Starting catalog scan: %s", ", ".join("/" + b + "/" for b in boards))
    
    for board in boards:
        if STOP:
            return
        
        url = f"{API_ROOT}/{board}/catalog.json"

        status, payload = client.get_json(url)
        if (status == 200): # :D
            try:
                count = update_catalog(db, board, payload)
                logging.info("/%s/: catalog contains %d threads", board, count)
            except (ValueError, KeyError, TypeError) as exc:
                logging.error("/%s/: invalid catalog; preserving previous state: %s", board, exc)
        
        elif (status == 304):
            logging.info("/%s/: catalog unchanged (HTTP 304)", board)
        
        else:
            logging.warning("/%s/: catalog fetch failed (HTTP %d)", board, status)


    queue = needed_threads(db, boards, refresh_seconds)
    if (max_threads is not None):
        queue = queue[:max_threads]
    logging.info("Thread requests queued: %d", len(queue))

    total_added = total_changed = 0
    for i, (board, thread_id, catalog_modified) in enumerate(queue, 1):
        if STOP:
            break
        
        url = f"{API_ROOT}/{board}/thread/{thread_id}.json"

        mark_attempt(db, board, thread_id) # We'll mark it attempted, even if the thread vanishes or the server fails or the earth explodes. 
        
        status, payload = client.get_json(url)
        if (status == 200):
            if (not isinstance(payload, dict) or not isinstance(payload.get("posts"), list)):
                logging.warning("Invalid thread JSON: /%s/ %d", board, thread_id)
                continue
            try:
                added, changed = save_thread(db, board, thread_id, payload["posts"], catalog_modified)
                total_added += added
                total_changed += changed
                if (added or changed):
                    logging.info("[%d/%d] /%s/ %d: +%d posts, %d changed", i, len(queue), board, thread_id, added, changed)
            except (ValueError, KeyError, TypeError) as exc:
                logging.error("Failed to process /%s/ %d: %s", board, thread_id, exc)

        elif (status == 304):
            # Safely update fetch time; content is unchanged.
            with db:
                db.execute("""
                    UPDATE threads SET last_fetched_at=?, fetched_last_modified=?
                    WHERE board=? AND thread_id=?
                """, (utc_now(), catalog_modified, board, thread_id))

        elif (status == 404):
            logging.info("/%s/ thread %d no longer available (HTTP 404)", board, thread_id)

        else:
            logging.warning("/%s/ thread %d: request failed (HTTP %d)", board, thread_id, status)

    logging.info("Cycle complete: %d new posts, %d changed posts", total_added, total_changed)



# MAIN ---------------------------------------------

def main() -> None:
    # Parser specifications ------------------------
    parser = argparse.ArgumentParser(description="Collect public 4Chan posts from boards")
    parser.add_argument("--db", type=Path, default=Path("data/4chan.sqlite3"), help="SQLite output path (default: data/4chan.sqlite3)")
    parser.add_argument("--boards", nargs="+", choices=DEFAULT_BOARDS, default=list(DEFAULT_BOARDS), help="Boards to monitor")
    parser.add_argument("--interval", type=int, default=120, help="Minimum seconds between catalog scans (default: 120)")
    parser.add_argument("--refresh", type=int, default=1800, help="Force thread refresh after N seconds (default: 1800)")
    parser.add_argument("--once", action="store_true", help="Collect one cycle and exit")
    parser.add_argument("--max-threads", type=int, default=None, help="Limit thread downloads per cycle (useful for smoke tests)")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    parser.add_argument("--hours", type=float, help="Stop after this many hours")
    
    args = parser.parse_args()
    if ((args.interval < 10) or (args.refresh < 10) or (args.max_threads is not None and (args.max_threads < 1))):
        parser.error("--interval and --refresh must be >= 10; --max-threads must be >= 1") # Ah ah ah !
    if (args.hours is not None and (args.hours <= 0)):
        parser.error("--hours must be positive")
    
    
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(asctime)s %(levelname)-7s %(message)s")
    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop) #


    # Okay let's get this party started ------------
    db = init_db(args.db)
    client = ChanAPIClient(db)
    boards = tuple(dict.fromkeys(args.boards))
    logging.info("Saving data to %s", args.db.resolve())
    
    try:
        while not STOP:
            started = time.monotonic()
            try:
                collect_cycle(db, client, boards, args.refresh, args.max_threads)
            except Exception:
                logging.exception("Unexpected collection error") # I'm still keeping the long-running collector alive, regardless of weird failures during the cycle.
            if (args.once):
                break

            # -------------------------------------- 
            # In the case that the scan's taking longer than the interval, it would be wise to immediately rescan.
            remaining = max(0.0, args.interval - (time.monotonic() - started)) 
            logging.info("Next scan in %.0f seconds", remaining)
            while ((remaining > 0) and not STOP):
                pause = min(1.0, remaining)
                time.sleep(pause)
                remaining -= pause

    finally:
        db.close()
        logging.info("Collector stopped. Data saved to %s", args.db.resolve())


if __name__ == "__main__":
    main()
