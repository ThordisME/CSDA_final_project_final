#!/usr/bin/env python3
"""
Runs the 2 scrapers for a fixed # of hours.

Test run:       python run_collectors.py --hours 3     (just to see how much data is coming in per the hour, circa)
A day's worth:  python run_collectors.py --hours 24
... etc.

Both collectors use the current Python interpreter. 
Databases are stored in the project's data/ folder (next to collectors/), regardless of working directory.
Set TUMBLR_API_KEY in the environment or in the Tumblr collector beforehand.
"""
# --------------------------------------------------

from __future__ import annotations
import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys
import time



# GLOBALS ------------------------------------------
HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent if HERE.name.lower() == "collectors" else HERE
DATA_DIR = PROJECT_ROOT / "data"



# MY 2 LITTLE HELPERS ------------------------------
def locate(names):
    """Finds wanted scraper files."""
    for name in names:
        path = HERE / name
        if (path.is_file()):
            return path
    raise FileNotFoundError(f"Cannot find any of {', '.join(names)} in {HERE}.")


def stop_process(proc, label):
    """Ceases the scraping operation."""
    if (proc.poll() is not None): # >:(
        return

    print(f"Stopping {label} (PID {proc.pid})...", flush=True)

    try:
        if (os.name == "nt"): # Windows NT kernel lineage.
            proc.send_signal(signal.CTRL_BREAK_EVENT) # Lets python's signal handler finish its current req and close its SQLite connection cleanly.
        else:
            proc.send_signal(signal.SIGINT)

    except (OSError, ValueError):
        pass # Not much to be done, I suppose.



# --------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=float, required=True, help="Run both collectors for this many hours (e.g. 1, 3, 0.1)")
    args = parser.parse_args()
    if (args.hours <= 0):
        parser.error("--hours must be greater than zero")

    # ---------

    try:
        fourchan = locate(("fourchan_scraper.py",))
        tumblr = locate(("tumblr_scraper.py",))
    except FileNotFoundError as exc:
        parser.error(str(exc))

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    jobs = [
        ("4chan", [sys.executable, "-u", str(fourchan), "--db", str(DATA_DIR / "4chan.sqlite3")]),
        ("Tumblr", [sys.executable, "-u", str(tumblr), "--db", str(DATA_DIR / "tumblr.sqlite3")]),
    ]

    processes = []
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if (os.name == "nt") else 0
    deadline = (time.monotonic() + args.hours * 3600)
    print(f"Running for {args.hours:g} hour(s). Data directory: {DATA_DIR}", flush=True)

    try:
        for label, cmd in jobs:
            proc = subprocess.Popen(cmd, cwd=str(HERE), creationflags=creationflags)
            processes.append((label, proc))
            print(f"Started {label}: PID {proc.pid}", flush=True)

        while (time.monotonic() < deadline):
            for label, proc in processes:
                code = proc.poll()

                if (code is not None):
                    print(f"{label} exited unexpectedly with code {code}. \nStopping the other collector.", file=sys.stderr, flush=True)
                    return 1
                
            time.sleep(min(1, max(0, deadline - time.monotonic())))

        print("Requested duration reached.", flush=True)
        return 0

    
    except KeyboardInterrupt:
        print("\nInterrupted by user.", flush=True)
        return 130
    
    finally:
        for label, proc in processes:
            stop_process(proc, label)

        # Giving the scrapers a little time to finish their current API request and commit:
        for label, proc in processes:
            if (proc.poll() is None):
                try:
                    proc.wait(timeout=15)

                except subprocess.TimeoutExpired:
                    print(f"{label} did not stop within 15 seconds; terminating.", flush=True)
                    proc.terminate()

                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()

        print("Both collectors stopped.", flush=True)



# --------------------------------------------------
if __name__ == "__main__":
    sys.exit(main())
