"""Draw a sample sheet of the standard duration bar for visual review.

The sheet is drawn by the shared fitting and drawing code the views use, with
the default theme (dates switched on) and icons from ``calendar.db``.  Bars
are at true size in points.  Each is captioned with the compression level it
reached, its squeeze and what it left off.

Usage: uv run python tools/duration_bar_sheet.py [output.svg]
"""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import drawsvg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.config import CalendarConfig  # noqa: E402
from config.theme_loader import load_theme  # noqa: E402
from renderers.duration_bar import bar_appearance, bar_content, draw_duration_bar, plan_bar  # noqa: E402
from renderers.svg_base import BaseSVGRenderer  # noqa: E402
from shared.data_models import Event  # noqa: E402
from shared.db_access import CalendarDB  # noqa: E402
from shared.duration_bar import bar_height  # noqa: E402
from shared.rule_engine import StyleResult, TextStyle  # noqa: E402

DEFAULT_OUT = ROOT / "output" / "durationbar_sheet" / "sheet.svg"

PAGE_WIDTH = 612.0
MARGIN = 24.0
CAPTION_FONT = "Roboto-Regular"
LADDER = (360.0, 220.0, 160.0, 125.0, 100.0, 75.0, 55.0, 35.0, 20.0, 12.0, 4.0)
VERTICAL_LADDER = (300.0, 170.0, 110.0, 60.0, 28.0)
FILL = "lightsteelblue"

EVENT = Event(
    task_name="Task Name Text for the Activity",
    start="20260209",
    end="20261031",
    notes="Description text from the notes field",
    wbs="1.2.3",
    icon="rocket",
)
NUMBER_ICON = "darksquare-04"


class _Sheet(BaseSVGRenderer):
    def __init__(self, config: CalendarConfig, height: float, db: CalendarDB) -> None:
        super().__init__()
        self._config = config
        self._drawing = drawsvg.Drawing(PAGE_WIDTH, height)
        self._load_icon_svg_cache(db)
        self.drawing.append(drawsvg.Rectangle(0, 0, PAGE_WIDTH, height, fill="white"))

    def _render_content(self, config, coordinates, events, db):
        raise NotImplementedError

    def caption(self, x: float, y: float, text: str, size: float = 6.0) -> None:
        self._draw_text(x, y, text, CAPTION_FONT, size, fill="#444444")


def _config() -> CalendarConfig:
    config = CalendarConfig()
    theme = load_theme("default")
    dates = dataclasses.replace(theme.durations.dates, show_start=True, show_end=True, format="MM/DD")
    config.theme_v3 = dataclasses.replace(theme, durations=dataclasses.replace(theme.durations, dates=dates))
    return config


def _bar(
    sheet: _Sheet,
    x: float,
    y: float,
    length: float,
    rows: int,
    *,
    before: bool = True,
    after: bool = True,
    orientation: str = "horizontal",
    fill: str = FILL,
    event: Event = EVENT,
    rule: StyleResult | None = None,
) -> tuple[float, str]:
    """Draw one bar; returns its size across and a description of its plan."""
    config = sheet._config
    appearance = bar_appearance(config, rule, fill)
    content = bar_content(config, event, continues_before=before, continues_after=after, number_icon=NUMBER_ICON)
    plan = plan_bar(config, content, appearance, length, rows, orientation=orientation)
    across = bar_height(rows, appearance.style)
    w, h = (across, length) if orientation == "vertical" else (length, across)
    draw_duration_bar(sheet, config, plan, appearance, x, y, w, h)
    note = f"{length:g}pt  level {int(plan.level)}  squeeze {plan.squeeze:.0%}"
    if plan.dropped:
        note += "  without " + ", ".join(sorted(z.value.replace("_", " ") for z in plan.dropped))
    return across, note


def build(out: Path) -> None:
    config = _config()
    database = CalendarDB(str(ROOT / "calendar.db"))
    sheet = _Sheet(config, 1340.0, database)
    y = MARGIN

    def heading(text: str) -> None:
        nonlocal y
        y += 8.0
        sheet.caption(MARGIN, y, text, 10.0)
        y += 8.0

    def row(length: float, rows: int, label: str = "", **kw) -> None:
        nonlocal y
        across, note = _bar(sheet, MARGIN, y, length, rows, **kw)
        sheet.caption(MARGIN, y + across + 7.0, f"{label}{': ' if label else ''}{note}")
        y += across + 15.0

    heading("Variants")
    row(420, 2, "Two rows, continues at both ends")
    row(420, 2, "Two rows, inside the range", before=False, after=False)
    row(420, 2, "Two rows, no notes", before=False, event=dataclasses.replace(EVENT, notes=""))
    row(420, 1, "One row, began earlier", after=False)
    light_text = StyleResult(
        text={
            key: TextStyle(font_color="white")
            for key in ("duration_name", "duration_notes", "duration_wbs", "duration_start_date", "duration_end_date")
        }
    )
    row(420, 2, "Dark fill: a style rule sets light text; icon and arrows adjust", fill="#1f3a5f", rule=light_text)

    for rows in (2, 1):
        heading(f"{'Two' if rows == 2 else 'One'}-row bar as it shortens")
        for length in LADDER:
            row(length, rows)

    heading("Vertical (start at the top, text reads bottom-to-top)")
    x = MARGIN
    notes = []
    for rows in (2, 1):
        for length in VERTICAL_LADDER:
            across, note = _bar(sheet, x, y, length, rows, orientation="vertical")
            sheet.caption(x, y + length + 8.0, f"{length:g} / {rows}r", 5.0)
            notes.append(note)
            x += across + 18.0
        x += 20.0
    y += max(VERTICAL_LADDER) + 20.0

    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.drawing.save_svg(str(out))
    print(f"wrote {out} (content height {y:.0f}pt)")


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT)
