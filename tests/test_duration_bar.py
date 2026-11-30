"""Fitting rules of the standard duration bar (docs/DURATION_BAR_SPEC.md)."""

from __future__ import annotations

from dataclasses import replace
from itertools import pairwise

import arrow
import pytest

from config.config import get_font_path
from renderers.text_utils import ELLIPSIS, string_width
from shared.duration_bar import (
    MIN_SIZE,
    MIN_SQUEEZE,
    BarContent,
    BarPlan,
    BarStyle,
    Level,
    Zone,
    ZonePlacement,
    ZoneWidths,
    bar_height,
    compact_date_format,
    fit_bar,
    rows_for_height,
)


def measure(text: str, zone: Zone) -> float:
    """Four points a character, whatever the zone."""
    return 4.0 * len(text)


STYLE = BarStyle()
ARROWS = {Zone.ARROW_BEFORE, Zone.ARROW_AFTER}
DATES = {Zone.START_DATE, Zone.END_DATE}
TEXT = {Zone.NAME, Zone.NOTES}

FULL = BarContent(
    name="Alpha Bravo Charlie Delta Echo",
    notes="Foxtrot Golf Hotel India",
    wbs="1.2.3",
    start_date="07/01",
    end_date="10/31",
    start_date_compact="7/1",
    end_date_compact="10/31",
    icon="flame",
    number_icon="darksquare-04",
    continues_before=True,
    continues_after=True,
)


def fit(length: float, rows: int = 2, content: BarContent = FULL, style: BarStyle = STYLE) -> BarPlan:
    return fit_bar(content, length, rows, style, measure)


def at(plan: BarPlan, zone: Zone) -> ZonePlacement:
    """The placement of *zone*, which the plan must show."""
    placement = plan.zone(zone)
    assert placement is not None, f"{zone} is not on the bar"
    return placement


def shown(plan: BarPlan) -> set[Zone]:
    return {z.zone for z in plan.zones}


def lengths_by_level(rows: int, content: BarContent = FULL) -> dict[Level, BarPlan]:
    """The longest plan found at each level, sweeping from long to short."""
    found: dict[Level, BarPlan] = {}
    for tenths in range(4000, 10, -1):
        plan = fit(tenths / 10.0, rows, content)
        found.setdefault(plan.level, plan)
    return found


# ── The whole range of lengths ────────────────────────────────────────────


@pytest.mark.parametrize("vertical", [False, True], ids=["horizontal", "vertical"])
@pytest.mark.parametrize("rows", [1, 2])
@pytest.mark.parametrize(
    "content",
    [
        FULL,
        replace(FULL, continues_before=False),
        replace(FULL, wbs="", icon="", number_icon=""),
        replace(FULL, name="Supercalifragilistic", notes=""),
        BarContent(name="Only a name"),
    ],
    ids=["full", "one-arrow", "no-wbs-or-icon", "one-word", "name-only"],
)
def test_every_length_keeps_the_layout_rules(rows, content, vertical):
    previous = Level.FULL
    yielded = False
    for tenths in range(4000, 10, -1):
        length = tenths / 10.0
        plan = fit_bar(content, length, rows, STYLE, measure, vertical=vertical)
        where = f"rows={rows} length={length} level={plan.level.name}"

        # Levels only deepen, starting over once if the notes give way to the name.
        if plan.notes_yielded and not yielded:
            yielded, previous = True, Level.FULL
        if yielded and Zone.NAME in plan.dropped:
            assert plan.level >= Level.ICON_AND_ARROWS, where
        assert plan.level >= previous, where
        previous = plan.level
        assert MIN_SQUEEZE - 1e-6 <= plan.squeeze <= 1.0, where

        for z in plan.zones:
            assert z.natural_width * plan.squeeze <= z.width + 1e-6, f"{where} {z.zone}"
            assert z.offset >= -plan.overhang - 1e-6, f"{where} {z.zone}"
            assert z.offset + z.width <= length + plan.overhang + 1e-6, f"{where} {z.zone}"

        # What shares a row never overlaps; compare the ink at its aligned position.
        for row in ("top", "bottom"):
            ink = []
            for z in plan.zones:
                if z.row not in (row, "both"):
                    continue
                width = z.natural_width * plan.squeeze
                lead = {"start": 0.0, "middle": (z.width - width) / 2.0, "end": z.width - width}[z.align]
                ink.append((z.offset + lead, z.offset + lead + width))
            for (_, end), (start, _) in pairwise(sorted(ink)):
                assert end <= start + 1e-6, where


@pytest.mark.parametrize("rows", [1, 2])
def test_every_level_is_reached_in_order(rows):
    assert list(lengths_by_level(rows)) == list(Level)


@pytest.mark.parametrize("rows", [1, 2])
def test_what_each_level_shows(rows):
    plans = lengths_by_level(rows)
    everything = ARROWS | DATES | {Zone.ICON, Zone.WBS, Zone.NAME}
    if rows == 2:
        everything |= {Zone.NOTES}

    for level in (Level.FULL, Level.SQUEEZED, Level.TRUNCATED):
        assert shown(plans[level]) == everything
        assert not plans[level].dropped
    assert plans[Level.FULL].squeeze == 1.0
    assert plans[Level.SQUEEZED].squeeze < 1.0
    assert not plans[Level.SQUEEZED].truncated
    assert plans[Level.TRUNCATED].truncated

    assert shown(plans[Level.NO_WBS]) == everything - {Zone.WBS}
    assert shown(plans[Level.NO_DATES]) == everything - {Zone.WBS} - DATES
    assert shown(plans[Level.ICON_AND_ARROWS]) == ARROWS | {Zone.ICON}
    assert shown(plans[Level.ICON_ONLY]) == {Zone.ICON}
    assert shown(plans[Level.ICON_OVERHANG]) == {Zone.ICON}
    assert plans[Level.ICON_OVERHANG].dropped == everything - {Zone.ICON}


# ── Zones and placement ───────────────────────────────────────────────────


def order(plan: BarPlan) -> list[Zone]:
    return [z.zone for z in sorted(plan.zones, key=lambda z: (z.offset, z.row == "bottom"))]


def test_one_row_zone_order_and_alignment():
    plan = fit(600, rows=1)
    assert order(plan) == [
        Zone.ARROW_BEFORE,
        Zone.START_DATE,
        Zone.ICON,
        Zone.NAME,
        Zone.WBS,
        Zone.END_DATE,
        Zone.ARROW_AFTER,
    ]
    aligns = {z.zone: z.align for z in plan.zones}
    assert aligns[Zone.START_DATE] == aligns[Zone.END_DATE] == "middle"
    assert (aligns[Zone.ARROW_BEFORE], aligns[Zone.ARROW_AFTER]) == ("start", "end")


@pytest.mark.parametrize("rows", [1, 2])
def test_a_vertical_bar_trades_the_icon_and_wbs_and_nothing_else(rows):
    for tenths in range(4000, 10, -7):
        length = tenths / 10.0
        flat = fit(length, rows)
        upright = fit_bar(FULL, length, rows, STYLE, measure, vertical=True)
        assert upright.vertical
        # The same decisions and widths; only positions along the bar differ.
        assert (upright.level, upright.squeeze, upright.dropped, upright.truncated) == (
            flat.level,
            flat.squeeze,
            flat.dropped,
            flat.truncated,
        )
        assert {z.zone: z.width for z in upright.zones} == pytest.approx({z.zone: z.width for z in flat.zones})


def test_vertical_zone_order():
    plan = fit_bar(FULL, 600, 1, STYLE, measure, vertical=True)
    assert order(plan) == [
        Zone.ARROW_BEFORE,
        Zone.START_DATE,
        Zone.WBS,
        Zone.NAME,
        Zone.ICON,
        Zone.END_DATE,
        Zone.ARROW_AFTER,
    ]


def test_two_row_stacked_columns():
    plan = fit(600)
    places = {z.zone: (z.offset, z.width, z.row, z.align) for z in plan.zones}
    for top, bottom, align in (
        (Zone.ARROW_BEFORE, Zone.START_DATE, "start"),
        (Zone.ARROW_AFTER, Zone.END_DATE, "end"),
        (Zone.NAME, Zone.NOTES, "middle"),
    ):
        assert places[top][:2] == places[bottom][:2]
        assert (places[top][2], places[bottom][2]) == ("top", "bottom")
        assert places[top][3] == places[bottom][3] == align
    assert places[Zone.ICON][2] == places[Zone.WBS][2] == "both"
    assert places[Zone.ICON][0] < places[Zone.NAME][0] < places[Zone.WBS][0] < places[Zone.END_DATE][0]


def test_sides_take_their_preferred_widths_while_close_to_their_contents():
    # 5% of 200pt is 10pt: within 6pt of the 8pt arrows' column, short of the 20pt dates.
    content = BarContent(name="Abc", icon="flame", start_date="7/1")
    plan = fit(200, rows=1, content=content)
    assert at(plan, Zone.ICON).width == pytest.approx(10.0)
    assert at(plan, Zone.START_DATE).width == pytest.approx(12.0)


@pytest.mark.parametrize("rows", [1, 2])
def test_a_very_long_bar_keeps_its_ends_together(rows):
    plan = fit(1200, rows=rows)
    for z in plan.zones:
        if z.zone in TEXT:
            continue
        # Stacked zones share a column as wide as its widest item.
        widest = max(o.natural_width for o in plan.zones if o.offset == z.offset)
        assert z.width == pytest.approx(widest + STYLE.max_slack)
    # Start date to icon and WBS to end date stay within the slack and a gap.
    for left, right in ((Zone.START_DATE, Zone.ICON), (Zone.WBS, Zone.END_DATE)):
        a, b = at(plan, left), at(plan, right)
        ink_end = {"start": a.offset + a.natural_width, "middle": a.offset + (a.width + a.natural_width) / 2}
        ink_start = {"end": b.offset + b.width - b.natural_width, "middle": b.offset + (b.width - b.natural_width) / 2}
        assert ink_start[b.align] - ink_end[a.align] <= 1.5 * STYLE.max_slack + STYLE.gap + 1e-6
    assert at(plan, Zone.NAME).width > 1000


def test_theme_zone_widths_are_honoured():
    # 10% of 250pt is 25pt, within 6pt of the 20pt date.
    plan = fit_bar(FULL, 250, 1, STYLE, measure, ZoneWidths(start_date=0.1))
    assert at(plan, Zone.START_DATE).width == pytest.approx(25.0)


def test_side_zones_borrow_from_the_name():
    # 5% of 150pt is 7.5pt; the end date needs 20pt and still shows in full.
    plan = fit(150, rows=1, content=BarContent(name="Abc", start_date="07/01", end_date="10/31"))
    assert plan.level is Level.FULL
    assert at(plan, Zone.END_DATE).width >= 20.0


def test_empty_zones_give_their_width_to_the_name():
    base = BarContent(name="Alpha", start_date="7/1", end_date="10/31")
    with_icon = fit(300, rows=1, content=replace(base, icon="flame"))
    without = fit(300, rows=1, content=base)
    assert at(without, Zone.NAME).width > at(with_icon, Zone.NAME).width
    assert without.zone(Zone.ARROW_BEFORE) is None


def test_stacked_column_stays_while_either_zone_has_content():
    content = replace(FULL, continues_before=False)
    plan = fit(600, content=content)
    assert plan.zone(Zone.ARROW_BEFORE) is None
    assert at(plan, Zone.START_DATE).width == pytest.approx(20.0 + STYLE.max_slack)


def test_two_rows_without_notes_leave_the_name_on_top_unwrapped():
    plan = fit(600, content=replace(FULL, notes=""))
    assert plan.zone(Zone.NOTES) is None
    assert at(plan, Zone.NAME).row == "top"
    assert at(plan, Zone.NAME).value == FULL.name


def test_one_row_ignores_notes():
    plan = fit(600, rows=1)
    assert Zone.NOTES not in shown(plan)
    assert Zone.NOTES not in plan.dropped


# ── Dates ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        ("MM/DD", "M/D"),
        ("M/D", "M/D"),
        ("DD MMM YY", "D MMM YY"),
        ("MMMM DD, YYYY", "MMMM D, YYYY"),
        ("YYYY-DDDD", "YYYY-DDDD"),
        ("[MM] MM/DD", "[MM] M/D"),
    ],
)
def test_compact_date_format(fmt, expected):
    assert compact_date_format(fmt) == expected


def test_compact_date_format_keeps_the_date():
    day = arrow.get(2026, 2, 9)
    assert day.format(compact_date_format("MM/DD/YY")) == "2/9/26"


def test_dates_keep_their_padding_while_there_is_room():
    plan = fit(600)
    assert at(plan, Zone.START_DATE).value == "07/01"
    assert not plan.dates_compacted


def test_dates_are_compacted_before_anything_is_squeezed():
    content = BarContent(name="Abc", start_date="07/01", start_date_compact="7/1")
    # Natural: 20 + 12 + one gap + padding = 38; compacted: 30.
    plan = fit(32, rows=1, content=content)
    assert plan.level is Level.FULL
    assert plan.dates_compacted
    assert at(plan, Zone.START_DATE).value == "7/1"


def test_dates_are_never_cut():
    for tenths in range(4000, 10, -1):
        for z in fit(tenths / 10.0).zones:
            if z.zone in DATES:
                assert z.value in ("07/01", "7/1", "10/31")


def test_one_squeeze_covers_the_whole_bar():
    plan = lengths_by_level(2)[Level.SQUEEZED]
    assert plan.squeeze < 1.0
    assert all(z.natural_width * plan.squeeze <= z.width + 1e-6 for z in plan.zones)


# ── Truncation ────────────────────────────────────────────────────────────


def test_truncation_cuts_words_and_keeps_enough_of_the_width():
    seen = 0
    for tenths in range(4000, 10, -1):
        plan = fit(tenths / 10.0)
        for zone in plan.truncated:
            seen += 1
            original = FULL.name if zone is Zone.NAME else FULL.notes
            value = at(plan, zone).value
            assert value.endswith(ELLIPSIS)
            kept = value.removesuffix(ELLIPSIS)
            assert original.startswith(kept + " ")
            assert measure(kept, zone) >= 0.4 * measure(original, zone)
    assert seen


def test_only_the_text_that_is_too_long_is_cut():
    content = BarContent(name="Alpha Bravo Charlie Delta", notes="Echo")
    plan = fit(60, content=content)
    assert plan.level is Level.TRUNCATED
    assert plan.truncated == {Zone.NAME}
    assert at(plan, Zone.NOTES).value == "Echo"


def test_one_word_name_is_never_cut():
    content = replace(FULL, name="Supercalifragilisticexpialidocious", notes="")
    for tenths in range(4000, 10, -1):
        plan = fit(tenths / 10.0, content=content)
        assert Zone.NAME not in plan.truncated
        if plan.zone(Zone.NAME):
            assert at(plan, Zone.NAME).value == content.name


# ── Drops and refitting ───────────────────────────────────────────────────


def test_width_freed_by_a_drop_restores_the_text_first():
    content = BarContent(name="Alpha Bravo", wbs="1.2.3.4.5.6.7.8.9.10", icon="flame")
    plan = fit(70, rows=1, content=content)
    assert plan.level is Level.NO_WBS
    assert at(plan, Zone.NAME).value == "Alpha Bravo"
    assert plan.squeeze == 1.0
    assert plan.dropped == {Zone.WBS}


def test_a_wbs_that_can_never_fit_goes_before_the_name_is_cut():
    content = BarContent(name="Alpha Bravo Charlie", wbs="1.2.3.4.5.6.7.8.9.10.11.12.13")
    plan = fit(80, rows=1, content=content)
    assert Zone.WBS in plan.dropped
    assert not plan.truncated
    assert plan.level is Level.NO_WBS


def test_wbs_is_never_cut():
    for tenths in range(4000, 10, -1):
        wbs = fit(tenths / 10.0).zone(Zone.WBS)
        assert wbs is None or wbs.value == FULL.wbs


def test_bar_with_nothing_to_drop_skips_those_levels():
    content = BarContent(name="Supercalifragilistic", number_icon="darksquare-01")
    plan = fit(30, rows=1, content=content)
    assert plan.level is Level.ICON_AND_ARROWS
    assert plan.dropped == {Zone.NAME}
    assert plan.number_substituted


# ── Notes give way to the name ────────────────────────────────────────────

LONG_NOTES = BarContent(
    name="Stakeholder Interviews",
    notes="Structured sessions with every product owner across all of the business units",
    wbs="1.1",
    start_date="2/2",
    end_date="2/13",
    icon="flame",
    number_icon="darksquare-03",
)


def test_notes_are_dropped_before_the_name():
    seen = 0
    for tenths in range(4000, 10, -1):
        with_notes = fit(tenths / 10.0, content=LONG_NOTES)
        alone = fit(tenths / 10.0, content=replace(LONG_NOTES, notes=""))
        # The name is on the bar whenever it would be there without any notes.
        assert (Zone.NAME in shown(with_notes)) == (Zone.NAME in shown(alone))
        if with_notes.notes_yielded:
            seen += 1
            assert with_notes.rows == 2
            assert with_notes.dropped == alone.dropped | {Zone.NOTES}
            # Everything else is as if there had been no notes, WBS and dates included.
            assert with_notes.zones == alone.zones
    assert seen


def test_a_bar_giving_up_its_notes_gets_its_wbs_and_dates_back():
    widest = next(plan for t in range(4000, 10, -1) if (plan := fit(t / 10.0, content=LONG_NOTES)).notes_yielded)
    assert {Zone.WBS, Zone.START_DATE, Zone.END_DATE, Zone.NAME} <= shown(widest)
    assert at(widest, Zone.NAME).row == "top"


def test_notes_that_can_stay_still_outrank_the_wbs_and_dates():
    content = BarContent(name="Abc", notes="Echo Foxtrot", wbs="1.2.3", start_date="07/01", end_date="10/31")
    plan = fit(60, content=content)
    assert Zone.NOTES in shown(plan)
    assert plan.dropped
    assert not plan.notes_yielded


@pytest.mark.parametrize("content", [replace(LONG_NOTES, name=""), replace(LONG_NOTES, notes="")])
def test_there_is_nothing_to_give_way_without_both_name_and_notes(content):
    assert not any(fit(t / 10.0, content=content).notes_yielded for t in range(4000, 10, -7))


# ── The number icon ───────────────────────────────────────────────────────


def test_event_icon_stays_while_the_name_is_shown():
    plan = fit(600)
    assert at(plan, Zone.ICON).value == "flame"
    assert not plan.number_substituted


@pytest.mark.parametrize("rows", [1, 2])
def test_number_icon_replaces_a_dropped_name_and_is_centred(rows):
    plans = lengths_by_level(rows)
    for level in (Level.ICON_AND_ARROWS, Level.ICON_ONLY, Level.ICON_OVERHANG):
        plan = plans[level]
        icon = at(plan, Zone.ICON)
        assert icon.value == "darksquare-04"
        assert plan.number_substituted
        assert icon.offset + icon.width / 2.0 == pytest.approx(plan.length / 2.0)


def test_icon_already_numbered_is_not_a_substitution():
    content = replace(FULL, icon="darksquare-04")
    plan = fit(30, content=content)
    assert at(plan, Zone.ICON).value == "darksquare-04"
    assert not plan.number_substituted


def test_number_icon_fills_an_empty_icon_zone():
    plan = fit(30, content=replace(FULL, icon=""))
    assert at(plan, Zone.ICON).value == "darksquare-04"
    assert plan.number_substituted


def test_event_icon_stands_in_without_a_number_icon():
    plan = fit(30, content=replace(FULL, number_icon=""))
    assert at(plan, Zone.ICON).value == "flame"
    assert not plan.number_substituted


def test_icon_wider_than_its_bar_reports_the_space_to_reserve():
    plan = fit(4, rows=1)
    icon = at(plan, Zone.ICON)
    assert plan.level is Level.ICON_OVERHANG
    assert (icon.width, plan.squeeze) == (8.0, 1.0)
    assert plan.overhang == pytest.approx(2.0)
    assert icon.offset == pytest.approx(-2.0)


def test_bar_with_no_icon_at_all_can_end_up_empty():
    plan = fit(3, rows=1, content=BarContent(name="Alpha"))
    assert plan.zones == ()
    assert plan.dropped == {Zone.NAME}
    assert plan.overhang == 0.0


# ── Sizes and rows ────────────────────────────────────────────────────────


@pytest.mark.parametrize("key", ["name_size", "notes_size", "date_size", "wbs_size"])
def test_text_below_the_minimum_is_refused(key):
    with pytest.raises(ValueError, match=key):
        BarStyle(**{key: 6.5})


def test_small_arrows_and_icons_are_raised_to_the_minimum():
    style = BarStyle(arrow_size=4.0, icon_size=5.0)
    assert (style.arrow_size, style.icon_size) == (MIN_SIZE, MIN_SIZE)


def test_row_heights_at_the_minimum_size():
    style = BarStyle(name_size=7, notes_size=7, date_size=7, wbs_size=7)
    assert bar_height(1, style) == pytest.approx(8.75)
    assert bar_height(2, style) == pytest.approx(17.5)


@pytest.mark.parametrize(
    ("requested", "available", "rows"),
    [(2, 20.0, 2), (2, 19.9, 1), (2, 10.0, 1), (2, 9.9, 0), (1, 40.0, 1), (1, 9.0, 0)],
)
def test_rows_for_height_falls_back_to_one_then_none(requested, available, rows):
    assert rows_for_height(requested, available, STYLE) == rows


def test_rows_other_than_one_or_two_are_refused():
    with pytest.raises(ValueError, match="1 or 2"):
        fit(100, rows=3)


def test_fits_with_real_font_metrics():
    path = get_font_path("Roboto-Regular")

    def real(text: str, zone: Zone) -> float:
        return string_width(text, path, STYLE.name_size)

    plan = fit_bar(FULL, 500, 2, STYLE, real)
    assert plan.level is Level.FULL
    assert fit_bar(FULL, 60, 2, STYLE, real).level > Level.TRUNCATED
