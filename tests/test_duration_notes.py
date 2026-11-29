"""
The standard duration bar on the weekly calendar, and notes on its events.

How a bar fits its contents is tests/test_duration_bar.py's business.  These
cover what the weekly view decides: which day box rows a bar takes, how an
activity splits into one piece per week, which pieces carry continuation
arrows, and what the run details are told.  The same rows decide whether
single-day events show their notes.
"""

from collections import defaultdict

import arrow
import pytest
from band_helpers import update_theme

from config.config import create_calendar_config, setfontsizes
from config.role_styles import role_text
from config.theme_loader import load_theme
from renderers.details_record import KIND_ROW_FALLBACK, DetailsRecord
from renderers.duration_bar import bar_appearance
from shared.data_models import Event
from shared.duration_bar import bar_height
from visualizers.weekly.renderer import WeeklyCalendarRenderer

DAY_W = 158.4
BAR_FILL = "lightsteelblue"


class _CaptureDurationRenderer(WeeklyCalendarRenderer):
    """Renderer that captures rect, text and icon calls instead of drawing them."""

    def __init__(self):
        super().__init__()
        self.rects: list[tuple] = []  # (x, y, w, h, kwargs)
        self.text_draws: list[dict] = []
        self.icons: list[dict] = []

    def _draw_rect(self, x, y, w, h, **kwargs):
        self.rects.append((x, y, w, h, kwargs))

    def _draw_text(self, x, y, text, font_name, font_size, **kwargs):
        self.text_draws.append({"x": x, "y": y, "text": text, "font_name": font_name, "font_size": font_size, **kwargs})

    def _draw_icon_svg(self, icon_name, x, baseline_y, size, **kwargs):
        self.icons.append({"icon": icon_name, "x": x, "y": baseline_y, "size": size, **kwargs})
        return True

    def _process_overflow(self, *args, **kwargs):
        pass

    def texts(self, value: str) -> list[dict]:
        return [d for d in self.text_draws if d["text"] == value]

    def bars(self) -> list[tuple]:
        return [r for r in self.rects if r[4].get("css_class") == "ec-duration-bar"]

    def arrows(self) -> list[tuple[str, float]]:
        return [
            (i["details_role"], i["x"])
            for i in self.icons
            if str(i.get("details_role") or "").startswith("continuation_")
        ]


def _config(*, rows: int = 1, **theme):
    config = create_calendar_config()
    config.pageX, config.pageY = 792.0, 1224.0
    config = setfontsizes(config)
    config.maxrows = 10
    theme.setdefault("durations", {}).setdefault("dates", {"show_start": True, "show_end": True})
    theme.setdefault("boxes", {"duration": {"fill": BAR_FILL}})
    update_theme(config, weekly={"bar_rows": rows}, **theme)
    return config


def _slot_h(config) -> float:
    return round(role_text(config, "event_name").size * 1.3, 2)


def _rowcoords(config, days, base_y=100.0, slots=10):
    """Day box rows as the weekly grid lays them: Monday first, a week per line."""
    height = _slot_h(config)
    coords: dict = defaultdict(dict)
    first_monday = arrow.get(min(days), "YYYYMMDD").floor("week")
    for day in days:
        date = arrow.get(day, "YYYYMMDD")
        week = (date.floor("week") - first_monday).days // 7
        x = date.weekday() * DAY_W
        for r in range(slots):
            y = round(base_y + week * 300.0 + r * height, 2)
            texty = y + height * 0.8
            coords[day][r] = (x, y, DAY_W, height, x + 2, texty, x + 1, texty, False)
    return coords


def _occupy(coords, days, slot):
    for day in days:
        coords[day][slot] = (*coords[day][slot][:-1], True)


def _used(coords, day) -> set[int]:
    return {slot for slot, row in coords[day].items() if row[-1]}


def _days(first: str, last: str) -> list[str]:
    span = arrow.Arrow.range("day", arrow.get(first, "YYYYMMDD"), arrow.get(last, "YYYYMMDD"))
    return [d.format("YYYYMMDD") for d in span if d.weekday() < 5]


def _event(name="Build", start="20260302", end="20260304", notes="Sprint goal", **extra):
    return Event(task_name=name, start=start, end=end, notes=notes, priority=1, datekey=start, **extra)


def _place(config, event, calendar=None, occupied=(), slots=10, record=False):
    """Place *event* on a Monday-to-Friday calendar; returns the renderer, rows and overflow flag."""
    calendar = calendar or _days("20260302", "20260313")
    renderer = _CaptureDurationRenderer()
    if record:
        renderer.details_record = DetailsRecord("weekly", [event])
    coords = _rowcoords(config, calendar, slots=slots)
    for slot in occupied:
        _occupy(coords, calendar, slot)
    coords, overflow = renderer._place_duration(config, calendar, coords, event, calendar[0])
    return renderer, coords, overflow


# ── Rows ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("rows", [1, 2])
def test_the_theme_rows_decide_the_bar(rows):
    config = _config(rows=rows)
    renderer, coords, overflow = _place(config, _event())

    assert not overflow
    ((_x, _y, _w, height, _kw),) = renderer.bars()
    style = bar_appearance(config, None, BAR_FILL).style
    assert height == pytest.approx(min(bar_height(rows, style), rows * _slot_h(config)))
    assert _used(coords, "20260302") == set(range(rows))
    assert bool(renderer.texts("Sprint goal")) == (rows == 2)


@pytest.mark.parametrize("notes", [None, "", "   "])
def test_a_two_row_bar_without_notes_keeps_two_rows_with_the_name_on_top(notes):
    config = _config(rows=2)
    renderer, coords, _overflow = _place(config, _event(notes=notes))

    ((_x, top, _w, height, _kw),) = renderer.bars()
    (name,) = renderer.texts("Build")
    assert _used(coords, "20260302") == {0, 1}
    assert name["y"] < top + height / 2.0
    assert not [d for d in renderer.text_draws if d.get("css_class") == "ec-event-notes"]


def test_the_name_sits_above_the_notes():
    renderer, _coords, _overflow = _place(_config(rows=2), _event())

    (name,), (notes,) = renderer.texts("Build"), renderer.texts("Sprint goal")
    assert name["y"] < notes["y"]


def test_two_rows_need_two_free_rows_together_and_never_cover_another_bar():
    """Regression: a two-row bar must not use the row above a free one that is taken."""
    config = _config(rows=2)
    renderer, coords, overflow = _place(config, _event(), occupied=[0])

    assert not overflow
    assert _used(coords, "20260302") == {0, 1, 2}
    ((_x, top, _w, height, _kw),) = renderer.bars()
    assert top >= coords["20260302"][1][1] - 1e-6
    assert top + height <= coords["20260302"][3][1] + 1e-6


def test_the_pair_must_be_free_on_every_day_of_the_activity():
    config = _config(rows=2)
    renderer = _CaptureDurationRenderer()
    days = _days("20260302", "20260304")
    coords = _rowcoords(config, days)
    _occupy(coords, ["20260304"], 1)

    coords, _overflow = renderer._place_duration(config, days, coords, _event(), days[0])

    assert _used(coords, "20260302") == {2, 3}


def test_without_two_free_rows_together_the_bar_takes_one_and_says_so():
    config = _config(rows=2)
    renderer, coords, overflow = _place(config, _event(), occupied=[1, 3], slots=4, record=True)

    assert not overflow
    assert _used(coords, "20260302") == {0, 1, 3}
    ((_x, _y, _w, height, _kw),) = renderer.bars()
    assert height < 2 * _slot_h(config) - 1.0
    assert not renderer.texts("Sprint goal")
    assert "row_fallback" in {e.kind for e in renderer.details_record.exceptions}


def test_with_no_free_row_the_activity_overflows():
    renderer, _coords, overflow = _place(_config(), _event(), occupied=[0, 1], slots=2)

    assert overflow
    assert not renderer.bars()


def test_text_a_style_rule_enlarges_takes_as_many_rows_as_it_needs():
    config = _config(style_rules=[{"name": "big", "apply_to": "text:event_name", "select": {}, "style": {"size": 20}}])
    renderer, coords, _overflow = _place(config, _event())

    assert _used(coords, "20260302") == {0, 1}
    ((_x, _y, _w, height, _kw),) = renderer.bars()
    assert height == pytest.approx(25.0)


# ── Weeks ─────────────────────────────────────────────────────────────────

THREE_WEEKS = _days("20260302", "20260320")


@pytest.mark.parametrize("rows", [1, 2])
def test_each_week_gets_a_piece_with_the_same_content(rows):
    config = _config(rows=rows)
    event = _event(start="20260304", end="20260318", wbs="1.2", icon="rocket")
    renderer, coords, _overflow = _place(config, event, calendar=THREE_WEEKS)

    pieces = renderer.bars()
    assert [x for x, *_rest in pieces] == pytest.approx([2 * DAY_W, 0.0, 0.0])
    assert [w for _x, _y, w, _h, _kw in pieces] == pytest.approx([3 * DAY_W, 5 * DAY_W, 3 * DAY_W])
    for value in ("Build", "1.2", "3/4", "3/18"):
        assert len(renderer.texts(value)) == 3, value
    assert len([i for i in renderer.icons if i["icon"] == "rocket"]) == 3
    assert len(renderer.texts("Sprint goal")) == (3 if rows == 2 else 0)
    # The row count and the rows are chosen once for the whole activity.
    assert {h for *_rest, h, _kw in pieces} == {pieces[0][3]}
    assert all(_used(coords, day) == set(range(rows)) for day in _days("20260304", "20260318"))


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ("20260304", "20260318", []),
        ("20260220", "20260318", ["continuation_before"]),
        ("20260304", "20260401", ["continuation_after"]),
        ("20260220", "20260401", ["continuation_before", "continuation_after"]),
    ],
)
def test_arrows_mark_only_the_ends_that_leave_the_calendar(start, end, expected):
    renderer, _coords, _overflow = _place(_config(), _event(start=start, end=end), calendar=THREE_WEEKS)

    arrows = renderer.arrows()
    assert [role for role, _x in arrows] == expected
    first, last = renderer.bars()[0], renderer.bars()[-1]
    for role, x in arrows:
        left, _y, width, *_rest = first if role == "continuation_before" else last
        assert left <= x <= left + width


def test_starting_on_a_hidden_day_inside_the_calendar_is_not_a_continuation():
    """Saturday 7 March is not on a workweek calendar, but the calendar reaches before it."""
    renderer, _coords, _overflow = _place(_config(), _event(start="20260307", end="20260312"), calendar=THREE_WEEKS)

    assert not renderer.arrows()
    assert renderer.texts("3/7")  # the real start date, not the first day shown


def test_a_shortfall_is_reported_once_saying_how_many_pieces_have_it():
    event = _event(name="A name far too long for a single day box piece of the bar", start="20260306", end="20260313")
    renderer, _coords, _overflow = _place(_config(), event, calendar=THREE_WEEKS, record=True)

    assert len(renderer.bars()) == 2
    details = [e.detail for e in renderer.details_record.exceptions if e.kind == "name_truncated"]
    assert details == ["shortened to fit its bar (1 of 2 weekly pieces)"]


# ── Looks ─────────────────────────────────────────────────────────────────


def test_an_activity_that_is_not_active_is_faded_whole():
    active, _c, _o = _place(_config(), _event(icon="rocket", start="20260220"))
    draft, _c, _o = _place(_config(), _event(icon="rocket", start="20260220", status="draft"))

    for key in ("fill_opacity", "stroke_opacity"):
        assert draft.bars()[0][4][key] == pytest.approx(active.bars()[0][4][key] * 0.55)
    assert draft.texts("Build")[0]["fill_opacity"] == pytest.approx(0.55)
    assert {i["opacity"] for i in draft.icons} == {0.55}
    assert {i["opacity"] for i in active.icons} == {1.0}


@pytest.mark.parametrize(("own", "shared", "expected"), [(None, 3.0, 3.0), (2.0, 3.0, 2.0), (0.0, 3.0, 0.0)])
def test_weekly_corners_follow_the_view_then_the_bar_box(own, shared, expected):
    config = _config(boxes={"duration": {"fill": BAR_FILL, "corner_radius": shared}})
    update_theme(config, weekly={"bar_corner_radius": own})
    renderer, _coords, _overflow = _place(config, _event())

    assert renderer.bars()[0][4]["rx"] == expected


def test_the_default_theme_rounds_weekly_corners_only():
    theme = load_theme("default")
    assert (theme.weekly.bar_corner_radius, theme.boxes.duration.corner_radius) == (2.0, 0.0)


def _style_text(config, *, name: tuple[str, str], notes: tuple[str, str]) -> None:
    """Set the event_name / event_notes text roles (font, colour)."""
    update_theme(
        config,
        text={
            "event_name": {"font": name[0], "color": name[1]},
            "event_notes": {"font": notes[0], "color": notes[1]},
        },
    )


def test_duration_with_notes_uses_duration_specific_fonts_and_colors():
    """Duration name/notes take the text:event_name / text:event_notes tokens."""
    config = _config(rows=2)
    _style_text(config, name=("RobotoCondensed-Bold", "darkgreen"), notes=("JuliaMono-RegularItalic", "red"))
    renderer, _coords, _overflow = _place(config, _event())

    (name,), (notes,) = renderer.texts("Build"), renderer.texts("Sprint goal")
    assert (name["font_name"], name["fill"]) == ("RobotoCondensed-Bold", "darkgreen")
    assert (notes["font_name"], notes["fill"]) == ("JuliaMono-RegularItalic", "red")


# ── Single-day events ─────────────────────────────────────────────────────


@pytest.mark.parametrize("rows", [1, 2])
def test_event_notes_show_with_two_rows(rows):
    """Single-day notes use their own text style, and two rows to be shown."""
    config = _config(rows=rows)
    _style_text(config, name=("RobotoCondensed-Regular", "darkslategrey"), notes=("JuliaMono-RegularItalic", "red"))
    day = "20260303"
    event = _event("Build API", day, day, notes="Owner: platform team")
    renderer = _CaptureDurationRenderer()

    placed, had_overflow = renderer._place_event_and_notes(config, _rowcoords(config, [day]), event, day)

    assert not had_overflow
    assert _used(placed, day) == set(range(rows))
    (name,) = renderer.texts("Build API")
    assert (name["font_name"], name["fill"]) == ("RobotoCondensed-Regular", "darkslategrey")
    notes = renderer.texts("Owner: platform team")
    assert bool(notes) == (rows == 2)
    if notes:
        assert (notes[0]["font_name"], notes[0]["fill"]) == ("JuliaMono-RegularItalic", "red")


@pytest.mark.parametrize(("occupied", "taken"), [((1,), 0), ((0, 2), 1)])
def test_an_event_without_two_free_rows_falls_back_to_one(occupied, taken):
    config = _config(rows=2)
    day = "20260303"
    event = _event("Build API", day, day, notes="Owner: platform team")
    renderer = _CaptureDurationRenderer()
    renderer.details_record = DetailsRecord("weekly", [event])
    coords = _rowcoords(config, [day], slots=3)
    for slot in occupied:
        _occupy(coords, [day], slot)

    placed, had_overflow = renderer._place_event_and_notes(config, coords, event, day)

    assert not had_overflow
    assert _used(placed, day) == {*occupied, taken}
    assert renderer.texts("Build API")
    assert not renderer.texts("Owner: platform team")
    assert [e.kind for e in renderer.details_record.exceptions] == [KIND_ROW_FALLBACK]


def test_an_event_with_notes_passes_over_a_lone_free_row_for_a_pair():
    config = _config(rows=2)
    day = "20260303"
    event = _event("Build API", day, day, notes="Owner: platform team")
    renderer = _CaptureDurationRenderer()
    coords = _rowcoords(config, [day], slots=4)
    _occupy(coords, [day], 1)

    placed, had_overflow = renderer._place_event_and_notes(config, coords, event, day)

    assert not had_overflow
    assert _used(placed, day) == {1, 2, 3}
    assert renderer.texts("Owner: platform team")


def test_an_event_with_no_free_row_overflows():
    config = _config(rows=2)
    day = "20260303"
    renderer = _CaptureDurationRenderer()
    coords = _rowcoords(config, [day], slots=2)
    _occupy(coords, [day], 0)
    _occupy(coords, [day], 1)

    _placed, had_overflow = renderer._place_event_and_notes(config, coords, _event("Build API", day, day), day)

    assert had_overflow
    assert not renderer.text_draws
