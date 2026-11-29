"""
Runs the Tumblr and 4chan preprocessing scripts.
Basic run:
- python analysis/2_preprocessing/run_preprocessing.py
"""

from datetime import datetime, timezone
from pathlib import Path
import argparse

from preprocessing_config import *
from preprocess_4chan import preprocess_4chan
from preprocess_tumblr import preprocess_tumblr
from preprocessing_utils import normalize_timestamps, write_json_atomic
# --------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=("both", "4chan", "tumblr"), default="both")
    parser.add_argument("--fourchan-db", type=Path, default=DB_4CHAN)
    parser.add_argument("--tumblr-db", type=Path, default=DB_TUMBLR)
    parser.add_argument("--fourchan-output", type=Path, default=FILTERED_4CHAN)
    parser.add_argument("--tumblr-output", type=Path, default=FILTERED_TUMBLR)
    parser.add_argument("--start-date", type=str, default=START_DATE.isoformat())
    parser.add_argument("--end-date", type=str, default=END_DATE.isoformat())
    parser.add_argument("--no-date-filter", action="store_true")
    parser.add_argument("--no-keyword-filter", action="store_true", help="Disable 4chan thread filtering")
    parser.add_argument("--drop-textless", action="store_true", help="Omit empty posts even from relationship data")
    parser.add_argument("--min-text-length", type=int, default=MIN_TEXT_LENGTH)
    args = parser.parse_args()

    start_date = normalize_timestamps(args.start_date)
    end_date = normalize_timestamps(args.end_date)
    if ((start_date is None) or (end_date is None)):
        parser.error("--start-date and --end-date must be valid ISO dates.")
    if (start_date >= end_date):
        parser.error("--start-date must be earlier than --end-date.")
    if (args.min_text_length < 1):
        parser.error("--min-text-length must be >= 1.")

    # ----------

    summaries = {}
    if (args.platform in ("both", "4chan")):
        summaries["4chan"] = preprocess_4chan(
            input_db=args.fourchan_db,
            output_db=args.fourchan_output,
            start_date=start_date,
            end_date=end_date,
            filter_by_date=(FILTER_BY_DATE and not args.no_date_filter),
            filter_by_keywords=(FILTER_4CHAN_BY_KEYWORDS and not args.no_keyword_filter),
            drop_textless=(DROP_TEXTLESS_POSTS or args.drop_textless),
            min_text_length=args.min_text_length,
        )

    if (args.platform in ("both", "tumblr")):
        summaries["tumblr"] = preprocess_tumblr(
            input_db=args.tumblr_db,
            output_db=args.tumblr_output,
            start_date=start_date,
            end_date=end_date,
            filter_by_date=(FILTER_BY_DATE and not args.no_date_filter),
            drop_textless=(DROP_TEXTLESS_POSTS or args.drop_textless),
            min_text_length=args.min_text_length,
        )


    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "platforms": summaries,
    }
    write_json_atomic(PREPROCESSING_SUMMARY, report)
    print(f"\nAll selected pipelines completed. Summary: {PREPROCESSING_SUMMARY}")
    return report

if (__name__ == "__main__"):
    main()
