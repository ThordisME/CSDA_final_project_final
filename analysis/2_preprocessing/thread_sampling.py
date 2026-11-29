"""
This file is here so I can see some examples of threads included or excluded.
I can adjust the filtering based on my findings here.

Current approach:
- Only inspecting threads with posts within the defined time period.
- Classifying keyword-candidate threads using weighted relevance scores.
- Sampling both accepted threads and threads rejected by the score.


python thread_sampling.py --per-group 7 --lines 10 > thread_audit.txt
"""

import sqlite3
import random
import argparse
import textwrap
from contextlib import closing

from preprocessing_config import DB_4CHAN, START_DATE, END_DATE, FILTER_BY_DATE, STRICTNESS_4CHAN
from preprocessing_utils import *
from preprocess_4chan import find_keyword_matches, calculate_thread_relevance, _thread_key


# --------------------------------------------------
# --------------------------------------------------


def collect_thread_information():
    """
    Reads the original 4chan database and gathers thread statistics.
    Uses the same relevance-scoring criteria as preprocess_4chan.py.
    """

    threads = {}

    with connect_to(DB_4CHAN) as conn:
        conn.row_factory = sqlite3.Row

        for row in conn.execute("SELECT * FROM posts"):
            post = parse_raw_post(row["raw_json"])

            if (post is None):
                continue

            thread_key = _thread_key(row, post)

            if (thread_key not in threads):
                threads[thread_key] = {
                    "board":                        thread_key[0],
                    "thread_id":                    thread_key[1],
                    "op":                           None,
                    "op_timestamp":                 None,
                    "op_keyword_match":             False,
                    "op_strong_match":              False,
                    "op_weak_match":                False,
                    "total_posts":                  0,
                    "keyword_matching_posts":       0,
                    "strong_matching_posts":        0,
                    "distinct_weak_keywords":       set(),
                    "keyword_ratio":                0.0,
                    "relevance_score":              0.0,
                    "example_matching_post":        None,
                    "example_non_matching_post":    None,
                    "has_in_window_post":           False,
                }

            thread = threads[thread_key]

            # ----- Date-checking -----
            timestamp = normalize_timestamps(
                post.get("time") if (post.get("time") is not None)
                else (row["posted_at"] if ("posted_at" in row.keys()) else None)
            )
            within_window = in_date_window(timestamp, START_DATE, END_DATE, enabled=FILTER_BY_DATE)

            # ----- Which one's the opening post? -----
            post_id = (row["post_id"] if (row["post_id"] is not None) else post.get("no"))
            is_opening_post = (str(post_id) == thread["thread_id"])
            if ((not within_window) and (not is_opening_post)):
                continue # Ignoring out-of-window posts unless they're the OP.

            # ----- Keyword matching -----

            strong_match, weak_matches = find_keyword_matches(post)
            matches_keyword = (strong_match or bool(weak_matches))

            subject = str(post.get("sub") or "")
            body = str(post.get("com") or "")
            raw_text = "\n".join(part for part in (subject, body) if (part))
            clean_text = normalize_text(raw_text, is_html=True)

            # ----- Saving the opening post -----

            if (is_opening_post):
                thread["op"] = clean_text
                thread["op_timestamp"] = (timestamp.isoformat() if (timestamp is not None) else "Unknown")
                thread["op_keyword_match"] = matches_keyword
                thread["op_strong_match"] = strong_match
                thread["op_weak_match"] = bool(weak_matches)

            if (not within_window):
                continue # Only in-window posts will contribute to remaining stats.

            thread["has_in_window_post"] = True
            thread["total_posts"] += 1

            if (matches_keyword):
                thread["keyword_matching_posts"] += 1

            if (strong_match):
                thread["strong_matching_posts"] += 1

            thread["distinct_weak_keywords"].update(weak_matches)

            # ----- Saving example replies -----

            if ((not is_opening_post) and clean_text):

                if (matches_keyword):
                    if (thread["example_matching_post"] is None):
                        thread["example_matching_post"] = clean_text

                else:
                    if (thread["example_non_matching_post"] is None):
                        thread["example_non_matching_post"] = clean_text

    # ----- Calculating final thread statistics ----
    for thread in threads.values():
        thread["keyword_ratio"] = round((thread["keyword_matching_posts"] / thread["total_posts"]) if (thread["total_posts"] > 0) else 0.0, 3)
        thread["relevance_score"] = calculate_thread_relevance(thread)

    return threads


def select_random_threads(threads, per_group=30, seed=42):
    """
    Separates threads by keyword relevance and samples each group.
    Threads without an available opening post shall be omitted.
    """

    included = []
    excluded = []

    for thread in threads.values():

        if (not thread["has_in_window_post"]): # Inspecting threads relevant to the study period only.
            continue

        if (thread["op"] is None):
            continue

        has_keyword_evidence = ((thread["keyword_matching_posts"] > 0) or thread["op_strong_match"] or thread["op_weak_match"])
        if (not has_keyword_evidence):
            continue

        if (thread["relevance_score"] >= STRICTNESS_4CHAN):
            included.append(thread)
        else:
            excluded.append(thread)

    rng = random.Random(seed)

    included_sample = rng.sample(included, min(per_group, len(included)))

    excluded_sample = rng.sample(excluded, min(per_group, len(excluded)))

    print("\nSAMPLING SUMMARY")
    print("-" * 75)
    print(f"Eligible included threads: {len(included):,}")
    print(f"Eligible excluded threads: {len(excluded):,}")
    print(f"Sampled included threads: {len(included_sample):,}")
    print(f"Sampled excluded threads: {len(excluded_sample):,}")

    return included_sample, excluded_sample


def print_thread(thread, number, max_lines=6, width=100):
    """Prints ONE opening post in a readable format."""

    board = thread["board"]
    thread_id = thread["thread_id"]

    url = f"https://boards.4chan.org/{board}/thread/{thread_id}"

    print("\n" + "-" * 100)

    print(f"THREAD #{number}")
    print(f"Board: /{board}/")
    print(f"Thread ID: {thread_id}")
    print(f"Created: {thread['op_timestamp']}")
    print(f"URL: {url}")
    print(f"Total number of posts (in-window): {thread['total_posts']}")
    print(f"Keyword-matching posts: {thread['keyword_matching_posts']}")
    print(f"Strong keyword-matching posts: {thread['strong_matching_posts']}")
    print(f"Distinct weak keywords: {len(thread['distinct_weak_keywords'])}")
    print(f"Keyword ratio: {thread['keyword_ratio']}")

    print("Opening post matches keywords: " + ("YES" if (thread["op_keyword_match"]) else "NO"))
    print("Opening post matches strong keywords: " + ("YES" if (thread["op_strong_match"]) else "NO"))

    print(f"Relevance score: {thread['relevance_score']:.3f}")
    print(f"Relevance threshold: {STRICTNESS_4CHAN:.3f}")

    print("-" * 100)

    text = thread["op"] or "[No textual content]"

    # Wrapping long lines w/o destroying paragraph boundaries:
    wrapped_lines = []

    for paragraph in text.splitlines():

        if (not paragraph.strip()):
            wrapped_lines.append("")
            continue

        wrapped_lines.extend(textwrap.wrap(paragraph, width=width, break_long_words=False, replace_whitespace=True))

    for line in wrapped_lines[:max_lines]: # Limiting displayed text.
        print(line)

    if (len(wrapped_lines) > max_lines):
        print("[... truncated ...]")

    # ----- Example replies: ----
    examples = [
        ("EXAMPLE KEYWORD-MATCHING REPLY", thread["example_matching_post"]),
        ("EXAMPLE NON-KEYWORD-MATCHING REPLY", thread["example_non_matching_post"]),
    ]

    for example_title, example_text in examples:

        if (not example_text):
            continue

        print("\n" + "-" * 100)
        print(example_title)
        print("-" * 100)

        wrapped_lines = []

        for paragraph in example_text.splitlines():
            if (not paragraph.strip()):
                wrapped_lines.append("")
                continue
            wrapped_lines.extend(textwrap.wrap(paragraph, width=width, break_long_words=False, replace_whitespace=True))

        for line in wrapped_lines[:max_lines]:
            print(line)

        if (len(wrapped_lines) > max_lines):
            print("[... truncated ...]")

    print("-" * 100)


# --------------------------------------------------


def print_sample(threads, title, max_lines=6):
    """Prints a group of sampled threads."""

    print("\n\n")
    print(("#-" * 50) + "#")
    print(title)
    print(("#-" * 50) + "#")

    for i, thread in enumerate(threads, start=1):
        print_thread(thread, number=i, max_lines=max_lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--per-group", type=int, default=30, help="Number of threads to sample from each group.")
    parser.add_argument("--lines", type=int, default=6, help="Maximum displayed lines per opening post.")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for reproducible samples.")
    args = parser.parse_args()

    if ((args.per_group < 1) or (args.lines < 1)):
        parser.error("--per-group and --lines must be positive.")

    print("Reading original 4chan database...")
    print(f"Database: {DB_4CHAN}")

    threads = collect_thread_information()
    print(f"Found {len(threads):,} distinct threads.")

    included, excluded = select_random_threads(threads, per_group=args.per_group, seed=args.seed)
    print_sample(included, title="INCLUDED THREADS (PASSED RELEVANCE SCORE)", max_lines=args.lines)
    print_sample(excluded, title="EXCLUDED THREADS (FAILED RELEVANCE SCORE)", max_lines=args.lines)

if (__name__ == "__main__"):
    main()
