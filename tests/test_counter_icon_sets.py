"""The counter-icon families are usable as icon sets and take theme colors."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from config.config import ICON_SETS
from shared.db_access import CalendarDB
from visualizers.gantt.dependencies import icon_for_number

CALENDAR_DB = Path(__file__).resolve().parents[1] / "calendar.db"


def test_black_paint_becomes_current_color_in_counter_icons_only(tmp_path):
    black = '<svg><circle fill="none" stroke="#000000"/><path fill="#000000"/><path fill="#ffffff"/></svg>'
    db_path = tmp_path / "icons.db"
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("CREATE TABLE icon (filename TEXT, name TEXT, alternativenames TEXT, svg TEXT)")
        conn.execute("INSERT INTO icon (name, svg) VALUES ('rocket', ?)", (black,))
        conn.execute("CREATE TABLE counter_icons (name TEXT NOT NULL UNIQUE, svg TEXT NOT NULL)")
        conn.execute("INSERT INTO counter_icons VALUES ('Sans-1', ?)", (black,))
    conn.close()
    db = CalendarDB(str(db_path))
    painted = black.replace('"#000000"', '"currentColor"')

    assert db.get_icon_svg_map() == {"rocket": black, "sans-1": painted}
    assert [(row["name"], row["svg"]) for row in db.get_all_icons()] == [("Sans-1", painted), ("rocket", black)]


def test_filled_disc_gets_no_inherited_stroke(tmp_path):
    db_path = tmp_path / "icons.db"
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("CREATE TABLE icon (filename TEXT, name TEXT, alternativenames TEXT, svg TEXT)")
        conn.execute("CREATE TABLE counter_icons (name TEXT NOT NULL UNIQUE, svg TEXT NOT NULL)")
        conn.execute("""INSERT INTO counter_icons VALUES ('disc', '<svg><circle r="10" fill="#000000"/></svg>')""")
    conn.close()

    svg = CalendarDB(str(db_path)).get_icon_svg_map()["disc"]

    assert svg == '<svg><circle stroke="none" r="10" fill="currentColor"/></svg>'


def test_gantt_references_find_capitalized_families():
    assert icon_for_number(7, ["Sans-Circle-"], 100, {"sans-circle-7"}) == "Sans-Circle-7"


@pytest.mark.skipif(not CALENDAR_DB.is_file(), reason="needs the local calendar.db")
def test_every_icon_set_name_is_in_the_database():
    icons = CalendarDB(str(CALENDAR_DB)).get_icon_svg_map()
    missing = [name for names in ICON_SETS.values() for name in names if name.lower() not in icons]
    assert missing == []
