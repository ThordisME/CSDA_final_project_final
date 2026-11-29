"""
Reports and provider graphs for hourly observations.

- Counts rows in post_versions by their first_observed_at hour. 
  These are first-seen JSON versions, so not necessarily unique posts.
- Produces PNG (300 dpi) and vector SVG figures, one per
  platform, while preserving the original hourly console report.

python observations_per_hour_w_graphs.py
   and
python observations_per_hour_w_graphs.py --start-time "2026-10-26T08:30:00" --end-time "2026-11-03T18:30:00" --out-dir "figures/date_filtered"
"""

import sqlite3
import argparse
from pathlib import Path
from datetime import datetime, timedelta
from __future__ import annotations
# --------------------------------------------------

DATABASES = {
    "4chan": "../../data/4chan.sqlite3",
    "Tumblr": "../../data/tumblr.sqlite3",
}

SQL_get_rows =  """
                SELECT substr(first_observed_at, 1, 13) AS hour,
                    COUNT(*) AS observations
                FROM post_versions
                WHERE first_observed_at IS NOT NULL
                    AND (? IS NULL OR julianday(first_observed_at) >= julianday(?))
                    AND (? IS NULL OR julianday(first_observed_at) < julianday(?))
                GROUP BY hour
                ORDER BY hour
                """

# --------------------------------------------------

def get_observations_by_hour(db_path: str | Path, start_time: str | None = None, end_time: str | None = None) -> list[tuple[datetime, int]]:
    """Reading hourly counts of first-observed post JSON versions (UTC)."""

    path = Path(db_path).expanduser().resolve()
    if (not path.is_file()):
        raise FileNotFoundError(f"Database not found: {path}")

    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db: # Let's not accidentally create a new shiny (empty) database
        rows = db.execute(SQL_get_rows, (start_time, start_time, end_time, end_time)).fetchall()

    return [(datetime.strptime(hour, "%Y-%m-%dT%H"), int(count)) for hour, count in rows]


def print_hourly_report(platform: str, rows: list[tuple[datetime, int]], sep_count: int = 65) -> None:
    """Preserving the original report, including gaps between observed hours."""
    print(f"\n{'-' * sep_count}")
    print(f"{platform}: OBSERVATIONS BY HOUR (UTC)")
    print("-" * sep_count)

    if not rows:
        print("No observations found.")
        return

    previous_hour: datetime | None = None
    for current_hour, count in rows:
        if (previous_hour is not None):
            gap_hours = (int((current_hour - previous_hour).total_seconds() / 3600) - 1)
            if (gap_hours > 0):
                print(f"  >>> GAP: {gap_hours} hour(s) without newly observed versions")

        print(f"{current_hour:%Y-%m-%dT%H}:00 UTC  |  {count:>6,} observations")
        previous_hour = current_hour


def complete_hourly_series(rows: list[tuple[datetime, int]]) -> list[tuple[datetime, int]]:
    """Inserting zero-count  hours between the first and last recorded observations.
    (no newly recorded version).
    """
    if (not rows):
        return []

    by_hour = dict(rows)
    result = []
    current = rows[0][0]
    end = rows[-1][0]

    while (current <= end):
        result.append((current, by_hour.get(current, 0)))
        current += timedelta(hours=1)

    return result


def plot_observations_by_hour(platform: str, rows: list[tuple[datetime, int]], output_dir: str | Path = "figures") -> tuple[Path, Path] | None:
    """Saving a paper-ready plot as both 300-dpi PNG and editable vector SVG.
    Each platform gets its own figure and y-axis.
    """
    if (not rows):
        print(f"No {platform} data to plot; skipping figure.")
        return None

    # Import only when plotting is requested, so an informative error can be
    # shown if matplotlib is not installed.
    try:
        import matplotlib
        matplotlib.use("Agg")  # Suitable for headless scripts and servers.
        import matplotlib.dates as mdates
        import matplotlib.pyplot as plt
        from matplotlib.ticker import MaxNLocator, StrMethodFormatter
    except ImportError as exc:
        raise RuntimeError("Matplotlib is required: pip install matplotlib") from exc

    series = complete_hourly_series(rows)
    hours = [hour for hour, _ in series]
    counts = [count for _, count in series]

    # High-resolution single-panel figure, suitable for a paper or appendix.
    fig, ax = plt.subplots(figsize=(10.5, 4.4), layout="constrained")
    if (len(hours) <= 48):
        # Discrete hourly counts are easiest to read as bars for short runs.
        ax.bar(hours, counts, width=0.032, linewidth=0)
    else:
        ax.plot(hours, counts, linewidth=1.65)
        ax.fill_between(hours, counts, alpha=0.10)

    ax.set_title(f"{platform}, hourly observations", fontsize=15, pad=13)
    ax.set_ylabel("Newly observed JSON versions", fontsize=11)
    ax.set_xlabel("Time (UTC)", fontsize=11, labelpad=9)
    ax.set_ylim(bottom=0)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=6, integer=True))
    ax.yaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
    ax.grid(axis="y", alpha=0.22, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)

    locator = mdates.AutoDateLocator(minticks=4, maxticks=9)
    ax.xaxis.set_major_locator(locator)
    ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
    ax.margins(x=0.015)

    out = Path(output_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    stem = "4chan" if platform.lower() == "4chan" else "tumblr"
    png_path = out / f"{stem}_observations_by_hour.png"
    svg_path = out / f"{stem}_observations_by_hour.svg"
    fig.savefig(png_path, dpi=300, bbox_inches="tight", pad_inches=0.2)
    fig.savefig(svg_path, bbox_inches="tight", pad_inches=0.2)
    plt.close(fig)
    return png_path, svg_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fourchan-db", default=DATABASES["4chan"], help="Path to 4chan SQLite database")
    parser.add_argument("--tumblr-db", default=DATABASES["Tumblr"], help="Path to Tumblr SQLite database")
    parser.add_argument("--out-dir", default="figures", help="Directory to save PNG and SVG graphs")
    parser.add_argument("--start-time", default=None, type=str, help="Start of observation period (UTC, inclusive).")
    parser.add_argument("--end-time", default=None, type=str, help="End of observation period (UTC, exclusive).")
    args = parser.parse_args()
    # ---

    try:
        start = (datetime.fromisoformat(args.start_time) if (args.start_time is not None) else None)
        end = (datetime.fromisoformat(args.end_time) if (args.end_time is not None) else None)

        if ((start is not None) and (end is not None) and (start >= end)):
            parser.error("start_time must precede end_time.")

    except (ValueError, TypeError):
        parser.error("Please provide valid ISO timestamps.")

    # ---

    for platform, db_path in (("4chan", args.fourchan_db), ("Tumblr", args.tumblr_db)):
        rows = get_observations_by_hour(db_path, start_time=args.start_time, end_time=args.end_time)
        print_hourly_report(platform, rows)
        paths = plot_observations_by_hour(platform, rows, args.out_dir)
        if paths:
            print(f"\nGraph saved: {paths[0]}")
            print(f"Vector version: {paths[1]}")


if __name__ == "__main__":
    main()
