"""
Inspecting the data prior to preprocessing. No altering of data here.
SQLite databases, 1 for 4Chan and 1 for Tumblr.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import html
import re
# --------------------------------------------------



# GLOBALS ------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILES = {"4chan": PROJECT_ROOT / "data" / "4chan.sqlite3", "tumblr": PROJECT_ROOT / "data" / "tumblr.sqlite3"}
DB_4CHAN = DEFAULT_FILES["4chan"]
DB_TUMBLR = DEFAULT_FILES["tumblr"]

# --- SQL QUERIES ----------------------------------
SQL_GET_USER_TABLES = "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
SQL_GET_ALL_TABLES = "SELECT name FROM sqlite_master WHERE type='table'"
SQL_GET_TABLE_NAMES = "SELECT name FROM sqlite_master WHERE type='table'"
SQL_GET_POST_COUNT = 'SELECT count(*) FROM posts'
SQL_GET_DISTINCT_THREAD_PER_BOARD = "SELECT board, count(DISTINCT thread_id) FROM posts GROUP BY board"
SQL_GET_MATCHED_QUERY_TAGS = "SELECT query_tag, count(*) FROM tag_matches GROUP BY query_tag ORDER BY count(*) DESC"
SQL_GET_RAW_JSON = "SELECT raw_json FROM posts WHERE raw_json IS NOT NULL LIMIT ?"
SQL_GET_DISTINCT_BOARDS = "SELECT DISTINCT board FROM posts ORDER BY board"
SQL_GET_ORIGINAL_POSTS_NUM =    """ 
                                SELECT thread_id, post_id, raw_json
                                FROM posts
                                WHERE board = ?
                                    AND post_id = thread_id
                                ORDER BY RANDOM()
                                LIMIT ?
                                """ # The original post will have the same post ID as its thread ID.
SQL_GET_REPLIES_NUM =           """
                                SELECT post_id, raw_json
                                FROM posts
                                WHERE board = ?
                                    AND thread_id = ?
                                    AND post_id != thread_id
                                ORDER BY posted_at ASC
                                LIMIT ?
                                """
SQL_GET_POST_WHERE_JSON =       """
                                SELECT raw_json
                                FROM posts
                                WHERE raw_json IS NOT NULL
                                ORDER BY RANDOM()
                                LIMIT ?
                                """ 


def select_from_table(conn, table):
    query = f"SELECT count(*) FROM {qident(table)}"
    return conn.execute(query)

def null_min_max(conn, field):
    query = f"SELECT sum(CASE WHEN {qident(field)} IS NULL THEN 1 ELSE 0 END), min({qident(field)}), max({qident(field)}) FROM posts"
    return conn.execute(query)

def sql_get_top_group_field_values(conn, group_field):
    query = f"SELECT {qident(group_field)}, count(*) AS n FROM posts GROUP BY {qident(group_field)} ORDER BY n DESC LIMIT 10"
    return conn.execute(query)



# BASIC HELPERS ------------------------------------
def heading(title, heading_len=64):
    """Purely for display. Cnstructs a nice heading."""
    title_len = len(title)
    if (heading_len <= title_len):
        heading_len = (title_len + 4)
    each_side_of_title = int(((heading_len - title_len) - 2) / 2)
    frame_line = ("-" * heading_len)
    side_frame_line = ("-" * each_side_of_title)

    print("\n\n" + frame_line + "\n" + side_frame_line + " " + title + " " + side_frame_line + "\n" + frame_line)


def qident(name):
    """Quotes an SQLite identifier from database metadata."""
    return ('"' + name.replace('"', '""') + '"')


def columns(conn, table):
    """Get columns"""
    query = "PRAGMA table_info(" + qident(table) + ")"
    return [dict(row) for row in conn.execute(query)]


def safe_utc(value):
    """Returns timestampt from value."""
    if (value is None):
        return "NULL"
    
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).isoformat(timespec="seconds")
    except (ValueError, TypeError, OverflowError, OSError):
        return f"unrecognized timestamp: {value!r}"


def make_port_text_readable(value):
    """Converts HTML-formatted post content into readable plain text (for readability purposes)."""
    if (not value):
        return ""

    text = str(value)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(?:p|div|blockquote|li)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)

    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


# OVERVIEWS ----------------------------------------
def table_overview(conn):
    """Overview of tables. """
    tables = [row[0] for row in conn.execute(SQL_GET_USER_TABLES)]

    heading("TABLES AND COLUMNS")

    for table in tables:
        count = select_from_table(conn, table).fetchone()[0]
        print(f"\n{table}: {count:,} rows")
        for column in columns(conn, table):
            marks = []
            if column['pk']:
                marks.append('Primary Key')
            if column['notnull']:
                marks.append('NOT NULL')
            print(f"  {column['name']:<25} {column['type'] or '(unspecified)':<12} {' '.join(marks)}")

    return tables


def post_overview(conn, platform, sample_size, show_samples):
    """Overview of posts."""
    if (not any((row[0] == 'posts') for row in conn.execute(SQL_GET_ALL_TABLES))):
        print("\nNo posts table.Skipping post analysis.")
        return
    
    cols = {c['name'] for c in columns(conn, 'posts')}
    total = conn.execute(SQL_GET_POST_COUNT).fetchone()[0]

    heading(f"{platform.upper()} POSTS: {total:,} UNIQUE STORED ROWS")

    for field in ('posted_at', 'first_seen_at', 'last_seen_at'):
        if (field not in cols):
            continue

        nulls, earliest, latest = null_min_max(conn, field).fetchone()

        part1 = f"{field}: missing={nulls or 0:,}"
        if (field == 'posted_at'):
            part2 = f"first={safe_utc(earliest)}"
            part3 = f"last={safe_utc(latest)}"
        else:
            part2 = f"first={earliest}"
            part3 = f"last={latest}"
        print(f"{part1:<30}{part2:<35}{part3}")


    group_field = ('board' if (platform == '4chan') else 'blog_name')
    if group_field in cols:
        print(f"\nTop {group_field} values:")
        for value, n in sql_get_top_group_field_values(conn, group_field):
            print(f"  {str(value):<35.35} {n:>8,}")

    # ----------------------------------------------
    if ((platform == '4chan') and {'board', 'thread_id'}.issubset(cols)):
        print("\nDistinct threads per board:")
        for board, count in conn.execute(SQL_GET_DISTINCT_THREAD_PER_BOARD):
            print(f"  /{board}/: {count:,}")

    if ((platform == 'tumblr') and ('tag_matches' in [r[0] for r in conn.execute(SQL_GET_TABLE_NAMES)])):
        print("\nMatched query tags (posts can match more than one):")
        for tag, n in conn.execute(SQL_GET_MATCHED_QUERY_TAGS):
            print(f"  {tag!r}: {n:,}")

    if ('raw_json' in cols):
        inspect_json(conn, sample_size, show_samples, cols)



# INSPECTING ---------------------------------------
def inspect_json(conn, sample_size, show_samples, cols):
    heading("RAW JSON FIELD COVERAGE (SAMPLED)")
    
    # NOTE: Sampling here's bounded.
    rows = conn.execute(SQL_GET_RAW_JSON, (sample_size,))
    keys = Counter()
    bad_json = 0
    valid = 0
    examples = []

    for (raw,) in rows:
        try:
            obj = json.loads(raw)
        except (ValueError, TypeError):
            bad_json += 1
            continue
        if not isinstance(obj, dict):
            bad_json += 1
            continue

        valid += 1
        keys.update(obj.keys())
        if (show_samples and (len(examples) < 3)):
            examples.append(obj)

    print(f"Valid sampled objects: {valid}, Invalid/non-object JSON: {bad_json}")

    print("Field presence among sampled objects (not field non-emptiness):")
    for key, count in keys.most_common(35):
        print(f"  {key:<30} {count:>6}/{valid}")
    if (show_samples):
        print("\nSample raw objects (may contain user-generated content):")
        for i, example in enumerate(examples, 1):
            preview = json.dumps(example, ensure_ascii=False, indent=2)
            print(f"\n  Example {i}:\n{preview[:3000]}" + ("... [truncated]" if (len(preview) > 3000) else ""))


def inspect_one(platform, path, sample_size, show_samples):
    """Inspecting one platform (4Chan/Tumblr)."""

    heading(f"DATABASE: {platform.upper()} — {path}")

    if (not path.is_file()):
        print("MISSING: no database at this path. Pass --fourchan-db or --tumblr-db.")
        return

    print(f"Database file size: {path.stat().st_size / (1024 ** 2):.2f} MiB")
    
    # ---
    uri = path.resolve().as_uri() + '?mode=ro' # URI mode=ro ensures SQLite can't create an empty DB on a typo / write to the production collection.
    try:
        with sqlite3.connect(uri, uri=True, timeout=10) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA query_only=ON')
            tables = table_overview(conn)

            if ('posts' in tables):
                post_overview(conn, platform, sample_size, show_samples) # B)

            print_platform_text_examples(platform)


    except sqlite3.Error as exc:
        print(f"SQLite error while inspecting {path}: {exc}")



# PRINTING POST TEXT EXAMPLES ----------------------
def print_platform_text_examples(platform, num_examples=0, num_replies=0):
    """Hideous nested if-statements"""

    if (platform == "4chan"):
        if (num_examples != 0):
            print_4chan_text_examples(num_examples, num_replies)
        else:
            print_4chan_text_examples() # Default values.
    elif (platform == "tumblr"):
        if (num_examples != 0):
            print_tumblr_text_examples(num_examples)
        else:
            print_tumblr_text_examples()
    else:
        print("The rint text example function is not yet implemented for this platform.") # There's never going to be another platform, but alas...


def print_4chan_text_examples(num_examples=2, num_replies=0):
    """Print example 4chan threads, including optional replies, per board."""
    if not DB_4CHAN.exists():
        print(f"Database not found: {DB_4CHAN}")
        return

    with sqlite3.connect(DB_4CHAN.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row

        boards = [row[0] for row in conn.execute(SQL_GET_DISTINCT_BOARDS)]

        for board in boards:
            heading(f"4CHAN /{board}/", heading_len=32)

            threads = conn.execute(SQL_GET_ORIGINAL_POSTS_NUM, (board, num_examples)).fetchall()
            if not threads: # Nothing??
                print("No thread-opening posts found.")
                continue

            for thread in threads:
                post = json.loads(thread["raw_json"])
                text = make_port_text_readable(post.get("com", ""))

                print(f"\nThread: {thread['thread_id']}")
                print(f"Author: {post.get('name') or 'Anonymous'}")
                print(f"Subject: {post.get('sub') or '(none)'}")
                print(f"Text:\n{text or '(no text)'}")

                if (num_replies > 0):
                    replies = conn.execute(SQL_GET_REPLIES_NUM, (board, thread["thread_id"], num_replies)).fetchall()

                    for reply in replies:
                        reply_data = json.loads(reply["raw_json"])
                        reply_text = make_port_text_readable(reply_data.get("com", ""))

                        print(f"\n\t\tReply #{reply['post_id']}")
                        print(f"\t\tAuthor: {reply_data.get('name') or 'Anonymous'}")
                        print(f"\t\tText:\n{reply_text or '(no text)'}")

                print("\n" + ("-" * 32))


def print_tumblr_text_examples(num_examples=3):
    """
    Print example Tumblr posts, including available reblog metadata.
    Things to note:
    - Some Legacy Tumblr posts store text in body/caption. This is unlikely in case of the data I'm collecting. Notably NPF posts may instead store text in content blocks.
    - A Tumblr post can contain reblog metadata without providing the complete reblog chain.
    """
    if not DB_TUMBLR.exists():
        print(f"Database not found: {DB_TUMBLR}")
        return

    with sqlite3.connect(DB_TUMBLR.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row

        rows = conn.execute(SQL_GET_POST_WHERE_JSON, (num_examples,)).fetchall()

        for i, row in enumerate(rows, 1):
            post = json.loads(row["raw_json"])

            heading(f"TUMBLR POST {i}", heading_len=32)

            print(f"Post ID: {post.get('id')}")
            print(f"Blog: {post.get('blog_name')}")
            print(f"Type: {post.get('type')}")
            print(f"Date: {post.get('date')}")
            print(f"Tags: {', '.join(post.get('tags') or [])}")

            # ---
            parts = []

            fields = ("title", "body", "caption", "description")
            for field in fields:
                value = post.get(field)
                if (isinstance(value, str) and value.strip()):
                    parts.append(value)

            for block in post.get("content") or []:
                if (isinstance(block, dict) and (block.get("type") == "text")):
                    parts.append(block.get("text", ""))

            text = make_port_text_readable("\n".join(parts))

            print(f"\nText:\n{text or '(no text extracted)'}")

            # ---
            reblogged_from = post.get("reblogged_from_name")
            reblogged_root = post.get("reblogged_root_name")

            if (reblogged_from or reblogged_root):
                print("\nReblog information:")
                print(f"\t\tReblogged from: {reblogged_from}")
                print(f"\t\tOriginal blog: {reblogged_root}")
                print(f"\t\tParent post ID: {post.get('reblogged_from_id')}")
                print(f"\t\tRoot post ID: {post.get('reblogged_root_id')}")

            print("-" * 32)



# --------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fourchan-db', type=Path, default=DEFAULT_FILES['4chan'])
    parser.add_argument('--tumblr-db', type=Path, default=DEFAULT_FILES['tumblr'])
    parser.add_argument('--json-sample', type=int, default=100, help='Number of posts per DB to examine for raw JSON keys (default 100)')
    parser.add_argument('--show-samples', action='store_true', help='Print three truncated raw JSON posts per database')
    
    args = parser.parse_args()
    if (args.json_sample < 1):
        parser.error('--json-sample must be at least 1')
    for platform, path in [('4chan', args.fourchan_db), ('tumblr', args.tumblr_db)]:
        inspect_one(platform, path, args.json_sample, args.show_samples)

if __name__ == '__main__':
    main()
