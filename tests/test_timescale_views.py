"""``timescale.views`` overrides the timeband text of one view."""

from __future__ import annotations

import pytest

from cli.config_assembly import load_run_theme
from config.config import create_calendar_config
from config.theme_loader import ThemeError, load_theme
from renderers.timescale import row_text_style
from shared.timescale_views import apply_view_timescale

FONT = "OfficinaSans-Book"

ROWS = {
    "primary": [
        {"unit": "month", "format": "MMMM", "text": {"color": "navy", "size": 12}},
        {"unit": "date", "format": "D"},
    ],
    "secondary": [{"unit": "month", "format": "MMM"}],
}


def _theme(views=None, band_label=None):
    timescale = dict(ROWS, **({"views": views} if views is not None else {}))
    data = {
        "theme": {"name": "t", "version": "3.0"},
        "fonts": {"family": FONT},
        "text": {"band_label": band_label or {"size": 7, "color": "black"}},
        "timescale": timescale,
    }
    return load_theme(data, font_registry={FONT})


def _styles(theme, view):
    seen = apply_view_timescale(theme, view)
    return [row_text_style(r, seen) for r in seen.timescale.primary + seen.timescale.secondary]


def test_no_views_keeps_the_rows_as_declared():
    month, date, low_month = _styles(_theme(), "timeline")
    assert (month.size, month.color) == (12, "navy")
    assert (date.size, date.color) == (7, "black")
    assert (low_month.size, low_month.color) == (7, "black")


def test_view_text_beats_the_row_text_in_that_view_only():
    theme = _theme({"timeline": {"text": {"size": 6}}})
    month, date, _ = _styles(theme, "timeline")
    assert (month.size, month.color) == (6, "navy")  # colour falls through to the row
    assert (date.size, date.color) == (6, "black")
    month, _, _ = _styles(theme, "blockplan")
    assert month.size == 12


def test_a_unit_entry_beats_the_view_text():
    theme = _theme({"pit": {"text": {"size": 6, "color": "grey"}, "units": {"month": {"size": 9}}}})
    month, date, low_month = _styles(theme, "pit")
    assert (month.size, month.color) == (9, "grey")
    assert (low_month.size, low_month.color) == (9, "grey")
    assert (date.size, date.color) == (6, "grey")


def test_view_text_lays_over_band_label_and_clears_paper_sizes():
    theme = _theme(
        {"excelblockplan": {"text": {"color": "maroon", "size": 5}}},
        band_label={"size": 7, "color": "black", "size_by_paper": {"letter": 9}},
    )
    role = apply_view_timescale(theme, "excelblockplan").text.band_label
    assert (role.color, role.size, role.size_by_paper) == ("maroon", 5, {})
    assert apply_view_timescale(theme, "gantt").text.band_label == theme.text.band_label


def test_a_unit_entry_alone_leaves_band_label_alone():
    theme = _theme({"gantt": {"units": {"date": {"size": 5}}}})
    assert apply_view_timescale(theme, "gantt").text.band_label == theme.text.band_label


def test_applying_twice_changes_nothing():
    theme = _theme({"timeline": {"text": {"size": 6}, "units": {"month": {"size": 9}}}})
    once = apply_view_timescale(theme, "timeline")
    assert apply_view_timescale(once, "timeline") == once
    assert once.timescale.views.timeline is None


@pytest.mark.parametrize(("command", "key"), [("compactplan", "compact_plan"), ("mini-icon", "mini_calendar")])
def test_commands_find_their_view_block(command, key):
    month, _, _ = _styles(_theme({key: {"text": {"size": 5}}}), command)
    assert month.size == 5


def test_an_unknown_unit_is_a_load_error():
    with pytest.raises(ThemeError, match="units"):
        _theme({"timeline": {"units": {"fortnight": {"size": 5}}}})


def test_an_unknown_view_is_a_load_error():
    with pytest.raises(ThemeError, match="views"):
        _theme({"calendar": {"text": {"size": 5}}})


def test_load_run_theme_applies_the_command_view(tmp_path):
    path = tmp_path / "mine.yaml"
    path.write_text(
        "theme: {name: Mine, version: '3.0'}\n"
        "timescale:\n"
        "  primary: [{unit: month, text: {size: 12}}]\n"
        "  views: {timeline: {text: {size: 6}}}\n"
    )
    for command, size in (("timeline", 6), ("blockplan", 12)):
        config = create_calendar_config()
        load_run_theme(config, str(path), command)
        assert config.theme_v3.timescale.primary[0].text.size == size
