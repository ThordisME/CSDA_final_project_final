"""
Bag-of-Words to see which words are comparitively common on each website.
This is not really relevant to the project, I'm just curious.


python analysis/aside_BOW_4chan_tumblr.py
python analysis/aside_BOW_4chan_tumblr.py --start-date 2026-10-26 --end-date 2026-10-31
"""
# --------------------------------------------------

from sklearn.feature_extraction.text import CountVectorizer
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from contextlib import closing
import argparse
import sqlite3
import json
import html
import csv
import re



# GLOBALS ------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent.parent
#DEFAULT_FILES = {
#    "4chan": PROJECT_ROOT / "data" / "4chan.sqlite3", 
#    "tumblr": PROJECT_ROOT / "data" / "tumblr.sqlite3"}
DEFAULT_FILES = {
    "4chan": PROJECT_ROOT / "data" / "filtered_data" / "4chan_filtered.sqlite3", 
    "tumblr": PROJECT_ROOT / "data" / "filtered_data" / "tumblr_filtered.sqlite3"}
DB_4CHAN = DEFAULT_FILES["4chan"]
DB_TUMBLR = DEFAULT_FILES["tumblr"]



# --------------------------------------------------
class TextExtractor(HTMLParser):

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if (tag in ("script", "style")):
            self.skip_depth += 1
        elif (tag in ("br", "p", "div", "li", "blockquote")):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if (tag in ("script", "style") and self.skip_depth):
            self.skip_depth -= 1
        elif (tag in ("p", "div", "li", "blockquote")):
            self.parts.append(" ")

    def handle_data(self, data):
        if (not self.skip_depth):
            self.parts.append(data)


def load_posts(db_path, platform, start_ts=None, end_ts=None, max_posts=None):
    """Loading texts from either the raw or the preprocessed SQLite schema.
    (texts, invalid_records, skipped_records).
    """
    db_path = Path(db_path)
    if (not db_path.is_file()):
        raise FileNotFoundError(f"{platform} database not found: {db_path}")

    uri = (db_path.resolve().as_uri() + "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=15)) as db:
        db.execute("PRAGMA query_only=ON")
        columns = {row[1] for row in db.execute("PRAGMA table_info(posts)")}
        if (not columns):
            raise ValueError(f"{platform}: could not find a posts table in {db_path}")

        is_raw = ("raw_json" in columns)
        if (is_raw):
            if ("posted_at" not in columns or "post_id" not in columns):
                raise ValueError(f"{platform}: raw posts table requires posted_at and post_id")
            query = "SELECT raw_json FROM posts WHERE 1=1"
            timestamp_column = "posted_at"
        else:
            # - 4chan: original cleaned post text (including the subject).
            # - Tumblr: text attributable to the current post, when identified.
            preferred = (("text_clean", "text_ml", "text_full") if (platform == "4chan") else ("text_original_contribution", "text_ml", "text_clean"))
            text_column = next((col for col in preferred if (col in columns)), None)
            required = {"created_at_utc", "post_id", "eligible_for_ml"}
            missing = (required - columns)
            if (missing or text_column is None):
                raise ValueError(f"{platform}: filtered posts table has missing columns: {sorted(missing)}, text column found: {text_column}")

            query = (f"SELECT {text_column}, eligible_for_ml FROM posts WHERE 1=1")
            timestamp_column = "created_at_utc"

        params = []
        if (start_ts is not None):
            query += f" AND {timestamp_column} >= ?"
            params.append(start_ts if is_raw else datetime.fromtimestamp(start_ts, tz=timezone.utc).isoformat())
        if (end_ts is not None):
            query += f" AND {timestamp_column} < ?"
            params.append(end_ts if is_raw else datetime.fromtimestamp(end_ts, tz=timezone.utc).isoformat())


        query += f" ORDER BY {timestamp_column}, post_id"
        if (max_posts is not None):
            query += " LIMIT ?"
            params.append(max_posts)

        # ---
        invalid_records = 0
        skipped_records = 0
        texts = []
        extractor = (fourchan_text if (platform == "4chan") else tumblr_text)

        for row in db.execute(query, params):
            if is_raw:
                try:
                    post = json.loads(row[0])
                    if (not isinstance(post, dict)):
                        raise ValueError("not a JSON object")
                    text = extractor(post)
                except (ValueError, TypeError, UnicodeDecodeError):
                    invalid_records += 1
                    continue
            else:
                stored_text, eligible_for_ml = row
                if (not eligible_for_ml):
                    skipped_records += 1
                    continue
                text = clean_for_bow(stored_text or "")

            if text:
                texts.append(text)
            else:
                skipped_records += 1

    return texts, invalid_records, skipped_records

# --------------------------------------------------
def html_to_text(value):
    if (not isinstance(value, str) or not value):
        return ""
    parser = TextExtractor()
    parser.feed(value)
    parser.close()
    return html.unescape("".join(parser.parts))


def clean_for_bow(text):
    """Removing link addresses and normalizing whitespace"""
    text = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE).sub(" ", text)
    return " ".join(text.split())


def fourchan_text(post):
    # Including the original post subject when present.
    return clean_for_bow(" ".join(filter(None, [html_to_text(post.get("sub")), html_to_text(post.get("com")),])))


def tumblr_text(post):
    # Modern Tumblr NPF: "content" describes this post, "trail" contains reblogged predecessors.
    content = post.get("content")
    if isinstance(content, list):
        parts = [html_to_text(block.get("text")) for block in content if (isinstance(block, dict) and (block.get("type") == "text"))]
        if (parts):
            return clean_for_bow(" ".join(parts))

    # Legacy Tumblr fields... A legacy reblog's body/caption may include prior content, this fallback can't reliably separate inherited quotations.
    parts = [html_to_text(post.get(key)) for key in ("title", "body", "caption", "description")]
    return clean_for_bow(" ".join(p for p in parts if p))


def date_to_epoch(day):
    if (day is None):
        return None
    
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def word_rows(vectorizer, matrix, platform_index, top):
    """Getting (term, raw count, docs containing it, per-10k frequency) rows."""
    terms = vectorizer.get_feature_names_out()
    platform_matrix = matrix[platform_index]
    total = int(platform_matrix.sum())
    counts = platform_matrix.sum(axis=0).A1
    doc_counts = platform_matrix.getnnz(axis=0)
    order = counts.argsort()[::-1][:top]
    return [(terms[i], int(counts[i]), int(doc_counts[i]), (10000 * float(counts[i]) / total) if total else 0.0) for i in order if (counts[i] > 0)]


def print_ranked(platform, rows, count, feature_tokens):
    print(f"\n{'-' * 75}")
    print(f"{platform.upper()}: {count:,} text posts, {feature_tokens:,} term occurrences")
    print("-" * 75)
    print(f"{'Term':<28} {'Count':>9} {'Posts':>9} {'Per 10k':>10}")
    print("-" * 75)
    for term, n, docs, rate in rows:
        print(f"{term[:28]:<28} {n:>9,} {docs:>9,} {rate:>10.1f}")


# --------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fourchan-db", type=Path, default=DB_4CHAN)
    parser.add_argument("--tumblr-db", type=Path, default=DB_TUMBLR)
    parser.add_argument("--top", type=int, default=20, help="Most common terms to show per platform.")
    parser.add_argument("--ngram-max", type=int, choices=[1, 2, 3], default=1, help="Include unigrams, bigrams/trigrams?")
    parser.add_argument("--keep-stopwords", action="store_true", help="To keep common English words such as 'the' and 'and'.")
    parser.add_argument("--start-date", type=str, metavar="YYYY-MM-DD", help="First post date to include, UTC (inclusive).")
    parser.add_argument("--end-date", type=str, metavar="YYYY-MM-DD", help="First post date to exclude, UTC (exclusive).")
    parser.add_argument("--max-posts", type=int, help="Maximum records to read per platform (earliest first).")
    parser.add_argument("--csv", type=Path, help="Output CSV for top terms on each platform.")
    args = parser.parse_args()


    if ((args.top < 1) or (args.max_posts is not None and args.max_posts < 1)):
        parser.error("--top and --max-posts must be positive")
    try:
        start_ts = date_to_epoch(args.start_date)
        end_ts = date_to_epoch(args.end_date)
    except ValueError:
        parser.error("Use YYYY-MM-DD for --start-date and --end-date.")
    if ((start_ts is not None) and (end_ts is not None) and (start_ts >= end_ts)):
        parser.error("--end-date must be after --start-date.")

    # -------------------------

    datasets = {}
    for platform, db_path in (("4chan", args.fourchan_db), ("tumblr", args.tumblr_db)):
        texts, bad, empty = load_posts(
            db_path, platform, start_ts, end_ts, args.max_posts)
        datasets[platform] = texts
        print(f"{platform}: {len(texts):,} text posts - {empty:,} empty/ineligible records - {bad:,} invalid records.")

    all_texts = (datasets["4chan"] + datasets["tumblr"])
    if (not all_texts):
        parser.exit(1, "No usable text found in either database.\n")

    vectorizer = CountVectorizer(stop_words=None if args.keep_stopwords else "english", ngram_range=(1, args.ngram_max), lowercase=True, token_pattern=r"(?u)\b\w\w+\b")
    try:
        matrix = vectorizer.fit_transform(all_texts)
    except ValueError as exc:
        parser.exit(1, f"No usable vocabulary: {exc}\n")

    split = len(datasets["4chan"])
    indices = {"4chan": slice(0, split), "tumblr": slice(split, len(all_texts))}
    rows_by_platform = {}
    for platform in ("4chan", "tumblr"):
        subset = matrix[indices[platform]]
        rows = word_rows(vectorizer, matrix, indices[platform], args.top)
        rows_by_platform[platform] = rows
        print_ranked(platform, rows, len(datasets[platform]), int(subset.sum()))

    if args.csv:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with args.csv.open("w", newline="", encoding="utf-8-sig") as out:
            writer = csv.writer(out)
            writer.writerow(["platform", "term", "count", "posts", "per_10k_terms"])
            for platform, rows in rows_by_platform.items():
                for term, n, posts, rate in rows:
                    writer.writerow([platform, term, n, posts, round(rate, 3)])
        print(f"\nSaved: {args.csv}")


if __name__ == "__main__":
    main()
