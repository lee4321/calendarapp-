"""Shared drawing of the standard duration bar, and the theme keys behind it."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import drawsvg
import pytest
from band_helpers import update_theme

from config.config import ICON_SETS, CalendarConfig
from config.role_styles import role_text
from config.theme_loader import ThemeError, load_theme
from config.theme_schema import TextRoles
from renderers import details_record as dr
from renderers.duration_bar import (
    bar_appearance,
    bar_content,
    bar_exceptions,
    bar_rows,
    draw_duration_bar,
    plan_bar,
    zone_widths,
)
from renderers.svg_base import BaseSVGRenderer
from shared.color_utils import color_to_rgb
from shared.data_models import Event
from shared.duration_bar import Level, Zone
from shared.rule_engine import StyleEngine, StyleResult, TextStyle

_ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="M0 0h24v24H0z"/></svg>'
_ICONS = ("flame", "darksquare-04", "arrow-left", "arrow-right", "arrow-up", "arrow-down")


class _Recorder(BaseSVGRenderer):
    """Records what a bar draws, then draws it."""

    def __init__(self, config: CalendarConfig) -> None:
        super().__init__()
        self._config = config
        self._drawing = drawsvg.Drawing(800, 800)
        self._icon_svg_map = dict.fromkeys(_ICONS, _ICON)
        self.texts: list[dict] = []
        self.rects: list[dict] = []
        self.icons: list[dict] = []

    def _render_content(self, config, coordinates, events, db):
        raise NotImplementedError

    def _draw_text(self, x, y, text, font_name, font_size, **kwargs):
        self.texts.append({"x": x, "y": y, "text": text, "size": font_size, **kwargs})
        super()._draw_text(x, y, text, font_name, font_size, **kwargs)

    def _draw_rect(self, x, y, w, h, **kwargs):
        self.rects.append({"x": x, "y": y, "w": w, "h": h, **kwargs})
        super()._draw_rect(x, y, w, h, **kwargs)

    def _draw_icon_svg(self, icon_name, x, baseline_y, size, **kwargs):
        self.icons.append({"name": icon_name, "x": x, "cy": baseline_y - 0.3 * size, "size": size, **kwargs})
        return super()._draw_icon_svg(icon_name, x, baseline_y, size, **kwargs)

    def text(self, value: str) -> dict:
        (found,) = [t for t in self.texts if t["text"] == value]
        return found

    def icon(self, name: str) -> dict:
        (found,) = [i for i in self.icons if i["name"] == name]
        return found


def _config(**sections) -> CalendarConfig:
    config = CalendarConfig()
    sections.setdefault("durations", {}).setdefault("dates", {"show_start": True, "show_end": True, "format": "MM/DD"})
    update_theme(config, **sections)
    return config


def _event(**kw) -> Event:
    kw.setdefault("task_name", "Task Name")
    kw.setdefault("notes", "Some notes")
    kw.setdefault("wbs", "1.2")
    kw.setdefault("icon", "flame")
    return Event(start="20260701", end="20261031", **kw)


def _draw(config, *, w=300.0, h=30.0, rows=2, orientation="horizontal", rule=None, event=None, **content_kw):
    event = event or _event()
    renderer = _Recorder(config)
    appearance = bar_appearance(config, rule, "lightsteelblue")
    content = bar_content(config, event, continues_before=True, continues_after=True, **content_kw)
    length = h if orientation == "vertical" else w
    plan = plan_bar(config, content, appearance, length, rows, orientation=orientation)
    draw_duration_bar(renderer, config, plan, appearance, 10.0, 20.0, w, h, event=event)
    return renderer, plan, content, appearance


# ── Geometry ──────────────────────────────────────────────────────────────


def test_horizontal_two_row_bar_places_rows_and_ends():
    renderer, plan, _content, _look = _draw(_config())
    assert plan.level is Level.FULL
    (box,) = [r for r in renderer.rects if r.get("css_class") == "ec-duration-bar"]
    assert (box["x"], box["y"], box["w"], box["h"]) == (10.0, 20.0, 300.0, 30.0)

    name, notes = renderer.text("Task Name"), renderer.text("Some notes")
    assert name["y"] < notes["y"]
    assert name["x"] == pytest.approx(notes["x"])
    start, end = renderer.text("07/01"), renderer.text("10/31")
    assert start["x"] < renderer.icon("flame")["x"] < name["x"] < renderer.text("1.2")["x"] < end["x"]
    assert start["y"] == pytest.approx(end["y"])
    before, after = renderer.icon("arrow-left"), renderer.icon("arrow-right")
    assert before["cy"] < 35.0 < start["y"]
    assert before["cy"] == pytest.approx(after["cy"])
    assert renderer.icon("flame")["cy"] == pytest.approx(35.0)
    assert 10.0 < before["x"] < after["x"] < 310.0


def test_every_item_is_drawn_centred_on_its_planned_ink():
    renderer, _plan, _content, _look = _draw(_config(), w=300)
    assert all(t["anchor"] == "middle" for t in renderer.texts)
    assert all(i["anchor"] == "middle" for i in renderer.icons)
    # The end date and after arrow hang from the bar's far end, inside its padding.
    end = renderer.text("10/31")
    assert end["x"] < 308.0 < end["x"] + 20.0


def test_vertical_bar_runs_top_to_bottom_with_the_name_on_the_left():
    renderer, plan, _content, _look = _draw(_config(), w=30.0, h=300.0, orientation="vertical")
    assert plan.length == 300.0
    name, notes = renderer.text("Task Name"), renderer.text("Some notes")
    assert name["x"] < notes["x"]
    start, end = renderer.text("07/01"), renderer.text("10/31")
    assert start["y"] < name["y"] < end["y"]
    # Top to bottom: arrow, start date, WBS, name, icon, end date, arrow.
    along = [
        renderer.icon("arrow-up")["cy"],
        renderer.text("1.2")["y"],
        name["y"],
        renderer.icon("flame")["cy"],
        renderer.icon("arrow-down")["cy"],
    ]
    assert along == sorted(along)
    assert start["y"] < renderer.text("1.2")["y"]
    assert renderer.icon("flame")["cy"] < end["y"]
    assert not [i for i in renderer.icons if i["name"] in ("arrow-left", "arrow-right")]


def test_vertical_text_and_icons_turn_but_arrows_do_not():
    renderer, _plan, _content, _look = _draw(_config(), w=30.0, h=300.0, orientation="vertical")
    assert all(t["transform"].startswith("rotate(-90 ") for t in renderer.texts)
    assert renderer.icon("flame")["transform"].startswith("rotate(-90 ")
    assert renderer.icon("arrow-up")["transform"] is None


def test_squeeze_runs_along_the_bar_in_both_orientations():
    config = _config()
    for orientation, w, h, arrow_scale in (
        ("horizontal", 90.0, 30.0, "{s} 1.000000"),
        ("vertical", 30.0, 90.0, "1.000000 {s}"),
    ):
        renderer, plan, _content, _look = _draw(config, w=w, h=h, orientation=orientation)
        assert plan.squeeze < 1.0
        for item in renderer.texts:
            assert f"scale({plan.squeeze:.6f} 1.000000)" in item["transform"]
        arrows = [i for i in renderer.icons if i["name"].startswith("arrow")]
        assert arrows
        for arrow in arrows:
            assert f"scale({arrow_scale.format(s=f'{plan.squeeze:.6f}')})" in arrow["transform"]


def test_one_row_bar_centres_everything_across():
    renderer, _plan, _content, _look = _draw(_config(), h=12.0, rows=1)
    # Texts of one size share a baseline.
    assert renderer.text("07/01")["y"] == pytest.approx(renderer.text("1.2")["y"])
    assert "Some notes" not in [t["text"] for t in renderer.texts]
    assert {round(i["cy"], 6) for i in renderer.icons} == {26.0}
    assert all(i["size"] <= 12.0 for i in renderer.icons)


def test_the_drawn_svg_is_well_formed():
    renderer, _plan, _content, _look = _draw(_config(), w=200.0)
    markup = renderer.drawing.as_svg()
    assert ET.fromstring(markup).tag.endswith("svg")
    for css_class in ("ec-duration-bar", "ec-event-name", "ec-event-notes", "ec-duration-date", "ec-duration-wbs"):
        assert css_class in markup


# ── Content and appearance from the theme ─────────────────────────────────


def test_content_carries_both_date_forms():
    content = bar_content(_config(), _event())
    assert (content.start_date, content.start_date_compact) == ("07/01", "7/1")


def test_theme_switches_empty_their_zones():
    config = _config(
        durations={"show_icons": False, "dates": {"show_start": False, "show_end": True}},
        continuation={"show": False},
    )
    content = bar_content(config, _event(), continues_before=True, continues_after=True, number_icon="darksquare-04")
    assert (content.start_date, content.icon, content.number_icon) == ("", "", "darksquare-04")
    assert content.end_date
    assert not content.continues_before
    assert not content.continues_after


def test_each_text_zone_takes_its_colour_from_its_text_role():
    config = _config(
        text={
            "event_name": {"color": "gold"},
            "event_notes": {"color": "silver"},
            "duration_wbs": {"color": "plum"},
            "duration_date": {"color": "tomato"},
        }
    )
    inks = bar_appearance(config, None, "navy").inks
    zones = (Zone.NAME, Zone.NOTES, Zone.WBS, Zone.START_DATE, Zone.END_DATE)
    assert [inks[z].color for z in zones] == ["gold", "silver", "plum", "tomato", "tomato"]


def test_duration_colour_keys_override_the_name_and_date_roles_only():
    config = _config(
        text={"event_notes": {"color": "silver"}},
        durations={"name_color": "gold", "dates": {"color": "tomato"}},
    )
    inks = bar_appearance(config, None, "navy").inks
    assert (inks[Zone.NAME].color, inks[Zone.END_DATE].color) == ("gold", "tomato")
    assert inks[Zone.NOTES].color == "silver"


@pytest.mark.parametrize(("fill", "ink"), [("#14301f", "white"), ("seagreen", "black"), ("lightyellow", "black")])
def test_auto_text_takes_whichever_of_black_or_white_reads_on_the_bar(fill, ink):
    config = _config(
        boxes={"duration": {"fill_opacity": 1.0}},
        text={name: {"color": "auto"} for name in ("event_name", "event_notes", "duration_date", "duration_wbs")},
    )
    inks = bar_appearance(config, None, fill).inks
    assert {inks[z].color for z in inks} == {ink}


def test_auto_works_through_the_duration_colour_keys_and_style_rules():
    config = _config(durations={"name_color": "auto"}, boxes={"duration": {"fill_opacity": 1.0}})
    assert bar_appearance(config, None, "black").inks[Zone.NAME].color == "white"
    rule = StyleResult(text={"duration_wbs": TextStyle(font_color="auto")}, fill_color="black", fill_opacity=1.0)
    assert bar_appearance(config, rule, "white").inks[Zone.WBS].color == "white"


def test_off_the_bar_an_auto_role_keeps_its_built_in_colour():
    config = _config(text={"event_notes": {"color": "auto"}})
    assert role_text(config, "event_notes").color == TextRoles().event_notes.color
    renderer = _Recorder(config)
    renderer._populate_tokens(config)
    assert config.get_text_style("ec-event-notes").color == TextRoles().event_notes.color


def test_a_stray_auto_off_a_bar_draws_black():
    renderer = _Recorder(_config())
    renderer._draw_text(10, 10, "Day event", "Roboto-Regular", 8, fill="auto")
    assert "auto" not in renderer.drawing.as_svg()


@pytest.mark.parametrize(
    "sections",
    [
        {"text": {"heading": {"color": "auto"}}},
        {"style_rules": [{"name": "r", "apply_to": "text:day_number", "select": {}, "style": {"color": "auto"}}]},
    ],
)
def test_auto_is_refused_for_text_that_is_never_on_a_bar(sections):
    with pytest.raises(ThemeError, match="auto"):
        load_theme(_theme(**sections))


def test_the_default_theme_makes_bar_text_auto_without_resizing_it():
    text = load_theme("default").text
    for name in ("event_name", "event_notes", "duration_date", "duration_wbs"):
        role, built_in = getattr(text, name), getattr(TextRoles(), name)
        assert (role.color, role.size, role.opacity) == ("auto", built_in.size, built_in.opacity)


def test_the_default_theme_shows_both_bar_dates():
    dates = load_theme("default").durations.dates
    assert (dates.show_start, dates.show_end) == (True, True)


def test_style_rules_colour_the_bar_and_its_text():
    config = _config(
        style_rules=[
            {
                "name": "team",
                "apply_to": "box:duration",
                "select": {"resource_group": "dev"},
                "style": {"fill": "navy"},
            },
            {
                "name": "wbs ink",
                "apply_to": "text:duration_wbs",
                "select": {"resource_group": "dev"},
                "style": {"color": "gold"},
            },
        ]
    )
    from config.role_styles import style_rules

    rule = StyleEngine(style_rules(config.theme_v3)).evaluate_event(_event(resource_group="dev"))
    appearance = bar_appearance(config, rule, "lightsteelblue")
    assert appearance.box["fill"] == "navy"
    assert appearance.inks[Zone.NAME].color == config.theme_v3.text.event_name.color
    assert appearance.inks[Zone.WBS].color == "gold"


def test_an_arrow_matching_its_bar_is_recoloured():
    assert bar_appearance(_config(), StyleResult(fill_color="black", fill_opacity=1.0), "x").arrow_color == "white"


@pytest.mark.parametrize(("fill", "expected"), [("#1f3a5f", "white"), ("lightsteelblue", "navy")])
def test_a_hard_to_see_icon_is_recoloured(fill, expected):
    config = _config(boxes={"duration": {"fill_opacity": 1.0}}, icons={"duration": {"color": "navy"}})
    assert bar_appearance(config, None, fill).icon_color == expected


def test_black_arrows_on_a_dark_bar_turn_white():
    config = _config(boxes={"duration": {"fill_opacity": 1.0}}, continuation={"icon_color": "black"})
    assert bar_appearance(config, None, "#1f3a5f").arrow_color == "white"


def test_a_style_rules_icon_colour_is_taken_as_given():
    assert bar_appearance(_config(), StyleResult(icon_color="navy", fill_color="navy"), "x").icon_color == "navy"


def test_nothing_is_drawn_behind_the_icon_but_the_bar():
    config = _config(boxes={"duration": {"stroke": "black", "stroke_width": 1.0}})
    renderer, _plan, _content, _look = _draw(config, w=90.0)
    assert [r.get("css_class") for r in renderer.rects] == ["ec-duration-bar"]
    assert renderer.drawing.as_svg().count("<rect") == 1


@pytest.mark.parametrize("name", ["seagreen", "lightskyblue", "rebeccapurple", "GoldenRod", "#abc"])
def test_any_css_colour_can_be_judged_for_contrast(name):
    assert color_to_rgb(name) is not None


@pytest.mark.parametrize("name", [None, "", "none", "transparent", "no-such-colour"])
def test_colours_that_paint_nothing_known_are_unjudged(name):
    assert color_to_rgb(name) is None


def test_a_dark_named_fill_recolours_marks_that_would_vanish():
    config = _config(boxes={"duration": {"fill_opacity": 1.0}}, continuation={"icon_color": "navy"})
    assert bar_appearance(config, None, "darkslategray").arrow_color == "white"


def test_notes_use_their_own_text_role():
    config = _config(text={"event_notes": {"size": 7}, "duration_wbs": {"size": 7.5}})
    appearance = bar_appearance(config, None, "white")
    assert appearance.inks[Zone.NOTES].size == 7.0
    assert appearance.style.wbs_size == 7.5


def test_bar_rows_follows_the_view_then_the_shared_key():
    config = _config(durations={"bar_rows": 2}, blockplan={"bar_rows": 1})
    assert bar_rows(config, "timeline") == 2
    assert bar_rows(config, "blockplan") == 1
    assert bar_rows(_config(), "weekly") == 1


def test_zone_widths_come_from_the_theme():
    config = _config(durations={"zone_widths": {"start_date": 0.12}})
    assert zone_widths(config).start_date == 0.12
    assert zone_widths(config).icon == 0.05


# ── Details entries ───────────────────────────────────────────────────────


def _exceptions(w: float, rows: int = 2, requested: int = 2) -> dict[str, str]:
    _renderer, plan, content, _look = _draw(_config(), w=w, rows=rows, number_icon="darksquare-04")
    return dict(bar_exceptions(plan, content, requested))


def test_a_bar_that_shows_everything_or_only_squeezes_reports_nothing():
    assert _exceptions(300) == {}
    _renderer, plan, content, _look = _draw(_config(), w=100)
    assert plan.level is Level.SQUEEZED
    assert bar_exceptions(plan, content, 2) == []


def test_dropped_content_is_reported_by_kind():
    narrow = _exceptions(40)
    assert narrow[dr.KIND_DATE_OMITTED] == "start date, end date left off its bar"
    assert "name" in narrow[dr.KIND_CONTENT_DROPPED]
    assert narrow[dr.KIND_NUMBER_SUBSTITUTED].startswith("darksquare-04")


def test_notes_dropped_to_keep_the_name_are_reported_as_such():
    event = _event(notes="A very long description that cannot be cut to 40% of its width and still fit")
    _renderer, plan, content, _look = _draw(_config(), w=110, event=event)
    assert plan.notes_yielded
    details = [detail for kind, detail in bar_exceptions(plan, content, 2) if kind == dr.KIND_CONTENT_DROPPED]
    assert details[0] == "notes left off to keep the name"
    assert all("notes" not in detail for detail in details[1:])


def test_row_fallback_overhang_and_empty_bars_are_reported():
    assert dr.KIND_ROW_FALLBACK in _exceptions(300, rows=1, requested=2)
    assert dr.KIND_ROW_FALLBACK not in _exceptions(300, rows=1, requested=1)
    assert dr.KIND_ICON_OVERHANG in _exceptions(4)
    _renderer, plan, content, _look = _draw(_config(), w=3, event=_event(icon=""))
    assert [kind for kind, _ in bar_exceptions(plan, content, 2)] == [dr.KIND_BAR_NO_FIT]


# ── Theme checks ──────────────────────────────────────────────────────────


def _theme(**sections) -> dict:
    return {"theme": {"name": "t", "version": "3.0"}, **sections}


@pytest.mark.parametrize(
    ("sections", "where"),
    [
        ({"text": {"event_name": {"size": 6}}}, "text.event_name.size"),
        ({"text": {"duration_wbs": {"size_by_paper": {"letter": 5}}}}, "text.duration_wbs.size_by_paper.letter"),
        ({"durations": {"dates": {"font_size": 6.5}}}, "durations.dates.font_size"),
        (
            {"style_rules": [{"name": "r", "apply_to": "text:event_notes", "select": {}, "style": {"size": 4}}]},
            "style_rules[0].style.size",
        ),
    ],
)
def test_bar_text_below_seven_points_is_rejected(sections, where):
    with pytest.raises(ThemeError, match=re.escape(where)):
        load_theme(_theme(**sections))


def test_text_that_is_not_on_bars_may_be_small():
    load_theme(_theme(text={"caption": {"size": 5}}))


@pytest.mark.parametrize("icon_set", sorted(ICON_SETS))
def test_every_number_icon_set_loads(icon_set):
    load_theme(_theme(durations={"number_duration_icons": icon_set}))


def test_gantt_has_no_bar_rows_since_it_draws_its_own_bars():
    with pytest.raises(ThemeError, match=re.escape("gantt.bar_rows")):
        load_theme(_theme(gantt={"bar_rows": 2}))


@pytest.mark.parametrize(
    "sections",
    [
        {"durations": {"bar_rows": 3}},
        {"blockplan": {"bar_rows": 0}},
        {"durations": {"zone_widths": {"icon": -0.1}}},
        {"durations": {"zone_widths": {"icon": 0.9, "wbs": 0.2}}},
    ],
)
def test_bad_row_counts_and_zone_widths_are_rejected(sections):
    with pytest.raises(ThemeError):
        load_theme(_theme(**sections))
