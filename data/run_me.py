"""
Run this file to re-combine there files into data_restored.7z.
Then extract the intended folders from that file.
"""

from pathlib import Path
import shutil



parts = sorted(Path(".").glob("data.7z.[0-9][0-9][0-9]"))

with open("data_restored.7z", "wb") as output:
    for part in parts:
        with part.open("rb") as f:
            shutil.copyfileobj(f, output)

        print(f"Added: {part}")
