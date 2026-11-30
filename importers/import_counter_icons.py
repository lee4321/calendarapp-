#!/usr/bin/env python3
"""Import SVG files from a folder into the calendar.db counter_icons table.

Each file's stem becomes the icon name.  Names are matched without regard to
case, as icon lookup does.  An ``icon`` table row with the same name takes
precedence at lookup, so such files are reported: they are stored but not drawn.

    uv run python importers/import_counter_icons.py <folder>
    uv run python importers/import_counter_icons.py <folder> --replace
    uv run python importers/import_counter_icons.py <folder> --dry-run
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ImportResult:
    inserted: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    shadowed: list[str] = field(default_factory=list)


def ensure_counter_table(conn: sqlite3.Connection) -> None:
    """Create the counter_icons table if it does not exist yet."""
    conn.execute("CREATE TABLE IF NOT EXISTS counter_icons (name TEXT NOT NULL UNIQUE, svg TEXT NOT NULL)")


def read_svg(path: Path) -> str | None:
    """Return the file's text, or None if it is not a readable SVG document."""
    try:
        text = path.read_text(encoding="utf-8")
        root = ET.fromstring(path.read_bytes())
    except (OSError, UnicodeDecodeError, ET.ParseError):
        return None
    return text if root.tag.rsplit("}", 1)[-1] == "svg" else None


def _icon_table_names(conn: sqlite3.Connection) -> set[str]:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'icon'").fetchone():
        return set()
    return {str(row[0]).strip().lower() for row in conn.execute("SELECT name FROM icon")}


def import_counter_icons(
    svg_files: list[Path], db_path: Path, *, replace: bool = False, dry_run: bool = False
) -> ImportResult:
    """Import *svg_files* in one transaction, rolled back on error or dry run."""
    result = ImportResult()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("BEGIN")
        ensure_counter_table(conn)
        icon_names = _icon_table_names(conn)

        for svg_file in svg_files:
            name = svg_file.stem
            svg = read_svg(svg_file)
            if svg is None:
                result.invalid.append(svg_file.name)
                continue

            exists = conn.execute(
                "SELECT 1 FROM counter_icons WHERE lower(name) = lower(?) LIMIT 1", (name,)
            ).fetchone()
            if exists and not replace:
                result.skipped.append(name)
                continue
            if exists:
                conn.execute("DELETE FROM counter_icons WHERE lower(name) = lower(?)", (name,))

            conn.execute("INSERT INTO counter_icons (name, svg) VALUES (?, ?)", (name, svg))
            (result.replaced if exists else result.inserted).append(name)
            if name.lower() in icon_names:
                result.shadowed.append(name)

        if dry_run:
            conn.rollback()
        else:
            conn.commit()
    finally:
        # Closing an uncommitted connection discards its changes.
        conn.close()
    return result


def _preview(names: list[str], limit: int = 10) -> str:
    more = f", and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import .svg files into the counter_icons table.")
    parser.add_argument("folder", type=Path, help="Path to folder containing .svg files")
    parser.add_argument(
        "--db",
        type=Path,
        default=Path("calendar.db"),
        help="Path to SQLite database (default: calendar.db)",
    )
    parser.add_argument("--replace", action="store_true", help="Replace existing counter icons with the same name")
    parser.add_argument("--dry-run", action="store_true", help="Report what would happen; change nothing")
    args = parser.parse_args(argv)

    if not args.folder.is_dir():
        parser.error(f"Not a directory: {args.folder}")
    if not args.db.is_file():
        parser.error(f"Database not found: {args.db}")

    svg_files = sorted(p for p in args.folder.iterdir() if p.suffix.lower() == ".svg" and p.is_file())
    if not svg_files:
        print(f"No SVG files found in {args.folder}")
        return 0

    result = import_counter_icons(svg_files, args.db, replace=args.replace, dry_run=args.dry_run)

    prefix = "Dry run, nothing changed. " if args.dry_run else ""
    print(
        f"{prefix}Processed {len(svg_files)} SVG(s): inserted={len(result.inserted)}, "
        f"replaced={len(result.replaced)}, skipped={len(result.skipped)}, invalid={len(result.invalid)}"
    )
    if result.shadowed:
        print(
            f"Warning: {len(result.shadowed)} name(s) also in the icon table, which takes precedence: "
            f"{_preview(result.shadowed)}",
            file=sys.stderr,
        )
    if result.invalid:
        print(f"Not valid SVG: {_preview(result.invalid)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
