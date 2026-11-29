"""
Preprocessing Tumblr API posts, preserving reblog metadata and trail text.
Outputs a separate SQLite database with one row per post, 
"""
# --------------------------------------------------
import re
import html
import json
import sqlite3
import argparse
import unicodedata
from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone

from preprocessing_config import *
from preprocessing_utils import *

# --------------------------------------------------

def _id_or_none(val):
    return (str(val) if (val is not None and val != "") else None)

def preprocess_tumblr(input_db=DB_TUMBLR, output_db=FILTERED_TUMBLR, filter_by_date= FILTER_BY_DATE, start_date=START_DATE, end_date=END_DATE, drop_textless=DROP_TEXTLESS_POSTS, min_text_length=MIN_TEXT_LENGTH,):
    """
    Building the processed Tumblr DB and returning summary statistics.
    NPF current-post blocks are to be separated from inherited reblog trail content.
    Legacy reblogs whose contributions can't be isolated are to be flagged but preserved in the main posts table.
    """

    inp_db = Path(input_db)
    outp_db = Path(output_db)

    if (min_text_length < 1):
        raise ValueError("Please adjust min_text_length in the config file to be >=1.")
    if ((start_date is not None) and (end_date is not None) and (start_date >= end_date)):
        raise ValueError("Please re-adjust start_date and end_date in the config file so that they're valid.")

    # -----

    summary = {
        "platform":                 "tumblr",
        "input_db":                 str(inp_db.resolve()),
        "output_db":                str(outp_db.resolve()),
        "started_at_utc":           datetime.now(timezone.utc).isoformat(),
        "date_filter_enabled":      bool(filter_by_date),
        "start_date_inclusive":     (start_date.isoformat() if (start_date is not None) else None),
        "end_date_exclusive":       (end_date.isoformat() if (end_date is not None) else None),
        "keyword_filter_enabled":   False,
        "drop_textless":            bool(drop_textless),
        "min_text_length_for_ml":   int(min_text_length),
        "input_posts":              0,
        "malformed_records":        0,
        "missing_post_id":          0,
        "excluded_date":            0,
        "invalid_post_timestamps":  0,
        "excluded_textless":        0,
        "textless_posts_kept":      0,
        "legacy_reblog_ambiguous":  0,
        "reblogs":                  0,
        "saved_posts":              0,
        "ml_eligible_posts":        0,
        "duplicate_output_keys":    0,
    }

    tmp_outp_path = temporary_output_path(inp_db, outp_db)
    print(f"\n[Tumblr] Reading: {inp_db}", flush=True)
    print(f"[Tumblr] Saving to: {outp_db}", flush=True)

    # -----
    try:
        with connect_to(inp_db) as src:
            src.row_factory = sqlite3.Row
            validate_schema(src, "Tumblr", {"raw_json"}) # Just a quick check, all should be fine if the DB is the same.

            with closing(sqlite3.connect(str(tmp_outp_path))) as outp:
                create_output_schema(outp)

                for row in src.execute("SELECT * FROM posts"):
                    summary["input_posts"] += 1
                    post = parse_raw_post(row["raw_json"])
                    if (post is None):
                        summary["malformed_records"] += 1
                        continue

                    if (post.get("id") is not None):
                        post_id = post.get("id")
                    else:
                        if ("post_id" in row.keys()):
                            post_id = row["post_id"]
                        else:
                            post_id = None
                            summary["missing_post_id"] += 1
                            continue

                    created = normalize_timestamps(post.get("timestamp") if (post.get("timestamp") is not None) else post.get("date"))
                    if (created is None):
                        summary["invalid_post_timestamps"] += 1
                    if (not in_date_window(created, start_date, end_date, filter_by_date)):
                        summary["excluded_date"] += 1
                        continue

                    text = tumblr_content(post)
                    has_text = bool(text["text_full"])
                    if (drop_textless and not has_text):
                        summary["excluded_textless"] += 1
                        continue

                    if (not has_text):
                        summary["textless_posts_kept"] += 1
                    if (text["contribution_status"] == "legacy_reblog_ambiguous"):
                        summary["legacy_reblog_ambiguous"] += 1
                    if (text["is_reblog"]):
                        summary["reblogs"] += 1

                    
                    contribution = text["text_original_contribution"]
                    eligable = bool((contribution is not None) and (len(contribution) >= min_text_length))
                    blog = post.get("blog") if (isinstance(post.get("blog"), dict)) else {}
                    blog_name = str(post.get("blog_name") or blog.get("name") or (row["blog_name"] if ("blog_name" in row.keys()) else "") or "") # TODO: this is a whole mess...

                    record = {
                        "platform":                     "tumblr",
                        "post_id":                      str(post_id),
                        "board_or_blog":                blog_name,
                        "thread_id":                    None,
                        "author_id":                    _id_or_none(blog.get("uuid") or post.get("blog_uuid") or blog_name),
                        "created_at_utc":               (created.isoformat() if (created is not None) else None),
                        "collected_at_utc":             best_observed_at(row),
                        "post_url":                     post.get("post_url"),
                        "text_raw":                     text["text_raw"],
                        "text_clean":                   text["text_clean"],
                        "text_full":                    text["text_full"],
                        "text_original_contribution":   contribution,
                        "text_ml":                      normalize_for_ml(contribution or ""),
                        "urls_json":                    json.dumps(tumblr_content_urls(post), ensure_ascii=False),
                        "tags_json":                    json.dumps(post.get("tags") if (isinstance(post.get("tags"), list)) else [], ensure_ascii=False),
                        "reply_to_ids_json":            "[]",
                        "parent_id":                    _id_or_none(post.get("reblogged_from_id")),
                        "reblog_root_id":               _id_or_none(post.get("reblogged_root_id")),
                        "is_reblog":                    int(text["is_reblog"]),
                        "keyword_match":                0,  # No Tumblr keyword filter applied.
                        "thread_relevant":              0,  # Not applicable to Tumblr.
                        "has_text":                     int(has_text),
                        "eligible_for_ml":              int(eligable),
                        "extraction_status":            "ok" if (has_text) else "empty",
                        "contribution_status":          text["contribution_status"],
                    }

                    if (insert_processed_post(outp, record)):
                        summary["saved_posts"] += 1
                        summary["ml_eligible_posts"] += int(eligable)
                    else:
                        summary["duplicate_output_keys"] += 1

                    if ((summary["saved_posts"] % COMMIT_EVERY) == 0):
                        outp.commit()

                finalize_output_schema(outp)
        replace_output(tmp_outp_path, outp_db)
                    
    finally:
        if (tmp_outp_path.exists()):
            tmp_outp_path.unlink()

    # -----

    summary["completed_at_utc"] = datetime.now(timezone.utc).isoformat()
    write_json_atomic(outp_db.parent / "tumblr_preprocessing_summary.json", summary)
    print(f"[Tumblr] Saved: {summary['saved_posts']:,} posts, {summary['ml_eligible_posts']:,} text posts.", flush=True)

    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-db", type=Path, default=DB_TUMBLR)
    parser.add_argument("--output-db", type=Path, default=FILTERED_TUMBLR)
    parser.add_argument("--start-date", type=str, default=START_DATE.isoformat())
    parser.add_argument("--end-date", type=str, default=END_DATE.isoformat())
    parser.add_argument("--no-date-filter", action="store_true")
    parser.add_argument("--drop-textless", action="store_true")
    parser.add_argument("--min-text-length", type=int, default=MIN_TEXT_LENGTH)
    args = parser.parse_args()

    start_date = normalize_timestamps(args.start_date)
    end_date = normalize_timestamps(args.end_date)
    if ((start_date is None) or (end_date is None)):
        parser.error("start_date and end_date must be valid ISO dates.")

    preprocess_tumblr(
        input_db=args.input_db,
        output_db=args.output_db,
        start_date=start_date,
        end_date=end_date,
        filter_by_date=(FILTER_BY_DATE and not args.no_date_filter),
        drop_textless=(DROP_TEXTLESS_POSTS or args.drop_textless),
        min_text_length=args.min_text_length,    
    )

if (__name__ == "__main__"):
    main()
