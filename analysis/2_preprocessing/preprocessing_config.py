"""
Shared settings for the Tumblr and 4chan preprocessing pipelines both.
"""

from pathlib import Path
from datetime import datetime, timezone
# --------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

DATA_DIR = PROJECT_ROOT / "data"
FILTERED_DATA_DIR = DATA_DIR / "filtered_data"

# Original datasets:
DB_4CHAN = DATA_DIR / "4chan.sqlite3"
DB_TUMBLR = DATA_DIR / "tumblr.sqlite3"

# Processed datasets:
FILTERED_4CHAN = FILTERED_DATA_DIR / "4chan_filtered.sqlite3"
FILTERED_TUMBLR = FILTERED_DATA_DIR / "tumblr_filtered.sqlite3"
PREPROCESSING_SUMMARY = FILTERED_DATA_DIR / "preprocessing_summary.json"

# --------------------------------------------------

COMMIT_EVERY = 1000 # How often rows shall be committed while writing the processed output:

# For now, 26/10/26 80:30 - 03/11/26 18:30:
FILTER_BY_DATE = True
START_DATE = datetime(2026, 10, 26, 8, 30, tzinfo=timezone.utc)
END_DATE = datetime(2026, 11, 3, 18, 30, tzinfo=timezone.utc)

# --------------------------------------------------
# 4CHAN-SPECIFIC
FILTER_4CHAN_BY_KEYWORDS = True
STRICTNESS_4CHAN = 0.45 # Minimum relevance score required to retain a thread. Higher means stricter.
RELEVANCE_WEIGHTS_4CHAN = { # Relative importance, should sum up to 1.
    "strong":           0.40,
    "opening":          0.25,
    "concentration":    0.20,
    "weak":             0.15
}

STRONG_KEYWORDS = [
    "midterms", "midterm", "2026 midterms", "midterms 2026", "us midterms", "u.s. midterms",
    "senate election", "senate race", "house election", "congressional election",
    "blue wave", "red wave",
    "vote gop", "vote blue"
]
WEAK_KEYWORDS = [
    "election", "elections", "us election", "us elections", "u.s. election", "u.s. elections", "2026 election", "2026 elections", "election 2026", "elections 2026",
    "vote", "votes", "voted", "voter", "voters", "voting", 
    "register to vote", "registering to vote", "voter registration",
    "election day", "early voting",
    "democrat", "democrats", "democratic", "dems",
    "republican", "republicans", "migger", # I saw "migger" in so many threads that I had to include it. 
    "congress", "white house", "house of representatives", "senate",
    "ballot", "ballots", "polling", "gerrymandering",
]

INCLUDE_KEYWORDS_IN_THREAD = STRONG_KEYWORDS + WEAK_KEYWORDS

# --------------------------------------------------
# TUMBLR-SPECIFIC
# The Tumblr scraper scraped posts with relevant election-related tags,
# so there's no need for further keyword-filtering.
# However, I'm going to add the options of dropping textless posts 
# (False by default because they might be useful in propagation/reply analysis).

DROP_TEXTLESS_POSTS = False 
MIN_TEXT_LENGTH = 1
