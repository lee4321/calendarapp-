"""Every event that passes a view's filters is listed in its run details.

However crowded the chart, each view's event CSV carries what ``exportdata``
selects with the same filters, whether or not the view drew it.
"""

from __future__ import annotations

import csv
import shutil
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest

import ecalendar

REPO_ROOT = Path(__file__).resolve().parent.parent
START, END = "20260302", "20260327"


def _events() -> list[dict]:
    """A schedule no chart can show all of."""

    def event(name, start, end=None, **extra):
        return {"name": name, "start_date": start, "end_date": end or start, **extra}

    rows = [event(f"Crowd {n:02d}", "20260302", "20260327", wbs=f"1.{n}") for n in range(40)]
    rows += [event(f"Busy day {n:02d}", "20260304") for n in range(30)]
    rows += [
        event("Weekend only span", "20260307", "20260308"),
        event("Weekend day", "20260314"),
        event("Two days with a very long name that no short bar could ever hold", "20260309", "20260310"),
        event("Gate", "20260312", milestone=1),
        event("Outside every swimlane", "20260316", "20260320", resource_group="nobody"),
    ]
    return rows


@pytest.fixture
def busy_db(temp_calendar_db: Path) -> Path:
    with sqlite3.connect(temp_calendar_db) as conn:
        for number, row in enumerate(_events(), start=1):
            values = {"id": number, "user_id": 1, "import_id": 1, "status": "active", **row}
            columns = ", ".join(f'"{c}"' for c in values)
            marks = ", ".join("?" for _ in values)
            conn.execute(f"INSERT INTO events ({columns}) VALUES ({marks})", list(values.values()))
    return temp_calendar_db


def _names(path: Path) -> set[str]:
    with path.open(newline="") as handle:
        return {row.get("task_name") or row.get("name") or "" for row in csv.DictReader(handle)}


def _run(*argv: str) -> None:
    assert ecalendar.run(["ecalendar.py", *argv, "--quiet"]) == 0


#: view -> (options for the view, options giving ``exportdata`` the same filters)
VIEWS = {
    "weekly": ((), ()),
    "timeline": ((), ()),
    "blockplan": ((), ()),
    "compactplan": ((), ()),
    "gantt": ((), ()),
    "pit": ((), ("--nodurations",)),
    "mini": (("--durations",), ()),
    "mini-icon": (("--durations",), ()),
    "candybar": (("--durations",), ()),
}


@pytest.mark.parametrize("view", VIEWS)
def test_every_filtered_event_is_in_the_run_details(view, busy_db, monkeypatch):
    # Fonts load relative to the repo, and every output lands under its output/.
    monkeypatch.chdir(REPO_ROOT)
    own, same = VIEWS[view]
    database = ("--database", str(busy_db))
    stem = f"_completeness_{view}_{uuid4().hex[:8]}"
    outputs = REPO_ROOT / "output"
    made = [outputs / stem, outputs / f"{stem}.csv", outputs / f"{stem}-expected.csv"]
    try:
        _run("exportdata", START, END, "-o", f"{stem}-expected.csv", *same, *database)
        _run(view, START, END, "-of", f"{stem}.svg", *own, *database)

        (expected,) = outputs.rglob(f"{stem}-expected.csv")
        wanted = _names(expected)
        assert len(wanted) >= 30  # the filters left a real schedule
        assert wanted <= _names(outputs / stem / f"{stem}.csv")
    finally:
        for path in made:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
