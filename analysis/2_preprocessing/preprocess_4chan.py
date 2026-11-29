"""
This regards the 4chan portion of the dataset only,
we must filter out the non midterm-related threads. 
We will do this based on keywords (the extra bag of words stuff I wrote helped with that).
Either way, filtering out threads which don't include the keywords will be helpful.
"""

import re
import json
import html
import sqlite3
import argparse
from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone

from preprocessing_config import *
from preprocessing_utils import *
# --------------------------------------------------

KEYWORD_PATTERN         = re.compile(r"\b(?:" + "|".join(re.escape(word) for word in INCLUDE_KEYWORDS_IN_THREAD) + r")\b", flags=re.IGNORECASE)
STRONG_KEYWORD_PATTERN  = re.compile(r"\b(?:" + "|".join(re.escape(word) for word in STRONG_KEYWORDS) + r")\b", flags=re.IGNORECASE)
WEAK_KEYWORD_PATTERN    = re.compile(r"\b(?:" + "|".join(re.escape(word) for word in WEAK_KEYWORDS) + r")\b", flags=re.IGNORECASE)

# --------------------------------------------------


def filter_for_keywords(val):
    """Checks a post dictionary or text string for keywords."""
    if (isinstance(val, dict)):
        value = "\n".join(str(val.get(key) or "") for key in ("sub", "com"))
    elif (isinstance(val, str)):
        value = val
    else:
        return False

    return bool(KEYWORD_PATTERN.search(normalize_text(value, is_html=True)))


def calculate_thread_relevance(stats):
    """Calculating a heuristic relevance score (between 0 and 1).
    TODO: reformat. Maybe move some numbers to the config file?"""
    weights = RELEVANCE_WEIGHTS_4CHAN

    # Strng keyword evidence:
    if (stats["op_strong_match"] or (stats["strong_matching_posts"] >= 2)):
        strong_score = 1.0
    elif (stats["strong_matching_posts"] == 1):
        strong_score = 0.5
    else:
        strong_score = 0.0

    # Opening-post evidence:
    if (stats["op_strong_match"]):
        opening_score = 1.0
    elif (stats["op_weak_match"]):
        opening_score = 0.4 #
    else:
        opening_score = 0.0

    # Weak keyword evidence:
    distinct_weak_count  = len(stats["distinct_weak_keywords"])
    if (distinct_weak_count >= 4):
        weak_score = 1.0
    elif (distinct_weak_count >= 2):
        weak_score = 0.5
    else:
        weak_score = 0.0

    # Keyword concentration:
    keyword_ratio = ((stats["keyword_matching_posts"] / stats["total_posts"]) if (stats["total_posts"] > 0) else 0.0)
    if (keyword_ratio >= 0.5):
        concentration_score = 1.0
    elif (keyword_ratio >= 0.25):
        concentration_score = 0.75
    elif (keyword_ratio >= 0.10):
        concentration_score = 0.5
    elif (keyword_ratio >= 0.05):
        concentration_score = 0.25
    else:
        concentration_score = 0.0

    # Fina weighted relevance score:
    relevance_score = (
        (strong_score * weights["strong"])
        + (opening_score * weights["opening"])
        + (weak_score * weights["weak"])
        + (concentration_score * weights["concentration"])
    )

    return round(relevance_score, 6)


def _thread_key(row, post):
    board = str(row["board"] or "")
    thread_id = (row["thread_id"] if (row["thread_id"] is not None) else (post.get("resto") or post.get("no") or row["post_id"]))
    return (board, str(thread_id))


def find_keyword_matches(post):
    """Identifying string and weak keyword matches in a post."""

    raw_text = "\n".join(str(post.get(key) or "") for key in ("sub", "com"))
    text = normalize_text(raw_text, is_html=True)
    strong_match = bool(STRONG_KEYWORD_PATTERN.search(text))
    weak_matches = {match.group().casefold() for match in WEAK_KEYWORD_PATTERN.finditer(text)}
    return strong_match, weak_matches


def preprocess_4chan(
    input_db=DB_4CHAN,
    output_db=FILTERED_4CHAN,
    start_date=START_DATE,
    end_date=END_DATE,
    filter_by_date=FILTER_BY_DATE,
    filter_by_keywords=FILTER_4CHAN_BY_KEYWORDS,
    drop_textless=DROP_TEXTLESS_POSTS,
    min_text_length=MIN_TEXT_LENGTH,
):
    """Buiding the filtered 4chan SQLite database and returning summary statistics.
    
    Thread relevance is determined using a weighted combinarion of 
    - strong keyword evidence
    - opening-post evidence
    - weak keyword evidence
    - keyword concentration (calculated using posts created within the analysis period).

    All valid in-window posts under relevant threads are retained, including empty replies.
    """
    inp_db = Path(input_db)
    outp_db = Path(output_db)
    if (min_text_length < 1):
        raise ValueError("Please adjust min_text_length in the config file to be >=1.") 
    if ((start_date is not None) and (end_date is not None) and (start_date >= end_date)):
        raise ValueError("Please re-adjust start_date and end_date in the config file so that they're valid.")
    if (not (0.0 <= STRICTNESS_4CHAN <= 1.0)):
        raise ValueError("STRICTNESS_4CHAN should be between 0 and 1.")
    if (abs(sum(RELEVANCE_WEIGHTS_4CHAN.values()) - 1.0) > 0.000001):
        raise ValueError("The relevance weights should sum up to 1.0.")
    if (any((weight < 0) for weight in RELEVANCE_WEIGHTS_4CHAN.values())):
        raise ValueError("Relevance weights shouldn't be negative.")

    # -----

    summary = {
        "platform":                         "4chan",
        "input_db":                         str(inp_db.resolve()),
        "output_db":                        str(outp_db.resolve()),
        "started_at_utc":                   datetime.now(timezone.utc).isoformat(),
        "date_filter_enabled":              bool(filter_by_date),
        "start_date_inclusive":             (start_date.isoformat() if (start_date is not None) else None),
        "end_date_exclusive":               (end_date.isoformat() if (end_date is not None) else None),
        "keyword_filter_enabled":           bool(filter_by_keywords),
        "keywords":                         list(INCLUDE_KEYWORDS_IN_THREAD),
        "strong_keywords":                  list(STRONG_KEYWORDS),
        "weak_keywords":                    list(WEAK_KEYWORDS),
        "relevance_weights":                dict(RELEVANCE_WEIGHTS_4CHAN),
        "relevance_threshold":              STRICTNESS_4CHAN,
        "drop_textless":                    bool(drop_textless),
        "min_text_length_for_ml":           int(min_text_length),
        "input_posts":                      0,
        "keyword_matching_posts":           0,
        "keyword_candidate_threads":        0,
        "threads_rejected_by_score":        0,
        "candidate_threads_outside_window": 0,
        "matching_threads":                 0,
        "excluded_posts_by_thread_filter":  0,
        "excluded_date":                    0,
        "invalid_post_timestamps":          0,
        "malformed_records":                0,
        "missing_post_id":                  0,
        "excluded_textless":                0,
        "saved_posts":                      0,
        "ml_eligible_posts":                0,
        "textless_posts_kept":              0,
        "duplicate_output_keys":            0,
    }

    tmp_outp_path = temporary_output_path(inp_db, outp_db)

    print(f"\n[4chan] Reading: {inp_db}", flush=True)
    print(f"[4chan] Saving to: {outp_db}", flush=True)

    # -----
    try:
        with connect_to(inp_db) as src:
            src.row_factory = sqlite3.Row
            validate_schema(src, "4chan", {"board", "thread_id", "post_id", "raw_json"})

            # -----

            matching_threads = set()
            thread_stats = {}

            if (filter_by_keywords):
                # First gathering stats for each thread:
                for row in src.execute("SELECT * FROM posts"):
                    summary["input_posts"] += 1

                    post = parse_raw_post(row["raw_json"])
                    if (post is None):
                        summary["malformed_records"] += 1
                        continue

                    thread_key = _thread_key(row, post)

                    if (thread_key not in thread_stats):
                        thread_stats[thread_key] = {
                            "total_posts":              0,
                            "keyword_matching_posts":   0,
                            "strong_matching_posts":    0,
                            "distinct_weak_keywords":   set(),
                            "op_strong_match":          False,
                            "op_weak_match":            False,
                        }

                    stats = thread_stats[thread_key]

                    # Checking the post's creation date:
                    created = normalize_timestamps(post.get("time") if (post.get("time") is not None) else (row["posted_at"] if ("posted_at" in row.keys()) else None))
                    within_window = in_date_window(created, start_date, end_date, filter_by_date)

                    # Identifying opening post:
                    post_id = (row["post_id"] if (row["post_id"] is not None) else post.get("no"))
                    is_opening_post = (str(post_id) == thread_key[1])
                    if ((not within_window) and (not is_opening_post)): # Will be ignoring out-of-window posts unless they're the OP.
                        continue

                    # ----- KEYWORD-MATCHING -----
                    strong_match, weak_matches = find_keyword_matches(post)
                    matches_keyword = (strong_match or bool(weak_matches))
                    if (is_opening_post): # The OP may provide context outside the window.
                        stats["op_strong_match"] = strong_match
                        stats["op_weak_match"] = bool(weak_matches)
                    if (not within_window): # Else no.
                        continue

                    stats["total_posts"] += 1

                    if (matches_keyword):
                        stats["keyword_matching_posts"] += 1
                        summary["keyword_matching_posts"] += 1

                    if (strong_match):
                        stats["strong_matching_posts"] += 1

                    stats["distinct_weak_keywords"].update(weak_matches)

                # ----- Calculating thread relevance:
                for thread_key, stats in thread_stats.items():
                    has_keyword_evidence = ((stats["keyword_matching_posts"] > 0) or stats["op_strong_match"] or stats["op_weak_match"])
                    if (not has_keyword_evidence):
                        continue

                    summary["keyword_candidate_threads"] += 1

                    if (stats["total_posts"] == 0):
                        summary["candidate_threads_outside_window"] += 1
                        continue

                    relevance_score = calculate_thread_relevance(stats)
                    if (relevance_score >= STRICTNESS_4CHAN):
                        matching_threads.add(thread_key)
                    else:
                        summary["threads_rejected_by_score"] += 1

            else:
                summary["input_posts"] = src.execute("SELECT COUNT(*) FROM posts").fetchone()[0]

            # -----
            
            summary["matching_threads"] = len(matching_threads)
            print(f"[4chan] Input posts: {summary['input_posts']:,}", flush=True)

            if (filter_by_keywords):
                print(
                    f"> Keyword-candidate threads:         {summary['keyword_candidate_threads']:,}\n"
                    f"> Candidate threads outside window:  {summary['candidate_threads_outside_window']:,}\n"
                    f"> Threads rejected by score:         {summary['threads_rejected_by_score']:,}\n"
                    f"> Matching threads:                  {summary['matching_threads']:,}\n"
                    f"> Relevance threshold:               {STRICTNESS_4CHAN}",
                    flush=True
                )
            else:
                print("Thread filtering is disabled.", flush=True)

            # -----
            with closing(sqlite3.connect(str(tmp_outp_path))) as outp:
                create_output_schema(outp)

                for row in src.execute("SELECT * FROM posts"):
                    post = parse_raw_post(row["raw_json"])
                    if (post is None):
                        if (not filter_by_keywords):
                            summary["malformed_records"] += 1
                        continue

                    thread_key = _thread_key(row, post)
                    if (filter_by_keywords and (thread_key not in matching_threads)):
                        summary["excluded_posts_by_thread_filter"] += 1
                        continue

                    created = normalize_timestamps(post.get("time") if (post.get("time") is not None) else (row["posted_at"] if ("posted_at" in row.keys()) else None))
                    if (created is None):
                        summary["invalid_post_timestamps"] += 1
                    if (not in_date_window(created, start_date, end_date, filter_by_date)):
                        summary["excluded_date"] += 1
                        continue

                    post_id = (row["post_id"] if (row["post_id"] is not None) else post.get("no"))
                    if (post_id is None):
                        summary["missing_post_id"] += 1
                        continue


                    # -----
                    subject = post.get("sub") if (isinstance(post.get("sub"), str)) else ""
                    body = post.get("com") if (isinstance(post.get("com"), str)) else ""
                    raw_text = "\n".join(part for part in (subject, body) if (part))
                    clean_text = normalize_text(raw_text, is_html=True)
                    has_text = bool(clean_text)

                    if (drop_textless and not has_text):
                        summary["excluded_textless"] += 1
                        continue

                    eligible = (len(clean_text) >= min_text_length)
                    if (not has_text):
                        summary["textless_posts_kept"] += 1

                    record = {
                        "platform":                     "4chan",
                        "post_id":                      str(post_id),
                        "board_or_blog":                thread_key[0],
                        "thread_id":                    thread_key[1],
                        "author_id":                    None,  # Because 4chan names aren't persistent identities.
                        "created_at_utc":               (created.isoformat() if (created is not None) else None),
                        "collected_at_utc":             best_observed_at(row),
                        "post_url":                     None,
                        "text_raw":                     raw_text,
                        "text_clean":                   clean_text,
                        "text_full":                    clean_text,
                        "text_original_contribution":   clean_text,
                        "text_ml":                      normalize_for_ml(clean_text),
                        "urls_json":                    json.dumps(extract_urls(raw_text), ensure_ascii=False),
                        "tags_json":                    "[]",
                        "reply_to_ids_json":            json.dumps(extract_4chan_reply_ids(body)),
                        "parent_id":                    None,  # Woud point to the thread.
                        "reblog_root_id":               None,
                        "is_reblog":                    0,
                        "keyword_match":                int(filter_for_keywords(post)),
                        "thread_relevant":              1,
                        "has_text":                     int(has_text),
                        "eligible_for_ml":              int(eligible),
                        "extraction_status":            "ok" if (has_text) else "empty",
                        "contribution_status":          "4chan_post",
                    }

                    if (insert_processed_post(outp, record)):
                        summary["saved_posts"] += 1
                        summary["ml_eligible_posts"] += int(eligible)
                    else:
                        summary["duplicate_output_keys"] += 1

                    if ((summary["saved_posts"] % COMMIT_EVERY) == 0):
                        outp.commit()

                finalize_output_schema(outp)
        replace_output(tmp_outp_path, outp_db)
    finally:
        if (tmp_outp_path.exists()):
            tmp_outp_path.unlink()

    summary["completed_at_utc"] = datetime.now(timezone.utc).isoformat()
    write_json_atomic(outp_db.parent / "4chan_preprocessing_summary.json", summary)
    print(f"[4chan] Saved {summary['saved_posts']:,} posts, {summary['ml_eligible_posts']:,} usable for ML (text).", flush=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-db", type=Path, default=DB_4CHAN)
    parser.add_argument("--output-db", type=Path, default=FILTERED_4CHAN)
    parser.add_argument("--start-date", type=str, default=START_DATE.isoformat())
    parser.add_argument("--end-date", type=str, default=END_DATE.isoformat())
    parser.add_argument("--no-date-filter", action="store_true")
    parser.add_argument("--no-keyword-filter", action="store_true")
    parser.add_argument("--drop-textless", action="store_true")
    parser.add_argument("--min-text-length", type=int, default=MIN_TEXT_LENGTH)
    args = parser.parse_args()

    start_date = normalize_timestamps(args.start_date)
    end_date = normalize_timestamps(args.end_date)
    if ((start_date is None) or (end_date is None)):
        parser.error("start_date and end_date must be valid ISO dates.")

    preprocess_4chan(
        input_db=args.input_db,
        output_db=args.output_db,
        start_date=start_date,
        end_date=end_date,
        filter_by_date=(FILTER_BY_DATE and not args.no_date_filter),
        filter_by_keywords=(FILTER_4CHAN_BY_KEYWORDS and not args.no_keyword_filter),
        drop_textless=(DROP_TEXTLESS_POSTS or args.drop_textless),
        min_text_length=args.min_text_length,
    )

if (__name__ == "__main__"):
    main()
