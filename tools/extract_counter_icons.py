#!/usr/bin/env python3
"""Move the number icons out of the ``icon`` table into ``counter_icons``.

The number icons are the generated counter families: ``circle-N``,
``darkcircle-N``, ``square-N``, ``darksquare-N``, ``squircle-N``,
``darksquircle-N``, ``paren-N`` and ``RomanN-paren``.  Icons that merely
contain a digit (``calendar-1``, ``dice-3``, ``wifi-01``) are left alone.

Each one is written to ``counters/<name>.svg``, copied into the
``counter_icons`` table and deleted from ``icon``.  The database is backed up
beside itself first, and the table changes happen in one transaction.

    uv run python tools/extract_counter_icons.py --dry-run
    uv run python tools/extract_counter_icons.py
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

NUMBER_ICON = re.compile(r"(?:(?:dark)?(?:circle|square|squircle)|paren)-\d+|Roman\d+-paren")


def find_number_icons(conn: sqlite3.Connection) -> list[tuple[int, str, str]]:
    """Return ``(rowid, name, svg)`` for every number icon in ``icon``."""
    rows = conn.execute("SELECT rowid, name, svg FROM icon ORDER BY name")
    return [row for row in rows if NUMBER_ICON.fullmatch(row[1])]


def backup_database(conn: sqlite3.Connection, db_path: Path) -> Path:
    """Copy the database to ``<db>.bak.<timestamp>`` and return that path."""
    backup_path = db_path.with_name(f"{db_path.name}.bak.{datetime.now():%Y%m%d-%H%M%S}")
    backup = sqlite3.connect(backup_path)
    try:
        conn.backup(backup)
    finally:
        backup.close()
    return backup_path


def export_files(icons: list[tuple[int, str, str]], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for _, name, svg in icons:
        (out_dir / f"{name}.svg").write_text(svg, encoding="utf-8")


def move_to_counter_table(conn: sqlite3.Connection, icons: list[tuple[int, str, str]]) -> None:
    """Create ``counter_icons``, fill it and delete the originals, atomically."""
    with conn:
        conn.execute("BEGIN")
        conn.execute("CREATE TABLE IF NOT EXISTS counter_icons (name TEXT NOT NULL UNIQUE, svg TEXT NOT NULL)")
        conn.executemany(
            "INSERT INTO counter_icons (name, svg) VALUES (?, ?)",
            [(name, svg) for _, name, svg in icons],
        )
        conn.executemany("DELETE FROM icon WHERE rowid = ?", [(rowid,) for rowid, _, _ in icons])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=ROOT / "calendar.db", help="database to change")
    parser.add_argument("--out", type=Path, default=ROOT / "counters", help="folder for the SVG files")
    parser.add_argument("--dry-run", action="store_true", help="report what would move; change nothing")
    args = parser.parse_args(argv)

    if not args.db.is_file():
        print(f"database not found: {args.db}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(args.db)
    try:
        icons = find_number_icons(conn)
        if not icons:
            print("no number icons in the icon table; nothing to do")
            return 0
        if args.dry_run:
            print("\n".join(name for _, name, _ in icons))
            print(f"{len(icons)} number icons would move to counter_icons")
            return 0

        print(f"backup: {backup_database(conn, args.db)}")
        export_files(icons, args.out)
        move_to_counter_table(conn, icons)
        print(f"moved {len(icons)} icons to counter_icons; SVG files in {args.out}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
