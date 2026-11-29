import sqlite3
from pathlib import Path
from contextlib import closing
# --------------------------------------------------

DATA_DIR = Path("../data")

SQL_NAME_AND_TYPE = """
                    SELECT name, type
                    FROM sqlite_master
                    WHERE type IN ('table', 'view')
                    AND name NOT LIKE 'sqlite_%'
                    ORDER BY type, name
                    """
# --------------------------------------------------

DATABASES = {
    "Original 4chan": DATA_DIR / "4chan.sqlite3",
    "Original Tumblr": DATA_DIR / "tumblr.sqlite3",
    "Cleaned 4chan": DATA_DIR / "filtered_data" / "4chan_filtered.sqlite3",
    "Cleaned Tumblr": DATA_DIR / "filtered_data" / "tumblr_filtered.sqlite3",
}


def print_database_columns(name, path):
    if (not path.exists()):
        print(f"Database not found: {path}")
        return

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        print("\n")
        print("-" * 75)
        print(name)
        print("-" * 75)

        objects = conn.execute(SQL_NAME_AND_TYPE).fetchall()
        for object_name, object_type in objects:
            print(f"\n{object_type.upper()}: {object_name}")
            print(f"{'Column':<30} {'Type':<15} {'PK'}")
            print("-" * 55)

            columns = conn.execute(f'PRAGMA table_info("{object_name}")').fetchall()

            for col in columns:
                column_name = col[1]
                column_type = col[2]
                primary_key = col[5]
                print(f"{column_name:<30} {column_type:<15} {primary_key}")


for name, path in DATABASES.items():
    print_database_columns(name, path)
