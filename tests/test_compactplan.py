"""Tests for the compactplan visualizer."""

from __future__ import annotations

import re
from datetime import date
from itertools import pairwise
from pathlib import Path
from typing import ClassVar

import pytest
from band_helpers import set_bands, set_fields, update_theme
from fakes import FakeCalendarDB

from config.config import ICON_SETS, create_calendar_config, setfontsizes
from renderers.duration_bar import bar_appearance
from shared.duration_bar import bar_height
from shared.number_icons import number_duration_icons
from shared.palettes import effective_palettes
from shared.span import Span
from visualizers.compactplan.layout import CompactPlanLayout
from visualizers.compactplan.renderer import CompactPlanRenderer

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


class _DummyDB(FakeCalendarDB):
    def get_palette(self, name):
        return None

    def is_nonworkday(self, daykey, country=None):
        return False

    def get_holidays_for_date(self, daykey, country=None):
        return []

    def get_special_days_for_date(self, daykey):
        return []


class _CaptureCompactPlanRenderer(CompactPlanRenderer):
    """Subclass that records draw calls without requiring a real SVG output file."""

    def __init__(self):
        super().__init__()
        self.line_calls: list[tuple[float, float, float, float]] = []
        self.line_kwargs: list[dict] = []
        self.text_values: list[str] = []
        self.rect_calls: list[dict] = []

    def _draw_line(self, x1, y1, x2, y2, **kwargs):
        self.line_calls.append((x1, y1, x2, y2))
        self.line_kwargs.append(kwargs)
        super()._draw_line(x1, y1, x2, y2, **kwargs)

    def _draw_text(self, x, y, text, font_name, font_size, **kwargs):
        self.text_values.append(str(text))
        super()._draw_text(x, y, text, font_name, font_size, **kwargs)

    def _draw_rect(self, x, y, w, h, **kwargs):
        self.rect_calls.append({"x": x, "y": y, "w": w, "h": h, **kwargs})
        super()._draw_rect(x, y, w, h, **kwargs)


def _base_config(output: Path):
    config = create_calendar_config()
    config.pageX, config.pageY = 792.0, 612.0
    config = setfontsizes(config)
    config.adjustedstart = "20260309"
    config.adjustedend = "20260424"
    config.weekend_style = 0  # workweek only
    config.outputfile = str(output)
    config.include_header = False
    config.include_footer = False
    return config


def _dur(task, start, end, group="", color=None):
    """Build a minimal duration event dict."""
    return {
        "Task_Name": task,
        "Start": start,
        "End": end,
        "Resource_Group": group,
        "Color": color or "",
        "Priority": 1,
        "Milestone": 0,
        "Rollup": 0,
        "Percent_Complete": 0,
        "Notes": "",
        "Resource_Names": "",
        "Icon": "",
        "WBS": "",
        "Event_Type": "",
        "Datekey": "",
    }


def _milestone(task, start, group="", color=None):
    return {
        "Task_Name": task,
        "Start": start,
        "End": start,
        "Resource_Group": group,
        "Color": color or "",
        "Priority": 1,
        "Milestone": 1,
        "Rollup": 0,
        "Percent_Complete": 0,
        "Notes": "",
        "Resource_Names": "",
        "Icon": "",
        "WBS": "",
        "Event_Type": "",
        "Datekey": "",
    }


# ---------------------------------------------------------------------------
# Layout tests
# ---------------------------------------------------------------------------


def test_layout_returns_compact_plan_area(tmp_path):
    config = _base_config(tmp_path / "out.svg")
    coords = CompactPlanLayout().calculate(config)
    assert "CompactPlanArea" in coords
    _x, _y, w, h = coords["CompactPlanArea"]
    assert w > 0
    assert h > 0


def test_layout_with_header_footer(tmp_path):
    config = _base_config(tmp_path / "out.svg")
    config.include_header = True
    config.include_footer = True
    coords = CompactPlanLayout().calculate(config)
    assert "CompactPlanArea" in coords
    assert "HeaderLeft" in coords
    assert "FooterRight" in coords


# ---------------------------------------------------------------------------
# Static helper unit tests (no SVG rendering needed)
# ---------------------------------------------------------------------------


class TestRowY:
    def test_row_0_above_axis(self):
        axis_y = 100.0
        y = CompactPlanRenderer._row_y(0, axis_y, axis_padding=4.0, lane_spacing=6.0)
        assert y < axis_y

    def test_row_1_below_axis(self):
        axis_y = 100.0
        y = CompactPlanRenderer._row_y(1, axis_y, axis_padding=4.0, lane_spacing=6.0)
        assert y > axis_y

    def test_row_2_further_above_than_row_0(self):
        axis_y = 100.0
        y0 = CompactPlanRenderer._row_y(0, axis_y, 4.0, 6.0)
        y2 = CompactPlanRenderer._row_y(2, axis_y, 4.0, 6.0)
        assert y2 < y0

    def test_row_3_further_below_than_row_1(self):
        axis_y = 100.0
        y1 = CompactPlanRenderer._row_y(1, axis_y, 4.0, 6.0)
        y3 = CompactPlanRenderer._row_y(3, axis_y, 4.0, 6.0)
        assert y3 > y1


class TestOverlaps:
    def test_no_overlap(self):
        assert not CompactPlanRenderer._overlaps(0.0, 10.0, [(15.0, 25.0)])

    def test_overlap(self):
        assert CompactPlanRenderer._overlaps(5.0, 15.0, [(10.0, 20.0)])

    def test_touching_edge_no_overlap(self):
        # [0,10) and [10,20) share no interior
        assert not CompactPlanRenderer._overlaps(0.0, 10.0, [(10.0, 20.0)])

    def test_empty_occupancy(self):
        assert not CompactPlanRenderer._overlaps(0.0, 10.0, [])


class TestParseDate:
    def test_yyyymmdd(self):
        assert CompactPlanRenderer._parse_date("20260309") == date(2026, 3, 9)

    def test_iso_format(self):
        assert CompactPlanRenderer._parse_date("2026-03-09") == date(2026, 3, 9)

    def test_none_input(self):
        assert CompactPlanRenderer._parse_date("") is None

    def test_invalid_input(self):
        assert CompactPlanRenderer._parse_date("not-a-date") is None


class TestResolveFont:
    def test_explicit_setting_honored(self):
        config = create_calendar_config()
        font = CompactPlanRenderer._resolve_font("AmericanTypewriter-Bold", config)
        assert font == "AmericanTypewriter-Bold"

    def test_unknown_setting_falls_back_to_config_base(self):
        config = create_calendar_config()
        set_fields(config, compactplan_text_font_name="AmericanTypewriter-Light")
        font = CompactPlanRenderer._resolve_font("NotARealFont", config)
        assert font == "AmericanTypewriter-Light"

    def test_none_setting_uses_config_base(self):
        config = create_calendar_config()
        set_fields(config, compactplan_text_font_name="AmericanTypewriter-Medium")
        font = CompactPlanRenderer._resolve_font(None, config)
        assert font == "AmericanTypewriter-Medium"

    def test_italic_prefers_notes_font(self):
        config = create_calendar_config()
        set_fields(config, compactplan_notes_text_font_name="AmericanTypewriter-Cond")
        set_fields(config, compactplan_text_font_name="AmericanTypewriter-Bold")
        font = CompactPlanRenderer._resolve_font(None, config, italic=True)
        assert font == "AmericanTypewriter-Cond"

    def test_italic_falls_back_to_base_font(self):
        config = create_calendar_config()
        set_fields(config, compactplan_notes_text_font_name=None)
        set_fields(config, compactplan_text_font_name="AmericanTypewriter-Bold")
        font = CompactPlanRenderer._resolve_font(None, config, italic=True)
        assert font == "AmericanTypewriter-Bold"

    def test_safe_fallback_when_nothing_configured(self):
        from config.config import Fonts

        config = create_calendar_config()
        set_fields(config, compactplan_text_font_name=None)
        set_fields(config, compactplan_notes_text_font_name=None)
        font = CompactPlanRenderer._resolve_font(None, config)
        assert font == Fonts.RC_LIGHT


class TestVisibleDays:
    def test_workweek_excludes_weekends(self):
        start = date(2026, 3, 9)  # Monday
        end = date(2026, 3, 15)  # Sunday
        days = CompactPlanRenderer._visible_days(start, end, weekend_style=0)
        assert all(d.weekday() < 5 for d in days)
        assert len(days) == 5

    def test_full_week_includes_weekends(self):
        start = date(2026, 3, 9)
        end = date(2026, 3, 15)
        days = CompactPlanRenderer._visible_days(start, end, weekend_style=1)
        assert len(days) == 7


# ---------------------------------------------------------------------------
# Color assignment tests
# ---------------------------------------------------------------------------


def test_assign_group_colors_cycles_palette():
    from shared.data_models import Event

    events = [
        Event.from_dict(_dur("T1", "20260309", "20260313", group="Alpha")),
        Event.from_dict(_dur("T2", "20260309", "20260313", group="Beta")),
        Event.from_dict(_dur("T3", "20260309", "20260313", group="Gamma")),
        Event.from_dict(_dur("T4", "20260309", "20260313", group="Delta")),  # cycles
    ]
    renderer = CompactPlanRenderer()
    color_map = renderer._assign_group_colors(events, ["red", "blue", "green"])

    # Groups are sorted alphabetically: Alpha, Beta, Delta, Gamma
    assert color_map["Alpha"] == "red"
    assert color_map["Beta"] == "blue"
    assert color_map["Delta"] == "green"
    assert color_map["Gamma"] == "red"  # wraps (index 3 % 3 == 0)


def test_event_color_overrides_group_color(tmp_path):
    config = _base_config(tmp_path / "out.svg")
    set_fields(config, compactplan_palette=["#92d050"])
    config.adjustedstart = "20260309"
    config.adjustedend = "20260424"
    from shared.data_models import Event

    evt = Event.from_dict(_dur("Custom", "20260309", "20260313", group="Team1", color="magenta"))
    assert evt.color == "magenta"


# ---------------------------------------------------------------------------
# Greedy row placement tests
# ---------------------------------------------------------------------------


def test_overlapping_durations_go_to_different_rows(tmp_path):
    config = _base_config(tmp_path / "out.svg")
    set_fields(config, compactplan_palette=["#92d050", "#6b9bc7"])
    from shared.data_models import Event

    # Two overlapping durations in the same group → should land on different rows
    d1 = Event.from_dict(_dur("D1", "20260309", "20260316", group="Team1"))
    d2 = Event.from_dict(_dur("D2", "20260310", "20260317", group="Team1"))

    renderer = CompactPlanRenderer()
    # A span covering the range (Mon–Fri workweek)
    start = date(2026, 3, 9)
    end = date(2026, 3, 20)
    visible = renderer._visible_days(start, end, 0)
    span = Span(visible, 0.0, 500.0)
    color_map = {"Team1": "#92d050"}

    placed = renderer._place_durations([d1, d2], {}, color_map, span, config, axis_y=100.0)

    assert len(placed) == 2
    assert placed[0].row_y != placed[1].row_y


def test_non_overlapping_durations_share_row(tmp_path):
    config = _base_config(tmp_path / "out.svg")
    set_fields(config, compactplan_palette=["#92d050"])
    from shared.data_models import Event

    d1 = Event.from_dict(_dur("D1", "20260309", "20260313", group="Team1"))
    d2 = Event.from_dict(_dur("D2", "20260316", "20260320", group="Team1"))

    renderer = CompactPlanRenderer()
    start = date(2026, 3, 9)
    end = date(2026, 3, 22)
    visible = renderer._visible_days(start, end, 0)
    span = Span(visible, 0.0, 500.0)
    color_map = {"Team1": "#92d050"}

    placed = renderer._place_durations([d1, d2], {}, color_map, span, config, axis_y=100.0)

    assert len(placed) == 2
    assert placed[0].row_y == placed[1].row_y


# ---------------------------------------------------------------------------
# Renderer integration tests
# ---------------------------------------------------------------------------


def test_renderer_produces_svg(tmp_path):
    output = tmp_path / "compact.svg"
    config = _base_config(output)
    coords = CompactPlanLayout().calculate(config)
    events = [
        _dur("Sprint 1", "20260309", "20260320", group="Team1"),
        _dur("Sprint 2", "20260323", "20260403", group="Team2"),
    ]
    renderer = _CaptureCompactPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    assert output.exists()
    svg_text = output.read_text()
    assert svg_text.startswith("<svg") or "<?xml" in svg_text or "<svg" in svg_text
    assert len(svg_text) > 100


def test_renderer_draws_axis_line(tmp_path):
    output = tmp_path / "compact.svg"
    config = _base_config(output)
    coords = CompactPlanLayout().calculate(config)

    renderer = _CaptureCompactPlanRenderer()
    renderer.render(config, coords, [], _DummyDB())

    # The axis line is a full-width horizontal line, drawn through the shared line engine.
    _area_x, _, area_w, _ = coords["CompactPlanArea"]
    svg = output.read_text()
    runs = [
        (float(x1), float(x2))
        for x1, y1, x2, y2 in re.findall(
            r'<path d="M ([\d.-]+) ([\d.-]+) L ([\d.-]+) ([\d.-]+)"[^>]*class="ec-axis-line"', svg
        )
        if y1 == y2
    ]
    assert runs and abs((runs[0][1] - runs[0][0]) - area_w) < 1.0


def test_renderer_draws_a_bar_for_each_duration(tmp_path):
    output = tmp_path / "compact.svg"
    config = _base_config(output)
    coords = CompactPlanLayout().calculate(config)

    events = [_dur("Build", "20260309", "20260313", group="Dev")]
    renderer = _CaptureCompactPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    (bar,) = [r for r in renderer.rect_calls if r.get("css_class") == "ec-duration-bar"]
    (placed,) = renderer._placed_durations
    assert (bar["x"], bar["w"]) == (placed.x1, placed.x2 - placed.x1)
    assert (bar["y"], bar["h"]) == (placed.top, placed.height)


def test_renderer_milestone_at_correct_x(tmp_path):
    output = tmp_path / "compact.svg"
    config = _base_config(output)
    set_fields(config, compactplan_show_milestone_labels=False)  # suppress label text lines

    coords = CompactPlanLayout().calculate(config)
    events = [_milestone("Launch", "20260316", group="Team1")]

    renderer = _CaptureCompactPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    # A vertical line (x1==x2) should be drawn for the milestone stem
    vertical_lines = [c for c in renderer.line_calls if abs(c[0] - c[2]) < 0.01]
    assert vertical_lines, "Expected at least one vertical line for milestone stem"


def test_renderer_milestone_label_rendered(tmp_path):
    output = tmp_path / "compact.svg"
    config = _base_config(output)
    set_fields(config, compactplan_show_milestone_labels=True)

    coords = CompactPlanLayout().calculate(config)
    events = [_milestone("Go Live", "20260316", group="Team1")]

    renderer = _CaptureCompactPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    assert any("Go Live" in v for v in renderer.text_values)


def test_renderer_empty_events_no_crash(tmp_path):
    output = tmp_path / "compact.svg"
    config = _base_config(output)
    coords = CompactPlanLayout().calculate(config)

    renderer = _CaptureCompactPlanRenderer()
    renderer.render(config, coords, [], _DummyDB())

    assert output.exists()


# ---------------------------------------------------------------------------
# Icon time-band (unit: "icon")
# ---------------------------------------------------------------------------


class _IconDB(_DummyDB):
    """DB stub that serves a single named icon so icon bands can draw."""

    def get_icon_svg_map(self):
        return {"diamond": '<svg viewBox="0 0 24 24"><path d="M12 2L22 12L12 22L2 12Z"/></svg>'}


class _IconCaptureRenderer(_CaptureCompactPlanRenderer):
    """Adds icon-draw capture on top of the rect/line/text capture."""

    def __init__(self):
        super().__init__()
        self.icon_calls: list[dict] = []

    def _draw_icon_svg(self, icon_name, x, baseline_y, size, **kwargs):
        self.icon_calls.append({"icon_name": icon_name, "x": x, "y": baseline_y, "size": size, **kwargs})
        return super()._draw_icon_svg(icon_name, x, baseline_y, size, **kwargs)


def _icon_band_config(output: Path):
    config = _base_config(output)
    set_bands(
        config,
        primary=[
            {
                "label": "Events",
                "unit": "icon",
                "fill_color": "#eeeeee",
                "icon_rules": [
                    {"milestone": True, "icon": "diamond", "color": "#4472c4"},
                ],
            }
        ],
    )
    return config


def test_renderer_icon_band_renders(tmp_path):
    """A band with unit: "icon" must render without raising (regression).

    The compactplan call site passes ``css_class`` to the shared
    ``BaseSVGRenderer._draw_icon_band_row`` helper; a helper signature without
    that parameter raises TypeError here.
    """
    output = tmp_path / "compact.svg"
    config = _icon_band_config(output)
    coords = CompactPlanLayout().calculate(config)
    events = [_milestone("Launch", "20260316", group="Team1")]

    renderer = _IconCaptureRenderer()
    renderer.render(config, coords, events, _IconDB())

    assert output.exists()
    drawn = [c for c in renderer.icon_calls if c["icon_name"] == "diamond"]
    assert drawn, "Expected the milestone's icon-band glyph to be drawn"
    assert drawn[0]["color"] == "#4472c4"


def test_renderer_icon_band_cells_carry_band_class(tmp_path):
    """Icon-band cell backgrounds are classed ec-band-cell like other bands."""
    output = tmp_path / "compact.svg"
    config = _icon_band_config(output)
    coords = CompactPlanLayout().calculate(config)

    renderer = _IconCaptureRenderer()
    renderer.render(config, coords, [_milestone("Launch", "20260316")], _IconDB())

    band_rects = [rc for rc in renderer.rect_calls if rc.get("css_class") == "ec-band-cell"]
    assert band_rects, "Expected classed background rects for the icon band"

    # ec-band-cell is a kind: box class — the glyphs must not inherit it, or an
    # external `.ec-band-cell { fill: ... }` rule would recolor them.
    assert all(c.get("css_class") != "ec-band-cell" for c in renderer.icon_calls)


def test_icon_band_row_rects_unclassed_by_default():
    """blockplan / timeline call the helper without css_class — stays unclassed."""
    renderer = _IconCaptureRenderer()
    renderer._draw_rect = lambda *a, **kw: renderer.rect_calls.append(kw)

    renderer._draw_icon_band_row([(0.0, 10.0, [])], row_y=0.0, row_h=12.0, icon_h=8.0, fill_color="#cccccc")

    assert renderer.rect_calls, "Expected a background rect for the filled cell"
    assert all(rc.get("css_class") is None for rc in renderer.rect_calls)


# ---------------------------------------------------------------------------
# What the chart drew, for the run's details document
# ---------------------------------------------------------------------------


class _HolidayDB(_DummyDB):
    def get_holidays_for_date(self, daykey, country=None):
        if daykey == "20260316":
            return [{"displayname": "Founders Day", "country": "US"}]
        return []


def _render(tmp_path, events, db=None, **overrides):
    output = tmp_path / "compact.svg"
    config = _base_config(output)
    set_fields(config, **overrides)
    renderer = _CaptureCompactPlanRenderer()
    result = renderer.render(
        config,
        CompactPlanLayout().calculate(config),
        number_duration_icons(events, config, "compactplan"),
        db or _DummyDB(),
    )
    return renderer, result, output


def _names_by_color_rank(renderer):
    """Event names in the details document's color_rank order."""
    from renderers.html_details import ordered_event_views

    config = renderer._config
    set_fields(config, details_md_sort=["color_rank", "start_date"])
    return [view.task_name for view in ordered_event_views(renderer.details_record, config)]


def _notes(renderer):
    return {note.event.task_name: note for note in renderer.details_record.events}


def test_the_chart_writes_no_companion_page(tmp_path):
    _, result, _ = _render(tmp_path, [_dur("Sprint 1", "20260309", "20260320", group="Team1")])

    assert result.page_count == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["compact.svg"]


def test_chart_page_carries_no_key(tmp_path):
    """Nothing of the key -- group names, the symbols -- is drawn on the
    chart itself.  (A bar carries its own task name.)"""
    renderer, _, _ = _render(tmp_path, [_dur("Sprint 1", "20260309", "20260320", group="Team1")])

    chart = " ".join(renderer.text_values)
    assert "Team1" not in chart
    assert "timeline" not in chart


def test_rows_rank_by_group_assignment_then_start_date(tmp_path):
    """Rows of one color sit together: groups in palette order (sorted
    names), each by start date; milestones, which take no color
    assignment, follow."""
    renderer, _, _ = _render(
        tmp_path,
        [
            _dur("B early", "20260309", "20260313", group="Beta"),
            _dur("A late", "20260323", "20260327", group="Alpha"),
            _milestone("Launch", "20260310"),
            _dur("A early", "20260316", "20260320", group="Alpha"),
        ],
    )

    assert _names_by_color_rank(renderer) == ["A early", "A late", "B early", "Launch"]


def test_rows_rank_style_rule_colors_in_rule_order(tmp_path):
    renderer, _, _ = _render(
        tmp_path,
        [
            _dur("Plain", "20260309", "20260313", group="Alpha"),
            _dur("Blue team", "20260310", "20260313", group="Beta"),
            _dur("Urgent", "20260323", "20260327", group="Beta") | {"Priority": 5},
            _dur("Urgent early", "20260316", "20260320", group="Alpha") | {"Priority": 5},
        ],
        theme_style_rules=[
            _fill_rule({"resource_group": "Beta"}, "#0000aa", name="beta"),
            _fill_rule({"priority": 5}, "#aa0000", name="urgent"),
        ],
    )

    assert _names_by_color_rank(renderer) == ["Blue team", "Urgent early", "Urgent", "Plain"]


def test_rows_cluster_by_the_color_each_bar_was_drawn_in(tmp_path):
    """An event's own Color joins whichever rows share that color -- a
    palette slot's, or, for a color the assignment never hands out, its own
    cluster after them."""
    renderer, _, _ = _render(
        tmp_path,
        [
            _dur("Own early", "20260309", "20260313", group="Alpha", color="#abcdef"),
            _dur("Beta own", "20260310", "20260313", group="Beta", color="#abcdef"),
            _dur("Alpha plain", "20260316", "20260320", group="Alpha"),
            _dur("Looks Beta", "20260311", "20260313", group="Alpha", color="#0000bb"),
            _dur("Beta plain", "20260317", "20260320", group="Beta"),
        ],
        compactplan_palette=["#0000aa", "#0000bb"],
    )

    assert _names_by_color_rank(renderer) == ["Alpha plain", "Looks Beta", "Beta plain", "Own early", "Beta own"]


def test_each_bar_records_the_color_it_was_drawn_in(tmp_path):
    from renderers.details_record import mark

    renderer, _, _ = _render(
        tmp_path,
        [
            _dur("Alpha work", "20260309", "20260320", group="A", color="#123456"),
            _dur("Beta work", "20260316", "20260327", group="B", color="#abcdef"),
        ],
    )

    notes = _notes(renderer)
    assert (notes["Alpha work"].assigned_color, notes["Alpha work"].color_source) == ("#123456", "event color")
    assert mark("bar", "#123456") in notes["Alpha work"].icons
    assert notes["Beta work"].assigned_color == "#abcdef"


def test_a_bar_records_the_palette_color_of_its_group(tmp_path):
    renderer, _, _ = _render(
        tmp_path,
        [_dur("Build", "20260309", "20260320", group="Dev")],
        compactplan_palette=["#0a0b0c"],
    )

    note = _notes(renderer)["Build"]
    assert (note.assigned_color, note.color_source) == ("#0a0b0c", "group palette")
    # ...the same color the bar was drawn in on the chart.
    assert _bar_fills(renderer) == {"#0a0b0c"}


def test_bars_take_one_color_per_wbs_group_over_their_own_and_resource_colors(tmp_path):
    renderer, _, _ = _render(
        tmp_path,
        [
            _dur("First", "20260309", "20260313", group="A", color="#abcdef") | {"WBS": "1.1.1"},
            _dur("Sibling", "20260316", "20260320", group="B") | {"WBS": "1.1.2"},
            _dur("Other", "20260317", "20260320", group="A", color="#abcdef") | {"WBS": "2.1.1"},
            _dur("Loose", "20260323", "20260327", group="A"),
        ],
        compactplan_palette=["#0000aa", "#0000bb", "#0000cc"],
    )

    notes = _notes(renderer)
    drawn = {name: (note.assigned_color, note.color_source) for name, note in notes.items()}
    assert drawn == {
        "First": ("#0000aa", "wbs group"),
        "Sibling": ("#0000aa", "wbs group"),
        "Other": ("#0000bb", "wbs group"),
        "Loose": ("#0000cc", "group palette"),
    }
    assert _names_by_color_rank(renderer) == ["First", "Sibling", "Other", "Loose"]


def test_a_style_rule_fill_wins_over_the_wbs_group_color(tmp_path):
    renderer, _, _ = _render(
        tmp_path,
        [_dur("Urgent", "20260309", "20260320") | {"Priority": 5, "WBS": "1.1"}],
        theme_style_rules=[_fill_rule({"priority": 5}, "#aa0000", name="urgent")],
    )

    note = _notes(renderer)["Urgent"]
    assert (note.assigned_color, note.color_source) == ("#aa0000", "style rule")


def test_a_style_rule_is_recorded_as_the_bars_source(tmp_path):
    renderer, _, _ = _render(
        tmp_path,
        [_dur("Urgent", "20260309", "20260320", group="Dev") | {"Priority": 5}],
        theme_style_rules=[_fill_rule({"priority": 5}, "#aa0000", name="urgent")],
    )

    note = _notes(renderer)["Urgent"]
    assert (note.assigned_color, note.color_source) == ("#aa0000", "style rule")
    # The color key names the rule that hands the color out.
    assert ("#aa0000", "urgent") in {(c.color, c.label) for c in renderer.details_record.colors}


def test_a_milestone_records_its_flag_in_its_color(tmp_path):
    from renderers.details_record import mark

    renderer, _, _ = _render(tmp_path, [_milestone("Go Live", "20260316", color="#fedcba")])

    assert mark("flag", "#fedcba", "milestone") in _notes(renderer)["Go Live"].icons


def test_the_record_keeps_the_days_on_the_axis(tmp_path):
    renderer, _, _ = _render(tmp_path, [_dur("Build", "20260309", "20260320", group="Dev")], db=_HolidayDB())

    assert "20260316" in renderer.details_record.visible_daykeys


def test_symbols_explain_continuation_only_when_a_bar_continues(tmp_path):
    renderer, _, _ = _render(tmp_path, [_dur("Short", "20260309", "20260313", group="A")])
    meanings = [symbol.meaning for symbol in renderer.details_record.symbols]
    assert "activity continues" not in meanings
    assert "timeline" in meanings

    renderer, _, _ = _render(tmp_path, [_dur("Long", "20260401", "20260515", group="A")])
    assert "activity continues" in [symbol.meaning for symbol in renderer.details_record.symbols]


def test_chart_page_keeps_the_bottom_rows_bars(tmp_path):
    """The chart's viewBox ends at its own ink, the lowest bar included."""
    renderer, _, output = _render(
        tmp_path,
        [_dur(f"T{n}", "20260309", "20260320", group="A") for n in range(4)],
        shrink_to_content=True,
    )

    match = re.search(r'viewBox="([^"]+)"', output.read_text())
    assert match is not None
    _, top, _, height = (float(v) for v in match.group(1).split())
    assert top + height >= max(p.bottom for p in renderer._placed_durations) - 1e-6
    assert top <= min(p.top for p in renderer._placed_durations)


# ---------------------------------------------------------------------------
# Milestone icons
# ---------------------------------------------------------------------------


class _LabelCaptureRenderer(_IconCaptureRenderer):
    """Adds label positions to the icon capture."""

    def __init__(self):
        super().__init__()
        self.text_calls: list[dict] = []

    def _draw_text(self, x, y, text, font_name, font_size, **kwargs):
        self.text_calls.append({"x": x, "y": y, "text": str(text), **kwargs})
        super()._draw_text(x, y, text, font_name, font_size, **kwargs)


def _milestone_with_icon(icon, color="#2e8b57"):
    event = _milestone("Go Live", "20260316", color=color)
    event["Icon"] = icon
    return event


def _render_milestone(tmp_path, event, **overrides):
    output = tmp_path / "compact.svg"
    config = _base_config(output)
    set_fields(config, **overrides)
    renderer = _LabelCaptureRenderer()
    renderer.render(config, CompactPlanLayout().calculate(config), [event], _IconDB())
    return renderer


def _milestone_icons(renderer):
    return [c for c in renderer.icon_calls if c.get("css_class") == "ec-milestone-marker"]


def test_a_milestone_icon_is_drawn_in_place_of_the_pennant(tmp_path):
    """Regression: the chart looked icons up with db.get_icon_svg, which
    CalendarDB does not have, so every milestone drew a flag."""
    renderer = _render_milestone(tmp_path, _milestone_with_icon("diamond"))

    chart_icon = _milestone_icons(renderer)[0]
    assert chart_icon["icon_name"] == "diamond"
    assert chart_icon["color"] == "#2e8b57"  # the milestone's own color
    # The stem stays, so the icon is still planted on its date.
    assert any(abs(x1 - x2) < 0.01 and y1 != y2 for x1, y1, x2, y2 in renderer.line_calls)


def test_the_theme_milestone_icon_applies_when_the_event_names_none(tmp_path):
    renderer = _render_milestone(tmp_path, _milestone_with_icon(""), compactplan_milestone_icon="diamond")

    assert [c["icon_name"] for c in _milestone_icons(renderer)][:1] == ["diamond"]


def test_an_unknown_milestone_icon_falls_back_to_the_flag(tmp_path):
    renderer = _render_milestone(tmp_path, _milestone_with_icon("no-such-icon"))

    assert _milestone_icons(renderer) == []


def test_a_milestone_label_starts_past_its_icon(tmp_path):
    renderer = _render_milestone(tmp_path, _milestone_with_icon("diamond"))

    chart_icon = _milestone_icons(renderer)[0]
    label = next(t for t in renderer.text_calls if t["text"] == "Go Live")
    assert label["x"] > chart_icon["x"] + chart_icon["size"]


def test_the_record_keeps_the_milestone_icon_the_chart_drew(tmp_path):
    renderer = _render_milestone(tmp_path, _milestone_with_icon("diamond"))

    # Drawn once, on the chart, and kept against its event for the details document.
    assert [c["icon_name"] for c in _milestone_icons(renderer)] == ["diamond"]
    assert [use.icon for use in renderer.details_record.events[0].icons] == ["diamond"]


# ---------------------------------------------------------------------------
# Time bands from the shared catalog: holiday, row_height, show_every
# ---------------------------------------------------------------------------


class _FlagDB(_DummyDB):
    """A public holiday on Mon 16 Mar, an observance on Wed 18 Mar."""

    _ROWS: ClassVar[dict] = {
        "20260316": [{"icon": "flag-us", "displayname": "Founders Day", "nonworkday": 1, "country": "US"}],
        "20260318": [{"icon": "flag-ca", "displayname": "Heritage Day", "nonworkday": 0, "country": "CA"}],
    }

    @classmethod
    def get_holidays_for_date(cls, daykey, country=None):
        return cls._ROWS.get(daykey, [])

    def get_icon_svg_map(self):
        square = '<svg viewBox="0 0 24 24"><rect width="24" height="24"/></svg>'
        return {"flag-us": square, "flag-ca": square}


def _render_bands(tmp_path, bands, db=None):
    output = tmp_path / "compact.svg"
    config = _base_config(output)
    set_bands(config, primary=bands)
    renderer = _IconCaptureRenderer()
    renderer.render(
        config,
        CompactPlanLayout().calculate(config),
        [_dur("Build", "20260309", "20260320", group="Dev")],
        db or _FlagDB(),
    )
    return renderer


def _band_rects(renderer):
    return [r for r in renderer.rect_calls if r.get("css_class") == "ec-band-cell"]


def test_the_holiday_band_draws_each_holidays_own_flag(tmp_path):
    renderer = _render_bands(tmp_path, [{"unit": "holiday", "label": "Holidays", "nonworkdays_only": False}])

    flags = {c["icon_name"] for c in renderer.icon_calls}
    assert {"flag-us", "flag-ca"} <= flags
    # A country flag keeps its own colors.
    assert all(c.get("color") is None for c in renderer.icon_calls if c["icon_name"].startswith("flag-"))


def test_the_holiday_band_can_hide_observances(tmp_path):
    renderer = _render_bands(tmp_path, [{"unit": "holiday", "label": "Holidays", "nonworkdays_only": True}])

    flags = {c["icon_name"] for c in renderer.icon_calls}
    assert "flag-us" in flags
    assert "flag-ca" not in flags


def test_the_holiday_band_puts_the_flag_on_its_day(tmp_path):
    renderer = _render_bands(tmp_path, [{"unit": "holiday", "label": "Holidays", "nonworkdays_only": False}])

    us = next(c for c in renderer.icon_calls if c["icon_name"] == "flag-us")
    # Mon 16 Mar is the 6th weekday of a range starting Mon 9 Mar.
    area_x, _, area_w, _ = CompactPlanLayout().calculate(renderer._config)["CompactPlanArea"]
    px_per_day = area_w / 35  # 7 working weeks
    assert area_x + 5 * px_per_day <= us["x"] <= area_x + 6 * px_per_day


def test_each_band_takes_its_own_row_height(tmp_path):
    renderer = _render_bands(
        tmp_path,
        [
            {"unit": "week", "row_height": 30, "fill_color": "#eeeeee"},
            {"unit": "date", "fill_color": "#dddddd"},
        ],
    )

    week = [r for r in _band_rects(renderer) if r["fill"] == "#eeeeee"]
    day = [r for r in _band_rects(renderer) if r["fill"] == "#dddddd"]
    assert {r["h"] for r in week} == {30.0}
    assert {r["h"] for r in day} == {12.0}  # the schema's default row height
    # The rows stack: the date row starts where the week row ends.
    assert day[0]["y"] == week[0]["y"] + 30.0


def test_show_every_merges_date_cells_within_a_week(tmp_path):
    renderer = _render_bands(
        tmp_path,
        [{"unit": "date", "show_every": 2, "fill_color": "#eeeeee", "alt_fill_color": "#dddddd"}],
    )

    # Seven working weeks of Mon-Tue, Wed-Thu, Fri cells.
    assert len(_band_rects(renderer)) == 7 * 3
    labels = set(renderer.text_values)
    assert {"9", "11", "13"} <= labels  # a merged cell shows its first day
    # Thu 12 and Thu 19 Mar sit in a merged cell; neither date recurs
    # unmerged in April (the 12th and 19th are Sundays).
    assert "12" not in labels and "19" not in labels


# ---------------------------------------------------------------------------
# Bar colors from style_rules (the rules every visualizer colors events by)
# ---------------------------------------------------------------------------


def _fill_rule(select, color, name=None):
    rule = {"name": name or f"fill {color}", "apply_to": ["box:event", "box:duration"], "style": {"fill": color}}
    if select:
        rule["select"] = select
    return rule


def _bar_rects(renderer):
    return [r for r in renderer.rect_calls if r.get("css_class") == "ec-duration-bar"]


def _bar_fills(renderer):
    return {r["fill"] for r in _bar_rects(renderer)}


def _render_colored(tmp_path, events, rules):
    renderer, _, _ = _render(tmp_path, events, theme_style_rules=rules)
    return renderer


def test_without_fill_rules_bars_take_their_group_palette_color(tmp_path):
    renderer, _, _ = _render(
        tmp_path,
        [_dur("Build", "20260309", "20260320", group="Dev")],
        compactplan_palette=["#0a0b0c"],
    )

    assert _bar_fills(renderer) == {"#0a0b0c"}


def test_a_matching_fill_rule_colors_the_bar(tmp_path):
    renderer = _render_colored(
        tmp_path,
        [
            _dur("Urgent", "20260309", "20260320", group="Dev") | {"Priority": 5},
            _dur("Routine", "20260309", "20260320", group="Dev"),
        ],
        [_fill_rule({"priority_min": 4}, "#aa0000")],
    )

    palette_color = effective_palettes(renderer._config.theme_v3.palettes).event[0]
    assert _bar_fills(renderer) == {"#aa0000", palette_color}


def test_the_last_matching_rule_wins(tmp_path):
    renderer = _render_colored(
        tmp_path,
        [_dur("Urgent", "20260309", "20260320", group="Dev") | {"Priority": 5}],
        [
            _fill_rule({"resource_group": "Dev"}, "#0000aa"),
            _fill_rule({"priority": 5}, "#aa0000"),
        ],
    )

    assert _bar_fills(renderer) == {"#aa0000"}


def test_a_fill_rule_beats_the_events_own_color(tmp_path):
    renderer = _render_colored(
        tmp_path,
        [_dur("Build", "20260309", "20260320", group="Dev", color="#123456")],
        [_fill_rule({"resource_group": "Dev"}, "#aa0000")],
    )

    assert _bar_fills(renderer) == {"#aa0000"}


def test_an_unmatched_bar_keeps_its_own_color(tmp_path):
    renderer = _render_colored(
        tmp_path,
        [_dur("Build", "20260309", "20260320", group="Dev", color="#123456")],
        [_fill_rule({"resource_group": "Ops"}, "#aa0000")],
    )

    assert _bar_fills(renderer) == {"#123456"}


def test_a_rule_with_no_select_colors_every_bar(tmp_path):
    renderer = _render_colored(
        tmp_path,
        [
            _dur("One", "20260309", "20260320", group="A"),
            _dur("Two", "20260309", "20260320", group="B"),
        ],
        [_fill_rule(None, "#777777", name="everything")],
    )

    assert _bar_fills(renderer) == {"#777777"}


# ---------------------------------------------------------------------------
# The standard duration bar on a compact plan.  How a bar fits its contents is
# tests/test_duration_bar.py's business; these cover rows, stacking and what
# the chart tells the bar.
# ---------------------------------------------------------------------------


class _BarTextRenderer(_IconCaptureRenderer):
    """Records each text's position, font and class."""

    def __init__(self):
        super().__init__()
        self.text_calls: list[dict] = []

    def _draw_text(self, x, y, text, font_name, font_size, **kwargs):
        self.text_calls.append(
            {"x": x, "y": y, "text": str(text), "font_name": font_name, "font_size": font_size, **kwargs}
        )
        super()._draw_text(x, y, text, font_name, font_size, **kwargs)


def _render_bars(tmp_path, events, **overrides):
    output = tmp_path / "compact.svg"
    config = _base_config(output)
    set_fields(config, **overrides)
    renderer = _BarTextRenderer()
    renderer.render(
        config, CompactPlanLayout().calculate(config), number_duration_icons(events, config, "compactplan"), _IconDB()
    )
    placed = sorted(renderer._placed_durations, key=lambda p: p.event.start)
    return renderer, config, placed


def _arrows(renderer):
    return [c for c in renderer.icon_calls if str(c.get("details_role") or "").startswith("continuation_")]


def _texts(renderer, css_class):
    return [c for c in renderer.text_calls if c.get("css_class") == css_class]


def test_bar_dates_are_off_unless_the_theme_turns_them_on(tmp_path):
    renderer, _, _ = _render_bars(tmp_path, [_dur("Build", "20260309", "20260320")])

    assert not _texts(renderer, "ec-duration-date")


def test_a_date_too_wide_for_its_column_is_left_out(tmp_path):
    renderer, _, _ = _render_bars(
        tmp_path,
        [_dur("Build", "20260309", "20260310")],
        compactplan_duration_show_start_date=True,
        compactplan_duration_date_format="MMMM D, YYYY",
    )

    assert not _texts(renderer, "ec-duration-date")


def test_a_bar_that_starts_early_gets_a_before_arrow_at_its_left_end(tmp_path):
    renderer, _, (bar,) = _render_bars(tmp_path, [_dur("Build", "20260201", "20260320")], show_continuation_icon=True)

    assert bar.starts_early
    assert not bar.continues
    (arrow,) = _arrows(renderer)
    assert (arrow["details_role"], arrow["icon_name"]) == ("continuation_before", "arrow-left")
    assert bar.x1 < arrow["x"] < (bar.x1 + bar.x2) / 2.0


def test_a_continuing_bar_gets_an_after_arrow_at_its_right_end(tmp_path):
    renderer, _, (bar,) = _render_bars(tmp_path, [_dur("Build", "20260413", "20260515")], show_continuation_icon=True)

    assert bar.continues
    (arrow,) = _arrows(renderer)
    assert arrow["details_role"] == "continuation_after"
    assert (bar.x1 + bar.x2) / 2.0 < arrow["x"] < bar.x2


def test_a_bar_inside_the_range_gets_no_arrow(tmp_path):
    renderer, _, (bar,) = _render_bars(tmp_path, [_dur("Build", "20260309", "20260320")], show_continuation_icon=True)

    assert not bar.starts_early
    assert not _arrows(renderer)


@pytest.mark.parametrize("rows", [1, 2])
def test_bar_height_comes_from_its_text_and_the_theme_rows(tmp_path, rows):
    event = _dur("Build", "20260309", "20260417") | {"Notes": "Execution window"}
    config = _base_config(tmp_path / "compact.svg")
    update_theme(config, compact_plan={"bar_rows": rows})
    renderer = _BarTextRenderer()
    renderer.render(config, CompactPlanLayout().calculate(config), [event], _IconDB())

    (bar,) = renderer._placed_durations
    assert bar.height == pytest.approx(bar_height(rows, bar_appearance(config, None, "white").style))
    assert ("Execution window" in [c["text"] for c in renderer.text_calls]) == (rows == 2)


@pytest.mark.parametrize("rows", [1, 2])
@pytest.mark.parametrize("lane_spacing", [6.0, 40.0])
def test_rows_stack_both_ways_from_the_axis_without_touching(tmp_path, rows, lane_spacing):
    config = _base_config(tmp_path / "compact.svg")
    set_fields(config, compactplan_lane_spacing=lane_spacing)
    update_theme(config, compact_plan={"bar_rows": rows}, timescale={"axis": {"padding": 4.0}})
    renderer = _CaptureCompactPlanRenderer()
    events = [_dur(f"T{n}", "20260309", "20260320", group="A") for n in range(6)]
    coords = CompactPlanLayout().calculate(config)
    renderer.render(config, coords, events, _DummyDB())

    _x, area_y, _w, area_h = coords["CompactPlanArea"]
    axis_y = area_y + area_h / 2.0
    above = sorted((p for p in renderer._placed_durations if p.row_y < axis_y), key=lambda p: -p.row_y)
    below = sorted((p for p in renderer._placed_durations if p.row_y > axis_y), key=lambda p: p.row_y)
    assert len(above) == len(below) == 3
    assert axis_y - above[0].bottom == pytest.approx(4.0)
    assert below[0].top - axis_y == pytest.approx(4.0)
    pitch = max(lane_spacing, above[0].height + 1.5)
    for near, far in pairwise(above):
        assert near.row_y - far.row_y == pytest.approx(pitch)
    for near, far in pairwise(below):
        assert far.row_y - near.row_y == pytest.approx(pitch)


def test_milestone_stems_clear_the_topmost_bar(tmp_path):
    renderer, _, _ = _render(
        tmp_path,
        [_dur(f"T{n}", "20260309", "20260320", group="A") for n in range(6)] + [_milestone("Gate", "20260312")],
    )

    stem_top = min(
        y2
        for (x1, _y1, x2, y2), kw in zip(renderer.line_calls, renderer.line_kwargs, strict=True)
        if kw.get("css_class") == "ec-milestone-marker" and x1 == x2
    )
    assert stem_top < min(p.top for p in renderer._placed_durations)


def test_back_to_back_bars_share_a_row():
    """Their shared edge is the same point, give or take floating point."""
    assert not CompactPlanRenderer._overlaps(40.73412887828162, 80.0, [(0.0, 40.73412887828163)])
    assert CompactPlanRenderer._overlaps(40.0, 80.0, [(0.0, 40.73412887828163)])


@pytest.mark.parametrize("rows", [1, 2])
def test_milestone_stems_lie_under_the_bars_and_their_labels_clear_the_top_row(tmp_path, rows):
    from config.config import get_font_path
    from renderers.glyph_cache import get_pil_font

    config = _base_config(tmp_path / "compact.svg")
    update_theme(config, compact_plan={"bar_rows": rows})
    renderer = _BarTextRenderer()
    events = [_dur(f"T{n}", "20260309", "20260424", group="A") for n in range(4)] + [_milestone("Gyp", "20260312")]
    order: list[str] = []
    for name in ("_draw_line", "_draw_rect"):
        inner = getattr(renderer, name)

        def recording(*args, _inner=inner, **kwargs):
            order.append(str(kwargs.get("css_class")))
            _inner(*args, **kwargs)

        setattr(renderer, name, recording)
    renderer.render(config, CompactPlanLayout().calculate(config), events, _IconDB())

    stems = [i for i, css in enumerate(order) if css == "ec-milestone-marker"]
    bars = [i for i, css in enumerate(order) if css == "ec-duration-bar"]
    assert stems
    assert max(stems) < min(bars)

    top = min(p.top for p in renderer._placed_durations)
    (label,) = [c for c in renderer.text_calls if c["text"] == "Gyp"]
    size = round(label["font_size"])
    descent = get_pil_font(get_font_path(label["font_name"]), size).getbbox("Gyp", anchor="ls")[3]
    assert label["y"] + descent < top


def test_a_bar_shorter_than_its_icon_keeps_that_room_clear(tmp_path):
    config = _base_config(tmp_path / "compact.svg")
    config.adjustedend = "20301231"  # five years: a few days are narrower than an icon
    renderer = _CaptureCompactPlanRenderer()
    events = [_dur("A", "20260309", "20260310"), _dur("B", "20260311", "20260312")]
    renderer.render(config, CompactPlanLayout().calculate(config), events, _DummyDB())

    a, b = renderer._placed_durations
    assert a.x2 - a.x1 < config.theme_v3.durations.icon_size
    assert a.x2 <= b.x1 + 1e-6  # clear by their dates...
    assert a.row_y != b.row_y  # ...but not once the icons reach past them


def test_bar_text_takes_its_colour_from_its_text_style(tmp_path):
    renderer, config, _ = _render_bars(tmp_path, [_dur("Build", "20260309", "20260320", color="navy")])

    (name,) = _texts(renderer, "ec-event-name")
    assert name["fill"] == config.theme_v3.text.event_name.color


def test_what_a_bar_cannot_show_reaches_the_details_record(tmp_path):
    renderer, _, _ = _render_bars(
        tmp_path,
        [_dur("A name far too long for two days", "20260309", "20260310")],
        compactplan_duration_show_start_date=True,
    )

    kinds = {e.kind for e in renderer.details_record.exceptions}
    assert {"date_omitted", "content_dropped"} <= kinds


def test_symbols_explain_the_before_arrow_only_when_a_bar_starts_early(tmp_path):
    renderer, _, _ = _render(tmp_path, [_dur("Short", "20260309", "20260313", group="A")])
    assert "activity began earlier" not in [symbol.meaning for symbol in renderer.details_record.symbols]

    renderer, _, _ = _render(tmp_path, [_dur("Early", "20260201", "20260313", group="A")])
    assert "activity began earlier" in [symbol.meaning for symbol in renderer.details_record.symbols]


def test_a_duration_icon_takes_the_shared_background_and_stroke(tmp_path, monkeypatch):
    monkeypatch.setitem(ICON_SETS, "test-diamond", ["diamond"])  # the one icon _IconDB serves
    output = tmp_path / "compact.svg"
    config = _base_config(output)
    set_fields(config, duration_icon_list="test-diamond")
    set_fields(config, duration_icon_background_color="gold")
    set_fields(config, duration_icon_stroke_color="crimson")
    renderer = CompactPlanRenderer()
    renderer.render(
        config,
        CompactPlanLayout().calculate(config),
        number_duration_icons([_dur("Build", "20260309", "20260320")], config, "compactplan"),
        _IconDB(),
    )

    svg = output.read_text()
    assert 'fill="gold"' in svg
    assert "stroke:crimson" in svg
