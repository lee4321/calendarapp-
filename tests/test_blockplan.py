from __future__ import annotations

import re
from itertools import pairwise
from pathlib import Path

import pytest
from band_helpers import set_bands, set_fields, update_theme
from fakes import FakeCalendarDB

from config.config import (
    create_calendar_config,
    setfontsizes,
)
from shared.data_models import Event
from visualizers.blockplan.layout import BlockPlanLayout
from visualizers.blockplan.renderer import BlockPlanRenderer


class _DummyDB(FakeCalendarDB):
    def get_palette(self, name):
        return None

    def is_nonworkday(self, daykey, country=None):
        return False


class _DummyIconDB(FakeCalendarDB):
    def get_palette(self, name):
        return None

    def get_icon_svg_map(self):
        return {"rocket": '<svg viewBox="0 0 24 24"><path d="M2 2h20v20H2z"/></svg>'}


class _CaptureBlockPlanRenderer(BlockPlanRenderer):
    def __init__(self):
        super().__init__()
        self.text_values: list[str] = []
        self.text_calls: list[dict] = []
        self.rect_calls: list[dict] = []
        self.line_calls: list[tuple[float, float, float, float]] = []
        self.line_kwargs: list[dict] = []
        self.icon_calls: list[dict] = []

    def _draw_text(self, x, y, text, font_name, font_size, **kwargs):
        self.text_values.append(str(text))
        self.text_calls.append(
            {
                "x": x,
                "y": y,
                "text": str(text),
                "font": font_name,
                "size": font_size,
                **kwargs,
            }
        )

    def _draw_rect(self, x, y, w, h, **kwargs):
        self.rect_calls.append({"x": x, "y": y, "w": w, "h": h, **kwargs})
        super()._draw_rect(x, y, w, h, **kwargs)

    def _draw_line(self, x1, y1, x2, y2, **kwargs):
        self.line_calls.append((x1, y1, x2, y2))
        self.line_kwargs.append(kwargs)
        super()._draw_line(x1, y1, x2, y2, **kwargs)

    def _draw_icon_svg(self, icon_name, x, baseline_y, size, **kwargs):
        self.icon_calls.append(
            {
                "icon_name": icon_name,
                "x": x,
                "baseline_y": baseline_y,
                "size": size,
                **kwargs,
            }
        )
        return True


def _base_config(output: Path):
    config = create_calendar_config()
    config.pageX, config.pageY = 792.0, 1224.0
    config = setfontsizes(config)
    config.adjustedstart = "20260101"
    config.adjustedend = "20260331"
    config.outputfile = str(output)
    config.include_header = True
    config.include_footer = True
    set_fields(
        config,
        blockplan_swimlanes=[
            {"name": "Engineering", "match": {"resource_groups": ["dev"]}},
            {"name": "Operations", "match": {"resource_groups": ["ops"]}},
        ],
    )
    return config


def test_blockplan_layout_contains_content_area(tmp_path):
    config = _base_config(tmp_path / "blockplan.svg")
    coords = BlockPlanLayout().calculate(config)

    assert "BlockPlanArea" in coords
    assert "HeaderLeft" in coords
    assert "FooterRight" in coords


def test_blockplan_renderer_renders_bands_and_lanes(tmp_path):
    output = tmp_path / "blockplan.svg"
    config = _base_config(output)
    coords = BlockPlanLayout().calculate(config)

    events = [
        {
            "Task_Name": "Sprint Build",
            "Start": "20260110",
            "End": "20260128",
            "Priority": 1,
            "Resource_Group": "dev",
        },
        {
            "Task_Name": "Go/No-Go",
            "Start": "20260202",
            "End": "20260202",
            "Priority": 2,
            "Resource_Group": "dev",
        },
    ]

    set_bands(
        config,
        primary=[
            {"label": "Fiscal Quarter", "unit": "fiscal_quarter"},
            {"label": "PI", "unit": "interval", "interval_days": 84, "prefix": "PI "},
            {"label": "Sprint", "unit": "interval", "interval_days": 14, "prefix": "Sprint "},
        ],
    )

    renderer = _CaptureBlockPlanRenderer()
    result = renderer.render(config, coords, events, _DummyDB())

    assert result.output_path == str(output)
    assert output.exists()
    assert any(v == "Fiscal Quarter" for v in renderer.text_values)
    assert any(v == "PI" for v in renderer.text_values)
    assert any(v == "Sprint" for v in renderer.text_values)
    assert any(v == "Engineering" for v in renderer.text_values)
    assert "Durations / Events" not in renderer.text_values
    assert renderer.line_calls


def test_blockplan_without_swimlanes_draws_one_unlabeled_lane(tmp_path):
    """No swimlanes configured → no lane labels, and every item is drawn."""
    output = tmp_path / "blockplan_no_lanes.svg"
    config = _base_config(output)
    set_fields(config, blockplan_swimlanes=[])
    assert config.theme_v3.blockplan.swimlanes == []
    coords = BlockPlanLayout().calculate(config)

    events = [
        {"Task_Name": "Sprint Build", "Start": "20260112", "End": "20260128", "Resource_Group": "dev"},
        {"Task_Name": "Go/No-Go", "Start": "20260202", "End": "20260202", "Resource_Group": "ops"},
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    assert "Sprint Build" in renderer.text_values
    assert "Go/No-Go" in renderer.text_values
    for label in ("Engineering", "Operations", "Quality", "All Items", "Lane"):
        assert label not in renderer.text_values


def test_blockplan_duration_text_is_vertically_centred_on_the_bar(tmp_path):
    """On a one-row bar the dates, task name and icon all centre on the bar's middle."""
    from config.config import get_font_path
    from renderers.text_utils import text_center_baseline

    output = tmp_path / "blockplan_dur_dates.svg"
    config = _base_config(output)
    set_fields(config, blockplan_swimlanes=[{"name": "All", "match": {}}])
    set_fields(
        config,
        blockplan_duration_show_start_date=True,
        blockplan_duration_show_end_date=True,
        blockplan_duration_icon_visible=True,
    )
    coords = BlockPlanLayout().calculate(config)

    events = [
        {
            "Task_Name": "Sprint Build",
            "Start": "20260112",
            "End": "20260227",
            "Resource_Group": "dev",
            "Icon": "rocket",
        }
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyIconDB())

    (bar,) = [r for r in renderer.rect_calls if r.get("css_class") == "ec-duration-bar"]
    center_y = bar["y"] + bar["h"] / 2.0
    texts = [c for c in renderer.text_calls if c.get("css_class") in ("ec-duration-date", "ec-event-name")]
    assert sorted(c["css_class"] for c in texts) == ["ec-duration-date", "ec-duration-date", "ec-event-name"]
    for call in texts:
        expected = text_center_baseline(center_y, get_font_path(call["font"]), call["size"])
        assert abs(call["y"] - expected) < 1e-6
    (icon,) = [c for c in renderer.icon_calls if c.get("css_class") == "ec-duration-icon"]
    assert abs(icon["baseline_y"] - renderer._icon_baseline(center_y, icon["size"])) < 1e-6


def test_blockplan_uses_user_date_range_for_timebands(tmp_path):
    output = tmp_path / "blockplan_user_bounds.svg"
    config = _base_config(output)
    config.weekend_style = 1
    # Simulate weekly-adjusted range differing from user request.
    config.userstart = "20260201"
    config.userend = "20260415"
    config.adjustedstart = "20260202"
    config.adjustedend = "20260501"
    set_bands(config, primary=[{"label": "Date", "unit": "date", "date_format": "D", "show_every": 1}])
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    cells = [kw for kw in renderer.rect_calls if kw.get("css_class") == "ec-band-cell"]
    # 1 Feb through mid April (a week-aligned visible range), not the adjusted 2 Feb through 1 May.
    assert 74 <= len(cells) < 89


def test_blockplan_interval_anchor_date(tmp_path):
    """Intervals anchored to a fixed date produce correct indices and boundaries.

    Anchor: 2026-01-05 (Mon), interval=14 days →
      Sprint 1: Jan 5–Jan 18, Sprint 2: Jan 19–Feb 1, Sprint 3: Feb 2–Feb 15, Sprint 4: Feb 16–Mar 1

    Range Jan 28–Feb 28 (workweek mode):
      Sprint 1 ends Jan 18 → entirely before range → absent
      Sprint 2 Jan 19–Feb 1: workdays Jan 28–30 visible → "Sprint 2" rendered
      Sprint 3 Feb 2–Feb 15: fully visible → "Sprint 3" rendered
      Sprint 4 Feb 16–Feb 28: partially visible → "Sprint 4" rendered
    """
    output = tmp_path / "blockplan_anchor.svg"
    config = _base_config(output)
    config.userstart = "20260128"
    config.userend = "20260228"
    config.adjustedstart = "20260128"
    config.adjustedend = "20260228"
    set_bands(
        config,
        primary=[
            {
                "label": "Sprint",
                "unit": "interval",
                "interval_days": 14,
                "prefix": "Sprint ",
                "start_index": 1,
                "anchor_date": "2026-01-05",
                "fill_color": "none",
                "show_every": 1,
            }
        ],
    )
    renderer = _CaptureBlockPlanRenderer()
    coords = BlockPlanLayout().calculate(config)
    renderer.render(config, coords, events=[], db=_DummyDB())

    assert "Sprint 2" in renderer.text_values
    assert "Sprint 3" in renderer.text_values
    assert "Sprint 4" in renderer.text_values
    assert "Sprint 1" not in renderer.text_values


def test_blockplan_row_vline_draws_a_line_at_every_segment_start(tmp_path):
    output = tmp_path / "blockplan_lines.svg"
    config = _base_config(output)
    config.userstart = "20260202"  # Monday
    config.userend = "20260210"
    config.adjustedstart = "20260202"
    config.adjustedend = "20260210"
    set_bands(
        config,
        primary=[
            {
                "label": "Date",
                "unit": "date",
                "date_format": "YYYYMMDD",
                "vline": {"color": "orange", "width": 3.0, "dasharray": "5,2", "opacity": 0.5},
            }
        ],
    )
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    svg = output.read_text()
    lines = re.findall(r'<path d="M ([\d.]+) ([\d.]+) L \1 ([\d.]+)"[^>]*stroke="orange"[^>]*class="ec-vline"', svg)
    assert len(lines) == 7  # one per weekday, Monday 2 Feb to Tuesday 10 Feb
    assert 'stroke-width="3"' in svg and 'stroke-dasharray="5,2"' in svg and 'stroke-opacity="0.5"' in svg


def test_blockplan_band_box_role_sets_the_cell_stroke(tmp_path):
    config = _base_config(tmp_path / "blockplan_band_stroke.svg")
    config.userstart, config.userend = "20260202", "20260210"
    config.adjustedstart, config.adjustedend = "20260202", "20260210"
    set_bands(
        config,
        primary=[{"label": "Date", "unit": "date", "date_format": "YYYYMMDD"}, {"label": "Week", "unit": "week"}],
    )
    update_theme(
        config,
        boxes={"band": {"stroke": "orange", "stroke_width": 2.5, "stroke_opacity": 0.4, "stroke_dasharray": "3,1"}},
    )
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    styled = [kw for kw in renderer.rect_calls if kw.get("stroke") == "orange"]
    classes = [kw["css_class"] for kw in styled]
    assert classes.count("ec-heading-cell") == 2  # both rows' heading cells
    assert classes.count("ec-band-cell") > 2
    for kw in styled:
        assert (kw["stroke_width"], kw["stroke_opacity"], kw["stroke_dasharray"]) == (2.5, 0.4, "3,1")


def test_blockplan_row_border_beats_the_band_box_role(tmp_path):
    config = _base_config(tmp_path / "blockplan_band_stroke_color.svg")
    config.userstart, config.userend = "20260202", "20260210"
    config.adjustedstart, config.adjustedend = "20260202", "20260210"
    set_bands(config, primary=[{"label": "Date", "unit": "date", "date_format": "YYYYMMDD", "stroke_color": "purple"}])
    update_theme(config, boxes={"band": {"stroke": "orange", "stroke_width": 2.5}})
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    purple = [kw for kw in renderer.rect_calls if kw.get("stroke") == "purple"]
    assert purple
    assert not [kw for kw in renderer.rect_calls if kw.get("stroke") == "orange"]


def _wbs_dur(name, start, end, wbs, *, rollup=False, color=None):
    return {"Task_Name": name, "Start": start, "End": end, "WBS": wbs, "Rollup": rollup, "Color": color, "Priority": 1}


def _row_by_name(events, depth, order=None):
    placed = BlockPlanRenderer._duration_rows([Event.from_dict(e) for e in events], 0.0, 100.0, depth, order)
    return {event.task_name: row for event, row in placed}


def test_blockplan_rollup_sits_above_its_wbs_family():
    events = [
        _wbs_dur("one a", "20260202", "20260213", "NP.1.1"),
        _wbs_dur("phase one", "20260202", "20260227", "NP.1", rollup=True),
        _wbs_dur("one b", "20260216", "20260220", "NP.1.2"),
        _wbs_dur("phase two", "20260302", "20260327", "NP.2", rollup=True),
        _wbs_dur("two a", "20260302", "20260313", "NP.2.1"),
    ]
    rows = _row_by_name(events, 2)
    assert rows["phase one"] == 0
    assert rows["phase two"] == 0
    assert min(rows["one a"], rows["one b"], rows["two a"]) >= 1

    # Without grouping and with a pure date-order item_placement_order (no
    # "wbs" token), date order puts the shorter child first.
    flat = _row_by_name(events, 0, order=["start_date"])
    assert flat["one a"] == 0
    assert flat["phase one"] == 1


def test_blockplan_family_root_leads_even_without_rollup_flag():
    """The bar whose WBS is the family code leads; a child that does not
    overlap it is still kept in a row below it."""
    events = [
        _wbs_dur("three early", "20260302", "20260306", "NP.3.1"),
        _wbs_dur("phase three", "20260310", "20260320", "NP.3"),
    ]
    rows = _row_by_name(events, 2)
    assert rows["phase three"] == 0
    assert rows["three early"] == 1


def _wbs_render_fills(tmp_path, depth):
    config = _base_config(tmp_path / f"blockplan_wbs_{depth}.svg")
    config.userstart = config.adjustedstart = "20260202"
    config.userend = config.adjustedend = "20260331"
    set_fields(config, blockplan_palette=["red", "green", "blue"], blockplan_wbs_group_depth=depth)
    events = [
        _wbs_dur("phase one", "20260202", "20260227", "NP.1", rollup=True),
        _wbs_dur("one a", "20260202", "20260213", "NP.1.1", color="skyblue"),
        _wbs_dur("phase two", "20260302", "20260327", "NP.2", rollup=True),
        _wbs_dur("two a", "20260302", "20260313", "NP.2.1", color="steelblue"),
        _wbs_dur("loose", "20260309", "20260313", None, color="gold"),
    ]
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, BlockPlanLayout().calculate(config), events=events, db=_DummyDB())
    return sorted(kw["fill"] for kw in renderer.rect_calls if kw.get("css_class") == "ec-duration-bar")


def test_blockplan_durations_in_a_wbs_family_share_a_palette_color(tmp_path):
    # Families take palette colors in date order; a bar with no WBS keeps its own color.
    assert _wbs_render_fills(tmp_path, 2) == ["gold", "green", "green", "red", "red"]


def test_blockplan_wbs_group_depth_zero_keeps_event_colors(tmp_path):
    fills = _wbs_render_fills(tmp_path, 0)
    assert {"skyblue", "steelblue", "gold"} <= set(fills)


def test_blockplan_weekends_zero_shows_only_weekdays_in_date_band(tmp_path):
    output = tmp_path / "blockplan_weekdays_only.svg"
    config = _base_config(output)
    config.weekend_style = 0
    config.userstart = "20260201"  # Sunday
    config.userend = "20260203"
    config.adjustedstart = "20260201"
    config.adjustedend = "20260203"
    set_bands(config, primary=[{"label": "Date", "unit": "date", "date_format": "YYYYMMDD", "show_every": 1}])
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    assert "20260201" not in renderer.text_values
    assert "20260202" in renderer.text_values
    assert "20260203" in renderer.text_values


def test_blockplan_duration_notes_rendered_when_include_notes_enabled(tmp_path):
    output = tmp_path / "blockplan_duration_notes.svg"
    config = _base_config(output)
    update_theme(config, blockplan={"bar_rows": 2})
    # Tall lanes, so a two-row bar has the height it needs.
    set_fields(config, blockplan_lane_split_ratio=0.0)
    coords = BlockPlanLayout().calculate(config)

    events = [
        {
            "Task_Name": "Cutover Window",
            "Start": "20260210",
            "End": "20260320",
            "Notes": "Freeze changes",
            "Priority": 1,
            "Resource_Group": "dev",
        },
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    assert "Cutover Window" in renderer.text_values
    assert "Freeze changes" in renderer.text_values


def test_blockplan_event_icon_is_rendered_when_present(tmp_path):
    output = tmp_path / "blockplan_event_icon.svg"
    config = _base_config(output)
    config.userstart = "20260210"
    config.userend = "20260212"
    config.adjustedstart = "20260210"
    config.adjustedend = "20260212"
    set_bands(config, primary=[{"label": "Date", "unit": "date", "date_format": "YYYYMMDD", "show_every": 1}])
    coords = BlockPlanLayout().calculate(config)
    events = [
        {
            "Task_Name": "Launch Window",
            "Start": "20260210",
            "End": "20260210",
            "Priority": 1,
            "Resource_Group": "dev",
            "Icon": "rocket",
        },
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyIconDB())

    assert renderer.icon_calls
    assert renderer.icon_calls[0]["icon_name"] == "rocket"
    assert renderer.icon_calls[0]["anchor"] == "start"
    name_y = next(c["y"] for c in renderer.text_calls if c["text"] == "Launch Window")
    assert renderer.icon_calls[0]["baseline_y"] == name_y


def test_blockplan_event_icon_aligns_with_name_when_notes_included(tmp_path):
    output = tmp_path / "blockplan_event_icon_notes.svg"
    config = _base_config(output)
    config.include_notes = True
    config.userstart = "20260210"
    config.userend = "20260212"
    config.adjustedstart = "20260210"
    config.adjustedend = "20260212"
    set_bands(config, primary=[{"label": "Date", "unit": "date", "date_format": "YYYYMMDD", "show_every": 1}])
    coords = BlockPlanLayout().calculate(config)
    events = [
        {
            "Task_Name": "Readiness",
            "Start": "20260210",
            "End": "20260210",
            "Notes": "Gate check",
            "Priority": 1,
            "Resource_Group": "dev",
            "Icon": "rocket",
        },
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyIconDB())

    assert renderer.icon_calls
    name_y = next(c["y"] for c in renderer.text_calls if c["text"] == "Readiness")
    assert renderer.icon_calls[0]["baseline_y"] == name_y


def test_blockplan_event_date_drawn_above_name_and_no_overwrite(tmp_path):
    output = tmp_path / "blockplan_event_date.svg"
    config = _base_config(output)
    set_fields(config, blockplan_event_show_date=True, blockplan_event_date_format="MMM D")
    config.userstart = "20260210"
    config.userend = "20260212"
    config.adjustedstart = "20260210"
    config.adjustedend = "20260212"
    set_bands(config, primary=[{"label": "Date", "unit": "date", "date_format": "YYYYMMDD", "show_every": 1}])
    set_fields(config, blockplan_swimlanes=[{"name": "Engineering", "match": {"resource_groups": ["dev"]}}])
    coords = BlockPlanLayout().calculate(config)
    events = [
        {
            "Task_Name": "Launch Window",
            "Start": "20260210",
            "End": "20260210",
            "Priority": 1,
            "Resource_Group": "dev",
            "Icon": "rocket",
        },
        {
            "Task_Name": "Launch Backup",
            "Start": "20260210",
            "End": "20260210",
            "Priority": 2,
            "Resource_Group": "dev",
            "Icon": "rocket",
        },
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyIconDB())

    assert "Feb 10" in renderer.text_values
    date_call = next(c for c in renderer.text_calls if c["text"] == "Feb 10")
    name_call = next(c for c in renderer.text_calls if c["text"] == "Launch Window")
    assert date_call["y"] < name_call["y"]  # SVG: above = smaller Y
    assert date_call["font"] == config.get_text_style("ec-event-date").font

    name_y_a = next(c["y"] for c in renderer.text_calls if c["text"] == "Launch Window")
    name_y_b = next(c["y"] for c in renderer.text_calls if c["text"] == "Launch Backup")
    assert name_y_a != name_y_b


def test_blockplan_lane_label_alignment_and_multiline(tmp_path):
    output = tmp_path / "blockplan_lane_label_align.svg"
    config = _base_config(output)
    set_fields(
        config,
        blockplan_swimlanes=[
            {
                "name": "Lane A\nLane B",
                "label_align_h": "center",
                "label_align_v": "top",
                "match": {"resource_groups": ["dev"]},
            }
        ],
    )
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    lane_a = next(c for c in renderer.text_calls if c["text"] == "Lane A")
    lane_b = next(c for c in renderer.text_calls if c["text"] == "Lane B")
    assert lane_a["anchor"] == "middle"
    assert lane_a["y"] < lane_b["y"]  # SVG: Lane A above Lane B = smaller Y


def test_blockplan_lane_label_rotation(tmp_path):
    """Global lane_label_rotation and per-lane label_rotation both produce a
    rotate(...) SVG transform on lane-label text calls."""
    output = tmp_path / "blockplan_lane_label_rotation.svg"
    config = _base_config(output)

    # Global rotation applied to all lanes
    set_fields(config, blockplan_lane_label_rotation=-90.0)
    set_fields(
        config,
        blockplan_swimlanes=[
            {"name": "Alpha", "match": {}},
            {"name": "Beta", "label_rotation": 45.0, "match": {}},  # per-lane override
            {
                "name": "Gamma",
                "label_rotation": 0.0,
                "match": {},
            },  # explicit zero = no transform
        ],
    )
    set_bands(config, primary=[])
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    alpha = next(c for c in renderer.text_calls if c["text"] == "Alpha")
    beta = next(c for c in renderer.text_calls if c["text"] == "Beta")
    gamma = next(c for c in renderer.text_calls if c["text"] == "Gamma")

    # Alpha inherits global -90° → transform must contain "rotate(-90"
    assert alpha.get("transform") is not None, "Alpha should have a rotation transform"
    assert "rotate(-90" in alpha["transform"]

    # Beta has per-lane 45° override → transform must contain "rotate(45"
    assert beta.get("transform") is not None, "Beta should have a rotation transform"
    assert "rotate(45" in beta["transform"]

    # Gamma explicitly sets 0° → no transform
    assert not gamma.get("transform"), "Gamma rotation=0 should produce no transform"


def test_blockplan_timeband_per_band_style_and_palette(tmp_path):
    output = tmp_path / "blockplan_timeband_style.svg"
    config = _base_config(output)
    config.userstart = "20260202"
    config.userend = "20260206"
    config.adjustedstart = "20260202"
    config.adjustedend = "20260206"
    set_bands(
        config,
        primary=[
            {
                "label": "Date Band",
                "unit": "date",
                "date_format": "D",
                "font": "Roboto-Bold",
                "font_size": 13.0,
                "font_color": "darkred",
                "fill_palette": ["#111111", "#222222"],
                "show_every": 1,
            }
        ],
    )
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    # The heading is styled like the row's cells and aligned by the timescale.
    heading = next(c for c in renderer.text_calls if c["text"] == "Date Band")
    assert (heading["font"], heading["size"], heading["fill"]) == ("Roboto-Bold", 13.0, "darkred")
    assert heading["anchor"] == "end"

    # Segment labels use per-band font config.
    seg = next(c for c in renderer.text_calls if c["text"] == "2")
    assert seg["font"] == "Roboto-Bold"
    assert seg["size"] == 13.0
    assert seg["fill"] == "darkred"

    # Palette alternates for segment rectangles.
    seg_fills = [r.get("fill") for r in renderer.rect_calls if r.get("fill") in {"#111111", "#222222"}]
    assert len(seg_fills) >= 2
    assert seg_fills[0] != seg_fills[1]


def test_blockplan_event_notes_and_y_adjustment_for_collisions(tmp_path):
    output = tmp_path / "blockplan_event_notes.svg"
    config = _base_config(output)
    config.include_notes = True
    config.userstart = "20260210"
    config.userend = "20260212"
    config.adjustedstart = "20260210"
    config.adjustedend = "20260212"
    set_bands(config, primary=[{"label": "Date", "unit": "date", "date_format": "YYYYMMDD", "show_every": 1}])
    set_fields(config, blockplan_swimlanes=[{"name": "Engineering", "match": {"resource_groups": ["dev"]}}])
    coords = BlockPlanLayout().calculate(config)

    events = [
        {
            "Task_Name": "Launch Window",
            "Start": "20260210",
            "End": "20260210",
            "Notes": "Primary",
            "Priority": 1,
            "Resource_Group": "dev",
        },
        {
            "Task_Name": "Launch Window B",
            "Start": "20260210",
            "End": "20260210",
            "Notes": "Secondary",
            "Priority": 2,
            "Resource_Group": "dev",
        },
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    assert "Primary" in renderer.text_values
    assert "Secondary" in renderer.text_values

    y_a = next(c["y"] for c in renderer.text_calls if c["text"] == "Launch Window")
    y_b = next(c["y"] for c in renderer.text_calls if c["text"] == "Launch Window B")
    assert y_a != y_b


def test_blockplan_split_ratio_zero_removes_dividing_line(tmp_path):
    """split_ratio=0.0 must not draw a dividing line inside any swimlane."""
    output = tmp_path / "blockplan_split_zero.svg"
    config = _base_config(output)
    set_fields(config, blockplan_lane_split_ratio=0.0)
    set_fields(config, blockplan_swimlanes=[{"name": "All", "match": {}}])
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    # With split_ratio=0.0 the split line (horizontal inside timeline area, not the
    # outer lane border) must not exist.  The outer border lines are x1!=x2; the
    # split divider would have y1==y2 and span from timeline_x to timeline_x+timeline_w.
    # We simply verify no horizontal line was drawn strictly *inside* the lane area.
    area_x, area_y, _area_w, area_h = coords["BlockPlanArea"]
    horizontal_interior = [
        (x1, y1, x2, y2)
        for (x1, y1, x2, y2) in renderer.line_calls
        if y1 == y2 and x1 > area_x and x2 > area_x and area_y < y1 < (area_y + area_h)
    ]
    # The only horizontal line that should remain is the bands/lanes separator,
    # not a split divider inside the swimlane body.
    # Count: without split line there should be ≤1 (the band-area separator).
    assert len(horizontal_interior) <= 1


def test_blockplan_split_ratio_zero_gives_full_lane_to_both_types(tmp_path):
    """split_ratio=0.0 (no divider) must render both events and durations, and
    their vertical extents must not overlap each other."""
    output = tmp_path / "blockplan_split_zero_full.svg"
    config = _base_config(output)
    set_fields(config, blockplan_lane_split_ratio=0.0)
    set_fields(config, blockplan_swimlanes=[{"name": "All", "match": {}}])
    set_bands(config, primary=[])
    coords = BlockPlanLayout().calculate(config)

    events = [
        # A duration bar
        {
            "Task_Name": "Big Sprint",
            "Start": "20260106",
            "End": "20260120",
            "Priority": 1,
            "Resource_Group": "dev",
        },
        # A point event
        {
            "Task_Name": "Kickoff",
            "Start": "20260106",
            "End": "20260106",
            "Priority": 1,
            "Resource_Group": "dev",
        },
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    # Both the duration rect and the event label must be drawn.
    sprint_rects = [
        r for r in renderer.rect_calls if r.get("fill") not in {"none", None, ""} and r["w"] > 10
    ]  # wide rect = duration bar
    kickoff_texts = [c for c in renderer.text_calls if c["text"] == "Kickoff"]

    assert sprint_rects, "Duration bar should be drawn when split_ratio=0.0"
    assert kickoff_texts, "Point event should be drawn when split_ratio=0.0"

    # Both should be placed within the full lane height.
    _area_x, area_y, _area_w, area_h = coords["BlockPlanArea"]
    bar_y = sprint_rects[0]["y"]
    bar_bottom = bar_y + sprint_rects[0]["h"]
    evt_y = kickoff_texts[0]["y"]
    assert area_y <= bar_y <= area_y + area_h, "Duration bar must be within lane bounds"
    assert area_y <= evt_y <= area_y + area_h, "Event text must be within lane bounds"

    # The event text baseline must not fall inside the duration bar's vertical extent.
    # (Proves the two types are placed in non-overlapping vertical slices.)
    assert not (bar_y <= evt_y <= bar_bottom), (
        f"Event text (y={evt_y:.1f}) overlaps duration bar extent [{bar_y:.1f} … {bar_bottom:.1f}]"
    )


def test_blockplan_split_ratio_custom_value_draws_line_at_correct_position(tmp_path):
    """split_ratio=0.3 draws the divider at 70% from the bottom (30% from top)."""
    output = tmp_path / "blockplan_split_custom.svg"
    config = _base_config(output)
    set_fields(config, blockplan_lane_split_ratio=0.3)
    set_fields(config, blockplan_swimlanes=[{"name": "All", "match": {}}])
    set_bands(config, primary=[])
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    _area_x, area_y, _area_w, area_h = coords["BlockPlanArea"]
    # With no time bands the lane area equals the full BlockPlanArea.
    # lane_top == area_y (SVG top), lane_bottom == area_y + area_h (SVG bottom).
    lane_h = area_h
    expected_split = area_y + lane_h * 0.3  # split_ratio=0.3 from SVG top
    horizontal_interior = [
        (x1, y1, x2, y2) for (x1, y1, x2, y2) in renderer.line_calls if y1 == y2 and abs(y1 - expected_split) < 1.0
    ]
    assert horizontal_interior, "Expected a dividing line near the 0.3 split position"


def test_blockplan_per_lane_split_ratio_overrides_global(tmp_path):
    """A per-lane split_ratio key overrides the global blockplan_lane_split_ratio."""
    output = tmp_path / "blockplan_per_lane_split.svg"
    config = _base_config(output)
    set_fields(config, blockplan_lane_split_ratio=0.5)  # global
    set_fields(
        config,
        blockplan_swimlanes=[
            {
                "name": "NoSplit",
                "split_ratio": 0.0,  # per-lane override
                "match": {},
            }
        ],
    )
    set_bands(config, primary=[])
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    area_x, area_y, _area_w, area_h = coords["BlockPlanArea"]
    horizontal_interior = [
        (x1, y1, x2, y2)
        for (x1, y1, x2, y2) in renderer.line_calls
        if y1 == y2 and x1 > area_x and x2 > area_x and area_y < y1 < (area_y + area_h)
    ]
    assert len(horizontal_interior) <= 1


def test_blockplan_item_placement_order_events_first_puts_events_on_top(tmp_path):
    """item_placement_order=['events','durations'] should place events in the upper section."""
    output = tmp_path / "blockplan_events_top.svg"
    config = _base_config(output)
    set_fields(config, item_placement_order=["events", "durations"])
    set_fields(config, blockplan_lane_split_ratio=0.5)
    set_fields(config, blockplan_swimlanes=[{"name": "All", "match": {}}])
    set_bands(config, primary=[])
    coords = BlockPlanLayout().calculate(config)

    events = [
        # A duration bar
        {
            "Task_Name": "Big Sprint",
            "Start": "20260110",
            "End": "20260128",
            "Priority": 1,
            "Resource_Group": "dev",
        },
        # A point event
        {
            "Task_Name": "Kickoff",
            "Start": "20260115",
            "End": "20260115",
            "Priority": 1,
            "Resource_Group": "dev",
        },
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    _area_x, area_y, _area_w, area_h = coords["BlockPlanArea"]
    lane_mid = area_y + area_h / 2.0

    # With events on top, the "Kickoff" event text should be above the midpoint
    # and the "Big Sprint" duration text should be below it.
    kickoff_y = next((c["y"] for c in renderer.text_calls if c["text"] == "Kickoff"), None)
    sprint_y = next((c["y"] for c in renderer.text_calls if c["text"] == "Big Sprint"), None)

    assert kickoff_y is not None, "Kickoff event label not rendered"
    assert sprint_y is not None, "Big Sprint duration label not rendered"
    # In SVG coords (Y down), "above the mid" means smaller Y value.
    assert kickoff_y < lane_mid, "Kickoff event should be in the upper (events) section"
    assert sprint_y > lane_mid, "Big Sprint duration should be in the lower (durations) section"


def test_blockplan_item_placement_order_durations_first_default_behavior(tmp_path):
    """Default item_placement_order keeps durations in the upper section."""
    output = tmp_path / "blockplan_durations_top.svg"
    config = _base_config(output)
    set_fields(config, item_placement_order=["priority"])  # default — durations stay on top
    set_fields(config, blockplan_lane_split_ratio=0.5)
    set_fields(config, blockplan_swimlanes=[{"name": "All", "match": {}}])
    set_bands(config, primary=[])
    coords = BlockPlanLayout().calculate(config)

    events = [
        {
            "Task_Name": "Big Sprint",
            "Start": "20260110",
            "End": "20260128",
            "Priority": 1,
            "Resource_Group": "dev",
        },
        {
            "Task_Name": "Kickoff",
            "Start": "20260115",
            "End": "20260115",
            "Priority": 1,
            "Resource_Group": "dev",
        },
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    _area_x, area_y, _area_w, area_h = coords["BlockPlanArea"]
    lane_mid = area_y + area_h / 2.0

    kickoff_y = next((c["y"] for c in renderer.text_calls if c["text"] == "Kickoff"), None)
    sprint_y = next((c["y"] for c in renderer.text_calls if c["text"] == "Big Sprint"), None)

    assert kickoff_y is not None
    assert sprint_y is not None
    # In SVG coords (Y down): durations on top → sprint_y < lane_mid; events below → kickoff_y > lane_mid.
    assert sprint_y < lane_mid, "Big Sprint duration should be in the upper (durations) section"
    assert kickoff_y > lane_mid, "Kickoff event should be in the lower (events) section"


def test_blockplan_per_lane_fill_color_applied_to_heading_cell(tmp_path):
    """fill_color on a swimlane dict is used for that lane's heading cell background."""
    output = tmp_path / "blockplan_per_lane_fill.svg"
    config = _base_config(output)
    config.blockplan_lane_heading_fill_color = "white"  # global default
    set_fields(
        config,
        blockplan_swimlanes=[
            {
                "name": "Highlight",
                "fill_color": "gold",
                "match": {"resource_groups": ["dev"]},
            },
            {
                "name": "Normal",
                "match": {"resource_groups": ["ops"]},
            },
        ],
    )
    set_bands(config, primary=[])
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    heading_fills = [r.get("fill") for r in renderer.rect_calls if r.get("fill") == "gold"]
    assert heading_fills, "Expected at least one rect drawn with per-lane fill_color 'gold'"


def test_blockplan_per_lane_label_color_applied_to_label_text(tmp_path):
    """label_color on a swimlane dict overrides the global lane_label_color for that lane."""
    output = tmp_path / "blockplan_per_lane_label_color.svg"
    config = _base_config(output)
    config.blockplan_lane_label_color = "black"  # global default
    set_fields(
        config,
        blockplan_swimlanes=[
            {
                "name": "Teal Lane",
                "label_color": "teal",
                "match": {},
            },
        ],
    )
    set_bands(config, primary=[])
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    label_call = next((c for c in renderer.text_calls if c["text"] == "Teal Lane"), None)
    assert label_call is not None, "Lane label not rendered"
    assert label_call["fill"] == "teal", "Expected per-lane label_color 'teal'"


def test_blockplan_per_lane_timeline_fill_color_paints_content_area(tmp_path):
    """timeline_fill_color on a swimlane dict fills the content area of that lane."""
    output = tmp_path / "blockplan_timeline_fill.svg"
    config = _base_config(output)
    set_fields(
        config,
        blockplan_swimlanes=[
            {
                "name": "Shaded",
                "timeline_fill_color": "lightyellow",
                "match": {},
            },
        ],
    )
    set_bands(config, primary=[])
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    shaded = [r for r in renderer.rect_calls if r.get("fill") == "lightyellow"]
    assert shaded, "Expected a rect with timeline_fill_color 'lightyellow'"
    # The timeline rect has x >= the label column boundary.
    area_x, _area_y, area_w, _area_h = coords["BlockPlanArea"]
    label_w = min(area_w * 0.45, max(80.0, area_w * config.theme_v3.blockplan.label_column_ratio))
    timeline_x = area_x + label_w
    assert any(r["x"] >= timeline_x - 1.0 for r in shaded), "Shaded rect should be in timeline area"


def test_blockplan_match_priority_exact_filters_events(tmp_path):
    """match.priority filters events to only those with the specified priority."""
    output = tmp_path / "blockplan_match_priority.svg"
    config = _base_config(output)
    set_fields(
        config,
        blockplan_swimlanes=[
            {"name": "Critical", "match": {"priority": 1}},
            {"name": "Normal", "match": {"priority": [2, 3]}},
        ],
    )
    set_bands(config, primary=[])
    coords = BlockPlanLayout().calculate(config)

    events = [
        # All dates are weekdays (Jan 12=Mon, Jan 14=Wed, Jan 16=Fri, Jan 20=Tue)
        {
            "Task_Name": "P1 Task",
            "Start": "20260112",
            "End": "20260112",
            "Priority": 1,
            "Resource_Group": "dev",
        },
        {
            "Task_Name": "P2 Task",
            "Start": "20260114",
            "End": "20260114",
            "Priority": 2,
            "Resource_Group": "dev",
        },
        {
            "Task_Name": "P3 Task",
            "Start": "20260116",
            "End": "20260116",
            "Priority": 3,
            "Resource_Group": "dev",
        },
        {
            "Task_Name": "P9 Task",
            "Start": "20260120",
            "End": "20260120",
            "Priority": 9,
            "Resource_Group": "dev",
        },
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    assert "P1 Task" in renderer.text_values
    assert "P2 Task" in renderer.text_values
    assert "P3 Task" in renderer.text_values
    # P9 Task has no matching lane and show_unmatched_lane defaults to True
    assert "P9 Task" in renderer.text_values


def test_blockplan_match_priority_range_filters_events(tmp_path):
    """match.priority_min / priority_max filter events by priority range."""
    output = tmp_path / "blockplan_match_priority_range.svg"
    config = _base_config(output)
    set_fields(config, blockplan_show_unmatched_lane=False)
    set_fields(
        config,
        blockplan_swimlanes=[
            {"name": "High", "match": {"priority_max": 2}},
        ],
    )
    set_bands(config, primary=[])
    coords = BlockPlanLayout().calculate(config)

    events = [
        # Jan 12=Monday, Jan 14=Wednesday — both weekdays
        {
            "Task_Name": "Hi Pri",
            "Start": "20260112",
            "End": "20260112",
            "Priority": 1,
            "Resource_Group": "dev",
        },
        {
            "Task_Name": "Lo Pri",
            "Start": "20260114",
            "End": "20260114",
            "Priority": 5,
            "Resource_Group": "dev",
        },
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    assert "Hi Pri" in renderer.text_values
    assert "Lo Pri" not in renderer.text_values


def test_blockplan_theme_swimlane_labels_and_criteria_via_config(tmp_path):
    """Swimlane labels and match criteria set on config (as loaded from a theme) work correctly."""
    output = tmp_path / "blockplan_theme_swimlanes.svg"
    config = _base_config(output)
    # Simulate what ThemeEngine.apply() does: overwrite blockplan_swimlanes entirely.
    set_fields(
        config,
        blockplan_swimlanes=[
            {"name": "Frontend", "match": {"resource_groups": ["frontend", "ui"]}},
            {"name": "Backend", "match": {"resource_groups": ["backend", "api"]}},
            {"name": "DevOps", "match": {"wbs_prefixes": ["3."]}},
        ],
    )
    set_bands(config, primary=[])
    coords = BlockPlanLayout().calculate(config)

    events = [
        {
            "Task_Name": "UI Sprint",
            "Start": "20260110",
            "End": "20260120",
            "Priority": 1,
            "Resource_Group": "frontend",
        },
        {
            "Task_Name": "API Build",
            "Start": "20260110",
            "End": "20260124",
            "Priority": 1,
            "Resource_Group": "api",
        },
        {
            "Task_Name": "Deploy",
            "Start": "20260115",
            "End": "20260115",
            "Priority": 1,
            "Resource_Group": "ops",
            "WBS": "3.1",
        },
    ]

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    assert "Frontend" in renderer.text_values
    assert "Backend" in renderer.text_values
    assert "DevOps" in renderer.text_values
    assert "UI Sprint" in renderer.text_values
    assert "API Build" in renderer.text_values
    assert "Deploy" in renderer.text_values
    # Verify the correct number of swimlane label cells is rendered
    lane_label_texts = [c["text"] for c in renderer.text_calls if c["text"] in {"Frontend", "Backend", "DevOps"}]
    assert len(lane_label_texts) == 3


def test_blockplan_week_band_skips_segments_without_drawn_dates_when_weekdays_only(
    tmp_path,
):
    output = tmp_path / "blockplan_week_segment_skip.svg"
    config = _base_config(output)
    config.weekend_style = 0
    config.userstart = "20260201"  # Sunday (ISO week 5)
    config.userend = "20260203"  # Monday/Tuesday (ISO week 6)
    config.adjustedstart = "20260201"
    config.adjustedend = "20260203"
    set_bands(
        config,
        primary=[
            {
                "label": "Week Number",
                "unit": "week",
                "label_format": "Week {week}",
                "show_every": 1,
            }
        ],
    )
    coords = BlockPlanLayout().calculate(config)

    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    assert "Week 5" not in renderer.text_values
    assert "Week 6" in renderer.text_values


def test_blockplan_countdown_band_calendar_days(tmp_path):
    """Countdown unit labels each visible day with calendar days remaining to target."""
    output = tmp_path / "blockplan_countdown.svg"
    config = _base_config(output)
    config.userstart = "20260202"  # Monday
    config.userend = "20260206"  # Friday
    config.adjustedstart = "20260202"
    config.adjustedend = "20260206"
    config.weekend_style = 0
    set_bands(
        config,
        primary=[
            {
                "label": "Countdown",
                "unit": "countdown",
                "target_date": "2026-02-10",  # 8 cal days from Mon Feb 2
            }
        ],
    )
    coords = BlockPlanLayout().calculate(config)
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    # Mon Feb 2 → 8 calendar days to Feb 10 (exclusive Feb 2, inclusive Feb 10)
    assert "8" in renderer.text_values
    # Fri Feb 6 → 4 calendar days to Feb 10
    assert "4" in renderer.text_values


def test_blockplan_countdown_skip_weekends(tmp_path):
    """skip_weekends=True counts only Mon-Fri days toward the target."""
    output = tmp_path / "blockplan_countdown_wk.svg"
    config = _base_config(output)
    # Mon Feb 2 to Mon Feb 9 (includes Sat Feb 7 / Sun Feb 8, but weekend_style=0 hides them)
    config.userstart = "20260202"
    config.userend = "20260209"
    config.adjustedstart = "20260202"
    config.adjustedend = "20260209"
    config.weekend_style = 0  # only weekdays shown
    set_bands(
        config,
        primary=[
            {
                "label": "WD Countdown",
                "unit": "countdown",
                "target_date": "2026-02-10",  # Tuesday
                "skip_weekends": True,
            }
        ],
    )
    coords = BlockPlanLayout().calculate(config)
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    # Mon Feb 2 → working days to Tue Feb 10:
    # Tue3, Wed4, Thu5, Fri6 (skip Sat7, Sun8), Mon9, Tue10 = 6
    assert "6" in renderer.text_values
    # Mon Feb 9 → 1 working day to Tue Feb 10 (just Feb 10)
    assert "1" in renderer.text_values


def test_blockplan_countdown_skip_nonworkdays(tmp_path):
    """skip_nonworkdays=True excludes holidays from the day count."""
    output = tmp_path / "blockplan_countdown_nwd.svg"
    config = _base_config(output)
    config.userstart = "20260202"  # Monday
    config.userend = "20260204"  # Wednesday
    config.adjustedstart = "20260202"
    config.adjustedend = "20260204"
    config.weekend_style = 0
    set_bands(
        config,
        primary=[
            {
                "label": "Biz Countdown",
                "unit": "countdown",
                "target_date": "2026-02-06",  # Friday
                "skip_nonworkdays": True,
            }
        ],
    )

    class _HolidayDB(_DummyDB):
        def is_nonworkday(self, daykey, country=None):
            return daykey == "20260205"  # Thu Feb 5 is a holiday

    coords = BlockPlanLayout().calculate(config)
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_HolidayDB())

    # Mon Feb 2 → target Fri Feb 6: counting Tue3, Wed4, Thu5(skip), Fri6 = 3
    assert "3" in renderer.text_values
    # Wed Feb 4 → target Fri Feb 6: counting Thu5(skip), Fri6 = 1
    assert "1" in renderer.text_values


def test_blockplan_countup_band_calendar_days(tmp_path):
    """Countup unit labels each visible day with calendar days elapsed since start_date."""
    output = tmp_path / "blockplan_countup.svg"
    config = _base_config(output)
    config.userstart = "20260202"  # Monday
    config.userend = "20260206"  # Friday
    config.adjustedstart = "20260202"
    config.adjustedend = "20260206"
    config.weekend_style = 0
    set_bands(
        config,
        primary=[
            {
                "label": "Countup",
                "unit": "countup",
                "start_date": "2026-01-30",  # Friday before range
            }
        ],
    )
    coords = BlockPlanLayout().calculate(config)
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    # Mon Feb 2 → 3 calendar days after Jan 30 (Jan31, Feb1, Feb2)
    assert "3" in renderer.text_values
    # Fri Feb 6 → 7 calendar days after Jan 30
    assert "7" in renderer.text_values


def test_blockplan_countup_skip_weekends(tmp_path):
    """skip_weekends=True counts only Mon-Fri days elapsed since start_date."""
    output = tmp_path / "blockplan_countup_wk.svg"
    config = _base_config(output)
    config.userstart = "20260202"  # Monday
    config.userend = "20260206"  # Friday
    config.adjustedstart = "20260202"
    config.adjustedend = "20260206"
    config.weekend_style = 0
    set_bands(
        config,
        primary=[
            {
                "label": "WD Countup",
                "unit": "countup",
                "start_date": "2026-01-30",  # Friday
                "skip_weekends": True,
            }
        ],
    )
    coords = BlockPlanLayout().calculate(config)
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    # Jan 30 (Fri) → Mon Feb 2: skipping Sat Jan31, Sun Feb1 → only Mon Feb 2 = 1
    assert "1" in renderer.text_values
    # Jan 30 (Fri) → Fri Feb 6: Mon2, Tue3, Wed4, Thu5, Fri6 = 5
    assert "5" in renderer.text_values


def test_blockplan_countup_skip_nonworkdays(tmp_path):
    """skip_nonworkdays=True excludes holidays from the elapsed day count."""
    output = tmp_path / "blockplan_countup_nwd.svg"
    config = _base_config(output)
    config.userstart = "20260202"  # Monday
    config.userend = "20260204"  # Wednesday
    config.adjustedstart = "20260202"
    config.adjustedend = "20260204"
    config.weekend_style = 0
    set_bands(
        config,
        primary=[
            {
                "label": "Biz Countup",
                "unit": "countup",
                "start_date": "2026-01-30",  # Friday
                "skip_nonworkdays": True,
            }
        ],
    )

    class _HolidayDB(_DummyDB):
        def is_nonworkday(self, daykey, country=None):
            return daykey == "20260201"  # Sun Feb 1 is marked nonworkday

    coords = BlockPlanLayout().calculate(config)
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_HolidayDB())

    # Jan 30 → Mon Feb 2: Jan31, Feb1(skip), Feb2 = 2
    assert "2" in renderer.text_values
    # Jan 30 → Wed Feb 4: Jan31, Feb1(skip), Feb2, Feb3, Feb4 = 4
    assert "4" in renderer.text_values


# ── Holiday band ──────────────────────────────────────────────────────────
#
# `unit: holiday` draws the flag carried by each holiday row, so a country is
# added by loading its holidays rather than by editing a theme. The blockplan
# shares the computation with the gantt (shared/holiday_band.py); these tests
# cover the blockplan's own band row, which is what the theme reaches.


class _BlockPlanFlagDB(_DummyDB):
    """A DummyDB that also answers holiday lookups and serves flag icons."""

    def __init__(self, rows: dict[str, list[dict]] | None = None):
        self.rows = rows or {}

    def get_holidays_for_date(self, daykey, country=None):
        return self.rows.get(daykey, [])

    def get_icon_svg_map(self):
        return {
            "us": '<svg viewBox="0 0 24 24"><path d="M0 0h24v24H0z"/></svg>',
            "ua": '<svg viewBox="0 0 24 24"><path d="M0 0h24v24H0z"/></svg>',
        }


def _holiday_row(icon, name, nonworkday=1, country="US"):
    return {
        "icon": icon,
        "displayname": name,
        "nonworkday": nonworkday,
        "country": country,
    }


def _render_with_holiday_band(tmp_path, db, **band_overrides):
    config = _base_config(tmp_path / "blockplan_holiday.svg")
    config.adjustedstart, config.adjustedend = "20260202", "20260227"
    band = {"label": "Holidays", "unit": "holiday", "holidays": {"nonworkdays_only": False}}
    band.update(band_overrides)
    set_bands(config, primary=[band])
    coords = BlockPlanLayout().calculate(config)
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, [], db)
    return renderer


def test_blockplan_holiday_band_draws_the_holidays_own_flag(tmp_path):
    db = _BlockPlanFlagDB({"20260216": [_holiday_row("us", "Presidents Day")]})
    renderer = _render_with_holiday_band(tmp_path, db)

    assert [c["icon_name"] for c in renderer.icon_calls] == ["us"]
    # No color is forced onto a flag — recoloring makes countries identical.
    assert renderer.icon_calls[0].get("color") is None


def test_blockplan_holiday_band_labels_its_heading(tmp_path):
    db = _BlockPlanFlagDB()
    renderer = _render_with_holiday_band(tmp_path, db)
    assert "Holidays" in renderer.text_values


def test_blockplan_holiday_band_draws_two_countries_side_by_side(tmp_path):
    db = _BlockPlanFlagDB(
        {
            "20260216": [
                _holiday_row("us", "US Day"),
                _holiday_row("ua", "UA Day", country="UA"),
            ]
        }
    )
    renderer = _render_with_holiday_band(tmp_path, db)

    assert sorted(c["icon_name"] for c in renderer.icon_calls) == ["ua", "us"]
    assert len({round(c["x"], 3) for c in renderer.icon_calls}) == 2


def test_blockplan_holiday_band_is_empty_on_an_ordinary_day(tmp_path):
    renderer = _render_with_holiday_band(tmp_path, _BlockPlanFlagDB())
    assert renderer.icon_calls == []


def test_blockplan_holiday_band_can_hide_observances(tmp_path):
    """nonworkdays_only narrows the band to days that close the office."""
    db = _BlockPlanFlagDB({"20260202": [_holiday_row("us", "Groundhog Day", nonworkday=0)]})
    assert _render_with_holiday_band(tmp_path, db).icon_calls
    shown = _render_with_holiday_band(tmp_path, db, holidays={"nonworkdays_only": True})
    assert shown.icon_calls == []


# ── Band heading alignment ────────────────────────────────────────────────
#
# Every row's heading shares one column, so `timescale.heading_align` moves
# all of them, glyph rows (`icon` / `holiday`) included.


def _heading_call(renderer, label):
    return next(c for c in renderer.text_calls if c["text"] == label)


@pytest.mark.parametrize(
    "align, anchor",
    [("start", "start"), ("middle", "middle"), ("end", "end")],
)
def test_blockplan_every_heading_follows_the_timescale_alignment(tmp_path, align, anchor):
    config = _base_config(tmp_path / f"blockplan_align_{align}.svg")
    config.adjustedstart, config.adjustedend = "20260202", "20260227"
    update_theme(config, timescale={"heading_align": align})
    set_bands(
        config,
        primary=[
            {"label": "Month", "unit": "month", "date_format": "MMM"},
            {"label": "Holidays", "unit": "holiday"},
        ],
    )
    coords = BlockPlanLayout().calculate(config)
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, [], _BlockPlanFlagDB())

    holidays = _heading_call(renderer, "Holidays")
    month = _heading_call(renderer, "Month")
    assert holidays["anchor"] == anchor
    # The two headings share a column, so they share an x as well as an anchor.
    assert holidays["x"] == pytest.approx(month["x"])


def _lane_of_bars(tmp_path, count=3, *, height=1224.0, row_gap=None, bar_rows=1, include_notes=False):
    """Render *count* overlapping durations (a row each) in one lane; returns the renderer, config and bars."""
    config = _base_config(tmp_path / "blockplan_rows.svg")
    config.pageY = height
    config.include_notes = include_notes
    set_fields(config, blockplan_swimlanes=[{"name": "Engineering", "match": {"resource_groups": ["dev"]}}])
    set_fields(config, blockplan_lane_split_ratio=0.0)
    set_fields(config, blockplan_duration_row_gap=row_gap)
    update_theme(config, blockplan={"bar_rows": bar_rows})
    coords = BlockPlanLayout().calculate(config)
    events = [
        {
            "Task_Name": f"Bar {i}",
            "Start": "20260106",
            "End": "20260320",
            "Priority": 1,
            "Resource_Group": "dev",
            "Notes": f"Note {i}",
            "Number_Icon": "darksquare-01",
        }
        for i in range(count)
    ]
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=events, db=_DummyDB())
    bars = sorted((c for c in renderer.rect_calls if c.get("css_class") == "ec-duration-bar"), key=lambda c: c["y"])
    return renderer, config, bars


def _bar_heights(config, rows):
    from renderers.duration_bar import bar_appearance
    from shared.duration_bar import bar_height

    return bar_height(rows, bar_appearance(config, None, "white").style)


def _kinds(renderer):
    return [e.kind for e in renderer.details_record.exceptions]


@pytest.mark.parametrize("rows", [1, 2])
def test_blockplan_bar_height_comes_from_its_text_and_row_count(tmp_path, rows):
    renderer, config, bars = _lane_of_bars(tmp_path, bar_rows=rows)
    assert [b["h"] for b in bars] == pytest.approx([_bar_heights(config, rows)] * 3)
    assert ("Note 0" in renderer.text_values) == (rows == 2)


def test_blockplan_notes_follow_bar_rows_not_include_notes(tmp_path):
    renderer, _config, _bars = _lane_of_bars(tmp_path, bar_rows=1, include_notes=True)
    assert "Note 0" not in renderer.text_values


def test_blockplan_row_gap_keeps_at_least_that_space_between_bars(tmp_path):
    _renderer, config, bars = _lane_of_bars(tmp_path, 30, row_gap=6.0)
    assert len(bars) > 3
    for upper, lower in pairwise(bars):
        assert lower["y"] - (upper["y"] + upper["h"]) >= 6.0 - 1e-6
    assert all(b["h"] == pytest.approx(_bar_heights(config, 1)) for b in bars)


def test_blockplan_two_row_bars_fall_back_to_one_when_rows_are_short(tmp_path):
    # Enough bars that a row holds one line of text but not two.
    renderer, config, bars = _lane_of_bars(tmp_path, 60, bar_rows=2)
    assert len(bars) == 60
    assert all(b["h"] == pytest.approx(_bar_heights(config, 1)) for b in bars)
    assert _kinds(renderer).count("row_fallback") == 60


def test_blockplan_reports_bars_its_lane_has_no_height_for(tmp_path):
    renderer, config, bars = _lane_of_bars(tmp_path, 40, height=300.0)
    assert 0 < len(bars) < 40
    assert all(b["h"] == pytest.approx(_bar_heights(config, 1)) for b in bars)
    for upper, lower in pairwise(bars):
        assert upper["y"] + upper["h"] <= lower["y"] + 1e-6
    assert _kinds(renderer).count("bar_no_room") == 40 - len(bars)
    assert len(renderer.details_record.events) == 40


def test_blockplan_short_bars_reserve_room_for_the_icon_reaching_past_them(tmp_path):
    """Back-to-back one-day-wide bars narrower than the icon go on separate rows."""
    config = _base_config(tmp_path / "blockplan_overhang.svg")
    config.adjustedstart, config.adjustedend = "20260101", "20261231"
    set_fields(config, blockplan_swimlanes=[{"name": "Engineering", "match": {"resource_groups": ["dev"]}}])
    coords = BlockPlanLayout().calculate(config)
    events = [
        {"Task_Name": name, "Start": start, "End": end, "Resource_Group": "dev", "Number_Icon": number}
        for name, start, end, number in (
            ("First", "20260105", "20260106", "darksquare-01"),
            ("Second", "20260107", "20260108", "darksquare-01"),
        )
    ]
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events, _DummyDB())

    first, second = [c for c in renderer.rect_calls if c.get("css_class") == "ec-duration-bar"]
    assert first["w"] < config.theme_v3.durations.icon_size
    assert first["y"] != second["y"]
    assert {"icon_overhang", "number_substituted", "number_repeated"} <= set(_kinds(renderer))


def _heading_cells(tmp_path, band_ratio):
    """Render with one top band and one lane; return (band heading rect, lane heading rect, area)."""
    config = _base_config(tmp_path / "blockplan_band_label_col.svg")
    set_fields(config, blockplan_swimlanes=[{"name": "Engineering", "match": {"resource_groups": ["dev"]}}])
    set_bands(config, primary=[{"label": "Month", "unit": "month"}])
    set_fields(config, blockplan_label_column_ratio=0.3)
    set_fields(config, blockplan_band_label_column_ratio=band_ratio)
    coords = BlockPlanLayout().calculate(config)
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())
    band_cell, lane_cell = (c for c in renderer.rect_calls if c.get("css_class") == "ec-heading-cell")
    return band_cell, lane_cell, coords["BlockPlanArea"]


def test_blockplan_band_label_column_ratio_sizes_band_cells_separately(tmp_path):
    band_cell, lane_cell, (area_x, _y, area_w, _h) = _heading_cells(tmp_path, band_ratio=0.15)
    assert lane_cell["x"] == pytest.approx(area_x)
    # Both widths clear the 80pt minimum on this 792pt-wide page.
    assert lane_cell["w"] == pytest.approx(area_w * 0.3)
    assert band_cell["w"] == pytest.approx(area_w * 0.15)
    # Both columns end where the shared timeline starts.
    assert band_cell["x"] + band_cell["w"] == pytest.approx(lane_cell["x"] + lane_cell["w"])


def test_blockplan_band_label_column_ratio_unset_matches_lane_column(tmp_path):
    band_cell, lane_cell, _area = _heading_cells(tmp_path, band_ratio=None)
    assert (band_cell["x"], band_cell["w"]) == pytest.approx((lane_cell["x"], lane_cell["w"]))


def test_blockplan_row_vfill_shades_the_columns_behind_the_lanes(tmp_path):
    config = _base_config(tmp_path / "blockplan_vfill.svg")
    config.userstart = config.adjustedstart = "20260202"
    config.userend = config.adjustedend = "20260227"
    set_bands(
        config,
        primary=[
            {"label": "Month", "unit": "month", "date_format": "MMM", "vfill": {"fill": "gold", "fill_opacity": 0.2}}
        ],
    )
    coords = BlockPlanLayout().calculate(config)
    renderer = _CaptureBlockPlanRenderer()
    renderer.render(config, coords, events=[], db=_DummyDB())

    fills = [kw for kw in renderer.rect_calls if kw.get("css_class") == "ec-vline-fill"]
    assert len(fills) == 1  # February only
    assert fills[0]["fill"] == "gold" and fills[0]["fill_opacity"] == 0.2
    heading = next(kw for kw in renderer.rect_calls if kw.get("css_class") == "ec-heading-cell")
    bands_bottom = heading["y"] + heading["h"]
    assert fills[0]["y"] == pytest.approx(bands_bottom)  # starts under the rows, runs down the lanes
