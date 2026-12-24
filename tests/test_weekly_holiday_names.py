"""Every holiday and special-day name appears in the weekly day box."""

import arrow
import pytest

from config.config import create_calendar_config, setfontsizes
from visualizers.weekly.renderer import WeeklyCalendarRenderer

_DAY = "20260525"
_BOX = (0.0, 0.0, 150.0, 120.0)


class _CaptureRenderer(WeeklyCalendarRenderer):
    def __init__(self):
        super().__init__()
        self.titles = []

    def _draw_text(self, x, y, text, font_name, font_size, **kwargs):
        if kwargs.get("css_class") == "ec-holiday-title":
            self.titles.append((text, x, y, font_size, font_name, kwargs["max_width"]))

    def _draw_icon_svg(self, *args, **kwargs):
        pass


def _draw(holidays, box=_BOX, has_overflow=False):
    """Draw one day's top row; returns (titles, top of the first event row)."""
    config = create_calendar_config()
    config.pageX, config.pageY = 792.0, 612.0
    config = setfontsizes(config)
    renderer = _CaptureRenderer()
    renderer._ensure_tokens(config)
    renderer._draw_day_top_row_extras(
        config,
        arrow.get(_DAY, "YYYYMMDD"),
        _DAY,
        *box,
        has_overflow=has_overflow,
        holidays=holidays,
        day_num_width=10.0,
    )
    return renderer.titles, renderer._day_box_coords(config, *box)["Event_Text"][1]


@pytest.mark.parametrize("second_icon", ["us", "ca"])
def test_a_shared_name_is_drawn_once(second_icon):
    titles, _ = _draw([("Memorial Day", "us"), ("Memorial Day", second_icon)])
    assert [t[0] for t in titles] == ["Memorial Day"]


def test_names_that_fit_share_the_single_name_line():
    wide = (0.0, 0.0, 600.0, 120.0)
    one, _ = _draw([("Memorial Day", "us")], wide)
    two, _ = _draw([("Memorial Day", "us"), ("Company Picnic", "us")], wide)
    assert [t[0] for t in two] == ["Memorial Day, Company Picnic"]
    assert two[0][1:4] == one[0][1:4]


@pytest.mark.parametrize("width", [60.0, 90.0, 150.0, 300.0])
@pytest.mark.parametrize("has_overflow", [False, True])
def test_every_name_is_drawn_above_the_event_rows(width, has_overflow):
    names = ["Memorial Day", "Founders Day Celebration", "Company Picnic"]
    titles, events_top = _draw([(n, "us") for n in names], (0.0, 0.0, width, 120.0), has_overflow)
    assert ", ".join(t[0] for t in titles) == ", ".join(names)
    baselines = [t[2] for t in titles]
    assert baselines == sorted(set(baselines))
    for _text, _x, y, size, _font, max_width in titles:
        assert y - size * 0.8 >= 0
        assert y + size * 0.2 <= events_top
        assert max_width is not None and max_width > 0
