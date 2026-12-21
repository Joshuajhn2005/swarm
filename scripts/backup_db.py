"""Create a consistent WAL-safe backup of a SWARM SQLite database."""

import argparse
from contextlib import closing
from pathlib import Path
import sqlite3


def backup_sqlite(source: Path, destination: Path) -> None:
    if not source.exists():
        raise FileNotFoundError(f"Source database does not exist: {source}")
    if destination.exists():
        raise FileExistsError(f"Destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_uri = source.resolve().as_uri()
    with closing(sqlite3.connect(f"{source_uri}?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)
    with closing(sqlite3.connect(destination)) as check:
        result = check.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError(f"Backup integrity check failed: {result}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Path to source swarm.sqlite3")
    parser.add_argument("destination", type=Path, help="Path to new backup SQLite file")
    args = parser.parse_args()
    backup_sqlite(args.source, args.destination)
    print(f"Backup verified: {args.destination} ({args.destination.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
