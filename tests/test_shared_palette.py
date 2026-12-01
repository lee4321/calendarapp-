"""``palettes.default`` colours every view; ``palettes.views`` overrides one."""

import pytest

from config.config import create_calendar_config
from config.theme_loader import ThemeError, load_theme
from shared.data_models import Event
from shared.db_access import CalendarDB
from shared.palettes import BUILTIN_PALETTES, bar_group_colors, effective_palettes, resolve_palette

KEYS = ("month", "fiscal", "group", "event")


def _theme(**palettes):
    return load_theme({"theme": {"name": "t", "version": "3.0"}, "palettes": palettes})


def _seen(view=None, **palettes):
    return effective_palettes(_theme(**palettes).palettes, view)


def test_nothing_set_keeps_the_built_ins_and_leaves_fixed_bars_alone():
    seen = _seen("gantt")
    assert {k: getattr(seen, k) for k in KEYS} == BUILTIN_PALETTES
    assert seen.default is None


def test_the_default_fills_every_sequence():
    seen = _seen("weekly", default="Set2")
    assert [getattr(seen, k) for k in KEYS] == ["Set2"] * 4
    assert seen.default == "Set2"


def test_a_shared_key_beats_the_default_for_that_sequence_only():
    seen = _seen(default="Set2", month="Blues")
    assert (seen.month, seen.event) == ("Blues", "Set2")


def test_a_view_palette_beats_the_shared_keys_for_that_view_only():
    palettes = {"default": "Set2", "event": "Blues", "views": {"timeline": "Dark2"}}
    assert [getattr(_seen("timeline", **palettes), k) for k in KEYS] == ["Dark2"] * 4
    assert _seen("blockplan", **palettes).event == "Blues"


def test_a_view_block_overrides_single_sequences():
    seen = _seen("weekly", default="Set2", views={"weekly": {"month": ["red"]}})
    assert (seen.month, seen.event) == (["red"], "Set2")


@pytest.mark.parametrize(
    ("command", "key"), [("mini", "mini_calendar"), ("mini-icon", "mini_calendar"), ("compactplan", "compact_plan")]
)
def test_commands_find_their_view_block(command, key):
    assert _seen(command, views={key: "Dark2"}).event == "Dark2"


def test_a_view_palette_drops_shared_explicit_colours():
    palettes = {"month_colors": {"01": "red"}, "group_colors": ["red"]}
    assert _seen("weekly", **palettes).month_colors == {"01": "red"}
    seen = _seen("weekly", **palettes, views={"weekly": "Set2"})
    assert (seen.month_colors, seen.group_colors) == ({}, [])


@pytest.mark.parametrize("palettes", [{}, {"default": "Set2"}, {"event": "Set2"}])
def test_applying_twice_changes_nothing(palettes):
    once = _seen("gantt", **palettes)
    assert effective_palettes(once) == once


def test_bars_are_grouped_only_when_one_palette_is_asked_for():
    events = [Event(task_name=n, start="20260105", end="20260109", resource_group=n) for n in ("b", "a", "c")]
    config = create_calendar_config()
    config.theme_v3 = _theme(event=["red"])
    assert bar_group_colors(config, events, None) == {}
    config.theme_v3 = _theme(default=["red", "blue"])
    assert bar_group_colors(config, events, None) == {"a": "red", "b": "blue", "c": "red"}


def test_an_unknown_view_is_an_error():
    with pytest.raises(ThemeError, match=r"palettes\.views\.weekley"):
        _theme(views={"weekley": "Set2"})


@pytest.mark.parametrize("name", ["default", "demonstration"])
def test_a_freshly_built_database_has_the_palettes_a_built_in_theme_names(name, temp_calendar_db):
    theme = load_theme(name)
    db = CalendarDB(str(temp_calendar_db))
    views = ["weekly", "mini", "candybar", "timeline", "pit", "compactplan", "blockplan", "gantt", "excelblockplan"]
    for view in views:
        palettes = effective_palettes(theme.palettes, view)
        # The built-in colours need no row: month falls back to them when the database has none.
        named = [getattr(palettes, key) for key in KEYS if getattr(palettes, key) != BUILTIN_PALETTES[key]]
        for palette in [*named, palettes.label]:
            assert resolve_palette(palette, db), (view, palette)
