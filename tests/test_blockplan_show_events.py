"""Blockplan ``show_events: false``: no single-day items, and duration bars fill each lane."""

from __future__ import annotations

import pytest
from band_helpers import update_theme
from test_blockplan_pages import _config, _PagedRenderer
from test_blockplan_pages import _DummyDB as _DB

from config.theme_loader import load_theme
from visualizers.blockplan.layout import BlockPlanLayout

GROUPS = ["a", "b"]


class _SectionRenderer(_PagedRenderer):
    """Also records the top/bottom each lane hands its durations and its events."""

    def __init__(self):
        super().__init__()
        self.sections: dict[str, list[tuple[float, float]]] = {"durations": [], "events": []}

    def _draw_lane_durations(self, *, top, bottom, **kwargs):
        self.sections["durations"].append((top, bottom))
        super()._draw_lane_durations(top=top, bottom=bottom, **kwargs)

    def _draw_lane_events(self, *, top, bottom, **kwargs):
        self.sections["events"].append((top, bottom))
        super()._draw_lane_events(top=top, bottom=bottom, **kwargs)


def _events() -> list[dict]:
    rows = []
    for g in GROUPS:
        rows.append({"Task_Name": f"Work {g}", "Start": "20260112", "End": "20260130", "Resource_Group": g})
        rows.append({"Task_Name": f"Launch {g}", "Start": "20260114", "End": "20260114", "Resource_Group": g})
    return rows


def _render(tmp_path, *, show_events: bool = True, includeevents: bool = True) -> _SectionRenderer:
    tmp_path.mkdir(parents=True, exist_ok=True)
    config = _config(tmp_path / "plan.svg", max_lanes=0, groups=GROUPS)
    update_theme(config, blockplan={"show_events": show_events, "lane_split_ratio": 0.5})
    config.includeevents = includeevents
    renderer = _SectionRenderer()
    renderer.render(config, BlockPlanLayout().calculate(config), _events(), _DB())
    return renderer


def _lane_split_lines(renderer: _SectionRenderer) -> list[dict]:
    """The dividers drawn inside a lane's timeline (narrower than the page-wide separators)."""
    seps = [ln for ln in renderer.pages[0]["lines"] if ln.get("css_class") == "ec-separator"]
    widest = max(abs(ln["x2"] - ln["x1"]) for ln in seps)
    return [ln for ln in seps if abs(ln["x2"] - ln["x1"]) < widest]


def _texts(renderer: _SectionRenderer) -> str:
    return " ".join(t["text"] for t in renderer.pages[0]["texts"])


def test_events_are_shown_by_default():
    assert load_theme({"theme": {"name": "t", "version": "3.0"}}).blockplan.show_events is True


def test_shown_events_keep_their_half_of_each_lane(tmp_path):
    renderer = _render(tmp_path)
    assert "Launch" in _texts(renderer)
    assert len(_lane_split_lines(renderer)) == len(GROUPS)
    (dur_top, dur_bottom), (evt_top, evt_bottom) = renderer.sections["durations"][0], renderer.sections["events"][0]
    assert dur_bottom - dur_top == pytest.approx(evt_bottom - evt_top)


@pytest.mark.parametrize(("show_events", "includeevents"), [(False, True), (True, False)])
def test_hidden_events_give_durations_the_whole_lane(tmp_path, show_events, includeevents):
    shown = _render(tmp_path / "shown")
    hidden = _render(tmp_path / "hidden", show_events=show_events, includeevents=includeevents)

    assert "Launch" not in _texts(hidden)
    assert "Work" in _texts(hidden)
    assert _lane_split_lines(hidden) == []
    lane_rects = hidden.lane_rects(1)
    for (top, bottom), lane in zip(hidden.sections["durations"], lane_rects, strict=True):
        assert bottom - top == pytest.approx(lane["h"])
    shown_h = shown.sections["durations"][0][1] - shown.sections["durations"][0][0]
    hidden_h = hidden.sections["durations"][0][1] - hidden.sections["durations"][0][0]
    assert hidden_h == pytest.approx(2 * shown_h)
