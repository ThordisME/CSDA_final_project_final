"""Shared helpers for both pipelines."""

import re
import os
import json
import sqlite3
import unicodedata
from pathlib import Path
from html import unescape
from contextlib import closing
from html.parser import HTMLParser
from datetime import datetime, timezone
# --------------------------------------------------

URL_PATERN = re.compile(r"https?://[^\s<>\"']+", flags=re.IGNORECASE)
REPLY_PATTERN = re.compile(r"(?<!>)>>\s*(\d+)")

# For both platforms:
OUTPUT_COLUMNS = (
    "platform", "board_or_blog", 
    "thread_id", "post_id", "author_id", "parent_id", "reblog_root_id",
    "urls_json", "reply_to_ids_json", "tags_json",
    "created_at_utc", "collected_at_utc",
    "text_clean", "text_raw", "text_full", "text_ml", "has_text", "text_original_contribution", 
    "post_url", "is_reblog", "keyword_match", "thread_relevant", 
    "eligible_for_ml", "extraction_status", "contribution_status",
)

OUTPUT_COLUMNS_JOINED_STR = ", ".join(OUTPUT_COLUMNS)
OUTPUT_COLUMNS_JOINED_STR_Q = ", ".join("?" for _ in OUTPUT_COLUMNS)
INSERT_SQL = ("INSERT OR IGNORE INTO posts (" + OUTPUT_COLUMNS_JOINED_STR + ") VALUES (" + OUTPUT_COLUMNS_JOINED_STR_Q + ")")

# --------------------------------------------------

SQL_CREATE_OUTPUT_SCHEMA =  """
                            CREATE TABLE posts (
                                platform TEXT NOT NULL,
                                post_id TEXT NOT NULL,
                                board_or_blog TEXT NOT NULL,
                                thread_id TEXT,
                                author_id TEXT,
                                created_at_utc TEXT,
                                collected_at_utc TEXT,
                                post_url TEXT,
                                text_raw TEXT,
                                text_clean TEXT NOT NULL DEFAULT '',
                                text_full TEXT NOT NULL DEFAULT '',
                                text_original_contribution TEXT,
                                text_ml TEXT NOT NULL DEFAULT '',
                                urls_json TEXT NOT NULL DEFAULT '[]',
                                tags_json TEXT NOT NULL DEFAULT '[]',
                                reply_to_ids_json TEXT NOT NULL DEFAULT '[]',
                                parent_id TEXT,
                                reblog_root_id TEXT,
                                is_reblog INTEGER NOT NULL DEFAULT 0,
                                keyword_match INTEGER NOT NULL DEFAULT 0,
                                thread_relevant INTEGER NOT NULL DEFAULT 0,
                                has_text INTEGER NOT NULL DEFAULT 0,
                                eligible_for_ml INTEGER NOT NULL DEFAULT 0,
                                extraction_status TEXT NOT NULL,
                                contribution_status TEXT NOT NULL,
                                PRIMARY KEY (platform, board_or_blog, post_id)
                            );
                            CREATE VIEW ml_posts AS
                                SELECT * FROM posts WHERE eligible_for_ml = 1;
                    """

# --------------------------------------------------
class _TextExtractor(HTMLParser):
    """Extracting HTML text and preserving paragraph/line boundaries."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.tags = {
            "p", "h2", "h1", "h3", # Don't think there's any h3's in there, but I'm not 100% sure so I'll include it.
            "blockquote", "li",
            "br", "div"
        }

    def handle_starttag(self, tag, attrs):  
        if (tag in self.tags):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if ((tag in self.tags) and (tag != "br")): # Not <br> because that has no end.
            self.parts.append("\n")

    def handle_data(self, data):
        # Appends part.
        self.parts.append(data)

    def text(self):
        # Glue.
        return "".join(self.parts)


# --------------------------------------------------
def create_output_schema(conn):
    """Both outputs should expose the same schema and a text-only ML view (makes analysis easier)."""
    conn.executescript(SQL_CREATE_OUTPUT_SCHEMA) # TODO: Maybe I should move the query back down here, actually?


def normalize_text(val, is_html=True):
    """
    Normalizing whitespace and Unicode,
    preserving URLs,punctuation, quotes.

    HTML stripping is enabled for 4chan comments at least.
    Tumblr NPF text blocks should pass is_html=False. Should.
    """
    if (val is None):
        return ""
    text = str(val)

    if (is_html):
        parser = _TextExtractor()
        parser.feed(text)
        parser.close()
        text = parser.text()

    # -----
    text = unescape(text)
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n") # https://stackoverflow.com/questions/15433188/what-is-the-difference-between-r-n-r-and-n
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    # -----

    return text.strip()

    
def normalize_timestamps(val):
    """
    Parsing Unix seconds/milliseconds or ISO/Tumblr dates as UTC datetime.
    Timezone-naive stringsinterpreted as UTC.
    Returns None when value can't be parsed.
    """
    if ((val is None) or (val == "")):
        return None

    try:
        if (isinstance(val, datetime)):
            dt = val
        
        elif (isinstance(val, (int, float)) and (not isinstance(val, bool))):
            secs = float(val)
            if (abs(secs) >= 1e11):
                secs = (secs / 1000.0)
            dt = datetime.fromtimestamp(secs, tz=timezone.utc)
        
        elif (isinstance(val, str)):
            val = val.strip()
            if (not val):
                return None

            fullmatch = re.fullmatch(r"-?\d+(?:\.\d+)?", val)
            if fullmatch:
                return normalize_timestamps(float(val)) # RECUR!!
            
            val = re.sub(r"\s+(?:GMT|UTC)$", "+00:00", val, flags=re.I)
            if (val.endswith("Z") or val.endswith("z")):
                val = (val[:-1] + "+00:00")

            dt = datetime.fromisoformat(val)

        else:
            return None

        if (dt.tzinfo is None):
            dt = dt.replace(tzinfo=timezone.utc)

        return dt.astimezone(timezone.utc)

    except(ValueError, TypeError, OSError, OverflowError):
        return None


def normalize_for_ml(text):
    """Minimally normalizing text for later vectorization."""
    if (not text):
        return ""

    result = URL_PATERN.sub(" URL ", text)
    result = result.casefold()
    return re.sub(r"\s+", " ", result).strip()


def parse_raw_post(raw_json):
    """Returns a parsed API post dict (or None for malformed records)."""
    try:
        result = json.loads(raw_json)
        if (isinstance(result, dict)):
            return result
        else:
            return None
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
        return None


def extract_4chan_reply_ids(text):
    """
    Capturing explicit >>1234 references.
    Thread membership is separate.
    """
    if (not isinstance(text, str)):
        return []
    reply_IDs = list(dict.fromkeys(REPLY_PATTERN.findall(unescape(text))))
    return reply_IDs

def extract_urls(*vals):
    """Extracting distinct URLs and preservingtheir order and query strings"""
    urls = []
    seen = set()

    for val in vals:
        if (not isinstance(val, str)):
            continue
        for match in URL_PATERN.findall(unescape(val)):
            url = match.rstrip(".,!?:;)]}")
            if (url and (url not in seen)):
                seen.add(url)
                urls.append(url)
    
    return urls

def collect_blocks(blocks, candidates):
    """"""
    if (not isinstance(blocks, list)):
        return

    for block in blocks:
        if (not isinstance(block, dict)):
            continue
        if (isinstance(block.get("text"), str)):
            candidates.append(block["text"])
        if ((block.get("type") == "link") and isinstance(block.get("url"), str)):
            candidates.append(block["url"])

def tumblr_content_urls(post):
    """Extracting links and Tumblr NPF link blocks, including reblog trails."""
    candidates = []
    for field in ("body", "caption", "description", "title", "question", "answer"):
        if (isinstance(post.get(field), str)):
            candidates.append(post[field])

        collect_blocks(post.get("content"), candidates)
        for trial_item in (post.get("trail") or []):
            if (isinstance(trial_item, dict)):
                collect_blocks(trial_item.get("content"), candidates)
                if (isinstance(trial_item.get("content"), str)):
                    candidates.append(trial_item["content"])
                if (isinstance(trial_item.get("content_raw"), str)):
                    candidates.append(trial_item["content_raw"])
        
    return extract_urls(*candidates)

    


def extract_npf_text(blocks):
    """Extracting text from NPF blocks without inherited reblog trail blocks."""
    if (not isinstance(blocks, list)):
        return ""


def npf_text(blocks):
    """Extracting text from NPF blowcks (without inherited reblog trail blcoks)."""
    if (not isinstance(blocks, list)):
        return ""

    parts = []
    for block in blocks:
        if (not isinstance(block, dict)):
            continue

        block_type = block.get("type")
        # NPF link-card titles/descriptions can be automatically generated, 
        # so link URLs shall be preserved separately.
        if ((block_type == "text") and isinstance(block.get("text"), str)):
            parts.append(block["text"])

    return normalize_text("\n".join(parts), is_html=False)


def tumblr_content(post):
    """Extracting Tumblr own content, and inherited trail separately when possible."""
    if (isinstance(post.get("content"), list)):
        own_raw = npf_text(post["content"])
        own_text = own_raw
        status = "npf_current_content" if (own_text) else "npf_empty_current_content"
    else:
        fragments = []
        for field in ("title", "body", "caption", "description", "question", "answer"):
            if (isinstance(post.get(field), str) and post[field].strip()):
                fragments.append(post[field])
        own_raw = "\n".join(fragments)
        own_text = normalize_text(own_raw, is_html=True)
        status = "legacy_content" if (own_text) else "empty"

    trail_parts = []
    inherited_trail_entries = 0
    trail = post.get("trail")
    post_id = str(post.get("id") or post.get("id_string") or "")
    # Determines reblog status based on whether the trail contains entries belonging to other posts.
    if (isinstance(trail, list)):
        for item in trail:
            if (not isinstance(item, dict)):
                continue

            # Does this trail entry represent the current post? The one we're currently on?
            trail_post = item.get("post")
            trail_post_id = (trail_post.get("id") if (isinstance(trail_post, dict)) else None)
            is_current = (
                (item.get("is_current_item") is True) 
                or ((trail_post_id is not None) and (post_id != "") and (str(trail_post_id) == post_id))
            )
            if (is_current):
                continue # Shouldn't treat the current post as inherited reblog content.

            inherited_trail_entries += 1

            if (isinstance(item.get("content"), list)):
                part = npf_text(item["content"])
            elif (isinstance(item.get("content"), str)):
                part = normalize_text(item["content"], is_html=True)
            else:
                part = normalize_text(item.get("content_raw") or "", is_html=True)
            if (part):
                trail_parts.append(part)

    has_reblog_metadata = bool(post.get("reblogged_from_id") or post.get("reblogged_from_name") or post.get("reblogged_root_id"))
    is_reblog = (has_reblog_metadata or (inherited_trail_entries > 0))

    if (status == "legacy_content" and is_reblog):
        status = "legacy_reblog_ambiguous"
        own_contribution = None
    else:
        own_contribution = own_text if (own_text) else ""

    full_text = "\n".join(part for part in [own_text] + trail_parts if (part))
    return {
        "text_raw": own_raw,
        "text_clean": own_text,
        "text_full": full_text,
        "text_original_contribution": own_contribution,
        "contribution_status": status,
        "is_reblog": is_reblog,
    }


def insert_processed_post(conn, post):
    vals = tuple(post.get(key) for key in OUTPUT_COLUMNS)
    cursor = conn.execute(INSERT_SQL, vals)
    return (cursor.rowcount == 1)


def in_date_window(timestamp, start_date, end_date, enabled=True):
    """Start-inclusive end-exclusive UTC window."""

    if (not enabled):
        return True
    if (timestamp is None):
        return False

    start_or_later = ((start_date is None) or (timestamp >= start_date))
    end_or_earlier = ((end_date is None) or (timestamp < end_date))

    return (start_or_later and end_or_earlier)


def temporary_output_path(inp_db, outp_db):
    """Using a separate tmp file so that a failed run will still leave the old output intact."""
    inp_db = Path(inp_db).resolve()
    outp_db = Path(outp_db).resolve()

    if (inp_db == outp_db):
        raise ValueError("Please adjust DB_TUMBLR and FILTERED_TUMBLR in the config file so they don't point to the same place.")

    outp_db.parent.mkdir(parents=True, exist_ok=True)
    tmp = outp_db.with_name("." + outp_db.name + ".tmp")
    if (tmp.exists()):
        tmp.unlink()

    return tmp


def replace_output(tmp, outp_db):
    os.replace(str(tmp), str(outp_db))


def write_json_atomic(path, data):
    """Writing a preprocessing summary (witout exposing a half-written JSON file!)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")

    with tmp.open("w", encoding="utf-8") as h:
        json.dump(data, h, indent=3, ensure_ascii=False)
        h.write("\n")

    os.replace(str(tmp), str(path))

def connect_to(db_path):
    """Connecting to DB."""
    db_path = Path(db_path)
    if (not db_path.is_file()):
        raise FileNotFoundError(f"Input database not found: {db_path}")
    return closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True))


def validate_schema(conn, platform, req_columns):
    """Failing early if the expected column is missing"""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(posts)")}
    missing_columns = (set(req_columns) - columns)
    if (missing_columns):
        raise ValueError(f"{platform} posts table is missing the following columns: {missing_columns}")
    return columns


def finalize_output_schema(conn):
    conn.executescript("""
        CREATE INDEX idx_posts_created ON posts(created_at_utc);
        CREATE INDEX idx_posts_thread ON posts(board_or_blog, thread_id);
        CREATE INDEX idx_posts_parent ON posts(parent_id);
        CREATE INDEX idx_posts_eligible ON posts(eligible_for_ml);
    """)
    conn.commit()


def best_observed_at(row):
    """Picking a DB observation timestamp, provided such a column is present."""

    for key in ( # TODO
        "first_seen_at", "first_seen_utc", "first_seen_ts", "first_seen",
        "collected_at", "collected_at_utc", "first_collected_at",
        "observed_at", "observed_at_utc", "seen_at", "first_observed_at",
    ):
        if ((key in row.keys()) and (row[key] is not None)):
            parsed = normalize_timestamps(row[key])
            if (parsed is not None):
                return parsed.isoformat()

    return None
