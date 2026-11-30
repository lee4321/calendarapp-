"""Number icons moved to ``counter_icons`` must stay resolvable by name."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from importers import import_counter_icons
from shared.db_access import CalendarDB
from tools import extract_counter_icons


def _icon_db(path: Path, rows: list[tuple[str, str | None, str]]) -> Path:
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("CREATE TABLE icon (filename TEXT, name TEXT NOT NULL, alternativenames TEXT, svg TEXT NOT NULL)")
        conn.executemany("INSERT INTO icon (name, alternativenames, svg) VALUES (?, ?, ?)", rows)
    conn.close()
    return path


def _names(db_path: Path, table: str) -> list[str]:
    conn = sqlite3.connect(db_path)
    try:
        return [r[0] for r in conn.execute(f"SELECT name FROM {table} ORDER BY name")]
    finally:
        conn.close()


def _tables(db_path: Path) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()


def test_script_moves_only_number_icons_and_lookup_is_unchanged(tmp_path):
    counters = ["Roman4-paren", "circle-7", "darksquare-04", "paren-00"]
    others = ["calendar-1", "circle-arrow-up-01", "rocket"]
    db_path = _icon_db(tmp_path / "icons.db", [(n, None, f"<svg id='{n}'/>") for n in counters + others])
    before = CalendarDB(str(db_path)).get_icon_svg_map()

    assert extract_counter_icons.main(["--db", str(db_path), "--out", str(tmp_path / "counters")]) == 0

    assert _names(db_path, "counter_icons") == counters
    assert _names(db_path, "icon") == others
    assert sorted(p.stem for p in (tmp_path / "counters").iterdir()) == sorted(counters)
    assert CalendarDB(str(db_path)).get_icon_svg_map() == before


def test_lookup_precedence_between_the_two_tables(tmp_path):
    db_path = _icon_db(
        tmp_path / "icons.db",
        [("circle-1", None, "reimported"), ("rocket", "circle-2", "rocket")],
    )
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("CREATE TABLE counter_icons (name TEXT NOT NULL UNIQUE, svg TEXT NOT NULL)")
        conn.executemany("INSERT INTO counter_icons VALUES (?, ?)", [("circle-1", "one"), ("circle-2", "two")])
    conn.close()

    icons = CalendarDB(str(db_path)).get_icon_svg_map()

    assert icons["circle-1"] == "reimported"
    assert icons["circle-2"] == "two"


def test_import_adds_replaces_and_rejects(tmp_path, capsys):
    db_path = _icon_db(tmp_path / "icons.db", [("rocket", None, "<svg/>")])
    folder = tmp_path / "new"
    folder.mkdir()
    old = '<svg xmlns="http://www.w3.org/2000/svg" id="old"/>'
    new = '<svg xmlns="http://www.w3.org/2000/svg" id="new"/>'
    (folder / "hex-1.svg").write_text(old)
    (folder / "rocket.svg").write_text(old)
    (folder / "broken.svg").write_text("<svg>")
    (folder / "page.svg").write_text("<html/>")
    argv = [str(folder), "--db", str(db_path)]

    assert import_counter_icons.main([*argv, "--dry-run"]) == 1
    assert "counter_icons" not in _tables(db_path)

    assert import_counter_icons.main(argv) == 1
    assert _names(db_path, "counter_icons") == ["hex-1", "rocket"]
    captured = capsys.readouterr()
    assert "inserted=2, replaced=0, skipped=0, invalid=2" in captured.out
    assert "takes precedence: rocket" in captured.err

    (folder / "broken.svg").unlink()
    (folder / "page.svg").unlink()
    (folder / "hex-1.svg").write_text(new)
    assert import_counter_icons.main(argv) == 0
    assert CalendarDB(str(db_path)).get_icon_svg_map()["hex-1"] == old
    assert import_counter_icons.main([*argv, "--replace"]) == 0
    assert CalendarDB(str(db_path)).get_icon_svg_map()["hex-1"] == new
    assert _names(db_path, "counter_icons") == ["hex-1", "rocket"]
