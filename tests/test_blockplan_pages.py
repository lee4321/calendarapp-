"""Blockplan pages: ``blockplan.max_lanes`` splits the lanes; ``[page] of [pages]`` numbers them."""

from __future__ import annotations

from pathlib import Path

import pytest
from band_helpers import set_bands, set_fields, update_theme
from test_blockplan import _CaptureBlockPlanRenderer, _DummyDB
from test_gantt_marks import _CaptureRenderer as _CaptureGanttRenderer
from test_gantt_marks import _DummyDB as _GanttDB
from test_gantt_marks import task

from cli.config_assembly import replace_template_vars
from config.config import create_calendar_config, setfontsizes
from config.theme_loader import ThemeError, load_theme
from visualizers.base import VisualizationResult
from visualizers.blockplan.layout import BlockPlanLayout
from visualizers.blockplan.renderer import lane_pages
from visualizers.gantt.layout import GanttLayout

GROUPS = ["a", "b", "c", "d", "e"]


class _PagedRenderer(_CaptureBlockPlanRenderer):
    """Keeps what each page drew apart: ``pages[n - 1]`` holds page n's calls."""

    def __init__(self):
        super().__init__()
        self.pages: list[dict[str, list]] = [{"texts": [], "rects": [], "lines": []}]

    def _begin_continuation_page(self, config, coordinates, page_number):
        self.pages.append({"texts": [], "rects": [], "lines": []})
        super()._begin_continuation_page(config, coordinates, page_number)

    def _draw_text(self, x, y, text, font_name, font_size, **kwargs):
        super()._draw_text(x, y, text, font_name, font_size, **kwargs)
        self.pages[-1]["texts"].append({"x": x, "y": y, "text": str(text), **kwargs})

    def _draw_rect(self, x, y, w, h, **kwargs):
        super()._draw_rect(x, y, w, h, **kwargs)
        self.pages[-1]["rects"].append({"x": x, "y": y, "w": w, "h": h, **kwargs})

    def _draw_line(self, x1, y1, x2, y2, **kwargs):
        super()._draw_line(x1, y1, x2, y2, **kwargs)
        self.pages[-1]["lines"].append({"x1": x1, "y1": y1, "x2": x2, "y2": y2, **kwargs})

    def lane_rects(self, page: int) -> list[dict]:
        """Page *page*'s lane timeline rects: the full-width band cells."""
        rects = [r for r in self.pages[page - 1]["rects"] if r.get("css_class") == "ec-band-cell"]
        widest = max(r["w"] for r in rects)
        return [r for r in rects if r["w"] == widest]


def _config(output: Path, *, max_lanes: int = 2, groups=GROUPS, **fields):
    config = create_calendar_config()
    config.pageX, config.pageY = 792.0, 612.0
    config = setfontsizes(config)
    config.adjustedstart, config.adjustedend = "20260105", "20260327"
    config.outputfile = str(output)
    config.include_header = True
    config.include_footer = True
    update_theme(config, today={"show": False})
    update_theme(
        config,
        blockplan={
            "max_lanes": max_lanes,
            "show_unmatched_lane": False,
            "swimlanes": [{"name": f"Lane {g}", "match": {"resource_groups": [g]}} for g in groups],
        },
    )
    set_bands(config, primary=[{"unit": "date", "label": "Date"}], secondary=[{"unit": "month", "label": "Month"}])
    set_fields(config, **fields)
    return config


def _events(groups=GROUPS) -> list[dict]:
    return [{"Task_Name": f"Work {g}", "Start": "20260112", "End": "20260130", "Resource_Group": g} for g in groups]


def _render(tmp_path, *, events=None, footer: str = "", **kwargs) -> tuple[_PagedRenderer, VisualizationResult]:
    config = _config(tmp_path / "plan.svg", **kwargs)
    config.footer_right_text = footer
    renderer = _PagedRenderer()
    result = renderer.render(
        config, BlockPlanLayout().calculate(config), _events() if events is None else events, _DummyDB()
    )
    return renderer, result


# ── Planning ──────────────────────────────────────────────────────────────


def _lanes_for(count: int, max_lanes: int) -> list[list]:
    config = create_calendar_config()
    update_theme(config, blockplan={"max_lanes": max_lanes})
    return lane_pages([{"name": str(n)} for n in range(count)], config)


def test_lanes_split_into_pages_of_max_lanes():
    assert [len(page) for page in _lanes_for(19, 8)] == [8, 8, 3]


@pytest.mark.parametrize(("count", "max_lanes"), [(19, 0), (19, 19), (19, 30), (0, 4)])
def test_no_limit_or_enough_room_is_one_page(count, max_lanes):
    pages = _lanes_for(count, max_lanes)
    assert len(pages) == 1
    assert len(pages[0]) == count


def test_a_negative_max_lanes_is_rejected():
    with pytest.raises(ThemeError, match="max_lanes"):
        load_theme({"theme": {"name": "t", "version": "3.0"}, "blockplan": {"max_lanes": -1}})


# ── Rendering ─────────────────────────────────────────────────────────────


def test_extra_lanes_continue_on_numbered_pages(tmp_path):
    renderer, result = _render(tmp_path)

    assert result.page_count == 3
    assert [p.name for p in sorted(tmp_path.glob("plan*.svg"))] == ["plan.svg", "plan_p2.svg", "plan_p3.svg"]
    labels = [[t["text"] for t in page["texts"] if t["text"].startswith("Lane ")] for page in renderer.pages]
    assert labels == [["Lane a", "Lane b"], ["Lane c", "Lane d"], ["Lane e"]]
    for page, groups in zip(renderer.pages, (["a", "b"], ["c", "d"], ["e"]), strict=True):
        assert {t["text"] for t in page["texts"] if t["text"].startswith("Work ")} == {f"Work {g}" for g in groups}


def test_a_theme_without_max_lanes_stays_one_page(tmp_path):
    _renderer, result = _render(tmp_path, max_lanes=0)

    assert result.page_count == 1
    assert not (tmp_path / "plan_p2.svg").exists()


def test_every_page_has_the_same_timescale(tmp_path):
    renderer, _result = _render(tmp_path)
    lanes_top = renderer.lane_rects(1)[0]["y"]

    def top_scale(page):
        return [(t["x"], t["y"], t["text"]) for t in renderer.pages[page - 1]["texts"] if t["y"] < lanes_top]

    assert top_scale(1)
    assert top_scale(2) == top_scale(1)
    assert top_scale(3) == top_scale(1)


def test_a_lane_is_the_same_height_on_every_page(tmp_path):
    renderer, _result = _render(tmp_path)
    heights = {round(r["h"], 6) for page in (1, 2, 3) for r in renderer.lane_rects(page)}
    assert len(heights) == 1


def test_a_short_last_page_ends_its_bottom_timescale_under_its_last_lane(tmp_path):
    renderer, _result = _render(tmp_path)
    (last_lane,) = renderer.lane_rects(3)
    lane_bottom = last_lane["y"] + last_lane["h"]
    separators = [ln for ln in renderer.pages[2]["lines"] if ln.get("css_class") == "ec-separator"]

    assert any(abs(ln["y1"] - lane_bottom) < 1e-6 for ln in separators)
    full_bottom = max(r["y"] + r["h"] for r in renderer.lane_rects(1))
    assert lane_bottom < full_bottom


def test_routing_happens_before_paging_so_all_mode_repeats_an_item(tmp_path):
    """With ``lane_match_mode: all`` an item in lanes on two pages is drawn on both."""
    config = _config(tmp_path / "plan.svg")
    update_theme(
        config,
        blockplan={
            "lane_match_mode": "all",
            "swimlanes": [
                {"name": "Lane a", "match": {"resource_groups": ["a"]}},
                {"name": "Lane b", "match": {"resource_groups": ["b"]}},
                {"name": "Lane a again", "match": {"resource_groups": ["a"]}},
            ],
        },
    )
    renderer = _PagedRenderer()
    renderer.render(config, BlockPlanLayout().calculate(config), _events(["a", "b"]), _DummyDB())

    drawn = [{t["text"] for t in page["texts"]} for page in renderer.pages]
    assert "Work a" in drawn[0]
    assert "Work a" in drawn[1]


def test_the_details_record_knows_each_items_page(tmp_path):
    renderer, _result = _render(tmp_path)
    record = renderer.details_record

    assert record.page_count == 3
    pages = {note.event.task_name: note.page for note in record.events}
    assert pages["Work a"] == 1
    assert pages["Work c"] == 2
    assert pages["Work e"] == 3


# ── Page n of m ───────────────────────────────────────────────────────────


def test_footer_numbers_every_page(tmp_path):
    renderer, _result = _render(tmp_path, footer="Page [page] of [pages]")
    footers = [[t["text"] for t in page["texts"] if t["text"].startswith("Page ")] for page in renderer.pages]
    assert footers == [["Page 1 of 3"], ["Page 2 of 3"], ["Page 3 of 3"]]


def test_a_single_page_reads_one_of_one(tmp_path):
    renderer, _result = _render(tmp_path, max_lanes=0, footer="Page [page] of [pages]")
    assert "Page 1 of 1" in renderer.text_values


def test_config_assembly_leaves_the_page_variables_for_the_renderer():
    config = create_calendar_config()
    config.adjustedstart, config.adjustedend = "20260101", "20260131"
    assert replace_template_vars(config, "Page [page] of [pages], [startdate]") == "Page [page] of [pages], 20260101"


def test_gantt_pages_are_numbered_too(tmp_path):
    config = create_calendar_config()
    config.pageX, config.pageY = 1000.0, 400.0
    config.userstart = config.adjustedstart = "20260202"
    config.userend = config.adjustedend = "20260213"
    config.weekend_style = 0
    config.outputfile = str(tmp_path / "chart.svg")
    config.include_footer = True
    config.footer_right_text = "Page [page] of [pages]"
    update_theme(config, today={"show": False})
    set_fields(config, gantt_row_height=40.0)
    config = setfontsizes(config)
    tasks = [task(Task_Name=f"task {n}", Source_ID=str(n), WBS=f"1.{n}") for n in range(30)]

    renderer = _CaptureGanttRenderer()
    result = renderer.render(config, GanttLayout().calculate(config), tasks, _GanttDB())

    pages = result.page_count
    assert pages > 1
    footers = [t["text"] for t in renderer.texts if t["text"].startswith("Page ")]
    assert footers == [f"Page {n} of {pages}" for n in range(1, pages + 1)]
