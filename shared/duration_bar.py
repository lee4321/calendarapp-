"""Fitting for the standard duration bar (docs/DURATION_BAR_SPEC.md).

:func:`fit_bar` decides what a bar of a given length shows, how far it is
squeezed and where each piece sits.  It draws nothing, and measures text
only through the ``measure`` callable it is given.

Positions are *along* the bar from its start, and rows lie *across* it, so
one set of rules serves horizontal and vertical bars.  A vertical bar differs
only in that its icon and WBS trade places: its text reads bottom-to-top, and
this keeps the icon ahead of the name as read.

The compression levels, each used only when the one before does not fit:

1. everything at natural width (dates may lose their leading zeros);
2. everything squeezed, down to :data:`MIN_SQUEEZE`;
3. name and notes cut at a word boundary, then squeezed;
4. the WBS dropped;
5. the dates dropped;
6. name and notes dropped, the number icon centred on the bar;
7. the continuation arrows dropped;

and below those, the icon alone, centred on a bar narrower than itself.
After a drop at level 4 or 5 the text is tried in full again before it is
squeezed or cut.

The notes give way before the name does.  When levels 1-5 cannot keep both,
they are run again without the notes, with everything else back, and only
then does the name go.  The bar keeps its two rows, the second one empty.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum, IntEnum
from typing import Literal

from renderers.text_utils import ELLIPSIS

#: Smallest size any bar text, arrow or icon is drawn at, in points.
MIN_SIZE = 7.0
#: Narrowest a bar's contents are squeezed to, as a share of natural width.
MIN_SQUEEZE = 0.7
#: Share of a name's (or notes') natural width that cutting it must keep.
MIN_TEXT_KEPT = 0.5
#: Height of one row, as a multiple of the size of the text in it.
ROW_HEIGHT_FACTOR = 1.25

_EPSILON = 1e-6


class Zone(Enum):
    ARROW_BEFORE = "arrow_before"
    START_DATE = "start_date"
    ICON = "icon"
    WBS = "wbs"
    ARROW_AFTER = "arrow_after"
    END_DATE = "end_date"
    NAME = "name"
    NOTES = "notes"


class Level(IntEnum):
    """The deepest compression step a bar needed."""

    FULL = 1
    SQUEEZED = 2
    TRUNCATED = 3
    NO_WBS = 4
    NO_DATES = 5
    ICON_AND_ARROWS = 6
    ICON_ONLY = 7
    ICON_OVERHANG = 8


Row = Literal["top", "bottom", "both"]
Align = Literal["start", "middle", "end"]

#: Columns along the bar, in order.  Zones sharing a column are stacked.
_COLUMNS: dict[int, tuple[tuple[Zone, ...], ...]] = {
    1: (
        (Zone.ARROW_BEFORE,),
        (Zone.START_DATE,),
        (Zone.ICON,),
        (Zone.NAME,),
        (Zone.WBS,),
        (Zone.END_DATE,),
        (Zone.ARROW_AFTER,),
    ),
    2: (
        (Zone.ARROW_BEFORE, Zone.START_DATE),
        (Zone.ICON,),
        (Zone.NAME, Zone.NOTES),
        (Zone.WBS,),
        (Zone.ARROW_AFTER, Zone.END_DATE),
    ),
}

#: What trades places along a vertical bar.
_VERTICAL_SWAP = {Zone.ICON: Zone.WBS, Zone.WBS: Zone.ICON}


def _column_order(rows: int, vertical: bool) -> tuple[tuple[Zone, ...], ...]:
    if not vertical:
        return _COLUMNS[rows]
    return tuple(tuple(_VERTICAL_SWAP.get(z, z) for z in column) for column in _COLUMNS[rows])


#: Row and alignment of each zone.
_PLACES: dict[int, dict[Zone, tuple[Row, Align]]] = {
    1: {
        Zone.ARROW_BEFORE: ("both", "start"),
        Zone.START_DATE: ("both", "middle"),
        Zone.ICON: ("both", "middle"),
        Zone.NAME: ("both", "middle"),
        Zone.WBS: ("both", "middle"),
        Zone.END_DATE: ("both", "middle"),
        Zone.ARROW_AFTER: ("both", "end"),
    },
    2: {
        Zone.ARROW_BEFORE: ("top", "start"),
        Zone.START_DATE: ("bottom", "start"),
        Zone.ICON: ("both", "middle"),
        Zone.NAME: ("top", "middle"),
        Zone.NOTES: ("bottom", "middle"),
        Zone.WBS: ("both", "middle"),
        Zone.ARROW_AFTER: ("top", "end"),
        Zone.END_DATE: ("bottom", "end"),
    },
}

_TEXT_ZONES = (Zone.NAME, Zone.NOTES)
_DATE_ZONES = (Zone.START_DATE, Zone.END_DATE)
_ARROW_ZONES = (Zone.ARROW_BEFORE, Zone.ARROW_AFTER)


@dataclass(frozen=True)
class BarContent:
    """What a bar has to show.  An empty string or False leaves a zone empty."""

    name: str = ""
    notes: str = ""
    wbs: str = ""
    start_date: str = ""
    end_date: str = ""
    #: The dates without leading zeros (see :func:`compact_date_format`); empty = no shorter form.
    start_date_compact: str = ""
    end_date_compact: str = ""
    #: The icon zone 3 shows while the name is on the bar.
    icon: str = ""
    #: The duration's number icon, which stands in for the name from level 6.
    number_icon: str = ""
    continues_before: bool = False
    continues_after: bool = False


@dataclass(frozen=True)
class BarStyle:
    """Sizes in points.  Arrows and icons are raised to :data:`MIN_SIZE`; text below it is refused."""

    name_size: float = 8.0
    notes_size: float = 8.0
    date_size: float = 8.0
    wbs_size: float = 8.0
    arrow_size: float = 8.0
    icon_size: float = 8.0
    #: Clear space inside each end of the bar, and between neighbouring columns.  Never squeezed.
    padding: float = 2.0
    gap: float = 2.0
    #: Most a side zone's preferred width may exceed its contents, so a long bar
    #: keeps its dates, icon and WBS together at the ends.
    max_slack: float = 6.0

    def __post_init__(self) -> None:
        for key in ("name_size", "notes_size", "date_size", "wbs_size"):
            if getattr(self, key) < MIN_SIZE:
                raise ValueError(f"duration bar {key} must be at least {MIN_SIZE:g}pt")
        object.__setattr__(self, "arrow_size", max(self.arrow_size, MIN_SIZE))
        object.__setattr__(self, "icon_size", max(self.icon_size, MIN_SIZE))


@dataclass(frozen=True)
class ZoneWidths:
    """Preferred starting widths, as shares of the bar's length.

    Beside a name or notes, a width is also capped at its contents plus
    :attr:`BarStyle.max_slack`.

    The name and notes take what the others leave, so they have no share of
    their own.  A stacked column takes the larger share of its two zones.
    """

    arrow_before: float = 0.05
    start_date: float = 0.05
    icon: float = 0.05
    wbs: float = 0.05
    arrow_after: float = 0.05
    end_date: float = 0.05

    def of(self, zone: Zone) -> float:
        return float(getattr(self, zone.value))


@dataclass(frozen=True)
class ZonePlacement:
    zone: Zone
    #: From the start of the bar; negative only for an overhanging icon.
    offset: float
    width: float
    row: Row
    align: Align
    #: The text to draw, or the icon's name.  Empty for an arrow.
    value: str = ""
    #: Width of the contents at natural size, before :attr:`BarPlan.squeeze`.
    natural_width: float = 0.0


@dataclass(frozen=True)
class BarPlan:
    level: Level
    rows: int
    length: float
    #: The one horizontal scale every item on the bar is drawn at.
    squeeze: float
    zones: tuple[ZonePlacement, ...]
    #: The notes were left off so that the name could stay.
    notes_yielded: bool = False
    #: Zones that had content and are not drawn.
    dropped: frozenset[Zone] = frozenset()
    truncated: frozenset[Zone] = frozenset()
    dates_compacted: bool = False
    #: The number icon replaced a different icon, or filled an empty zone, for want of room.
    number_substituted: bool = False
    #: How far the icon reaches past each end of the bar; layout keeps this clear.
    overhang: float = 0.0
    #: Planned for a vertical bar, whose start is at the top.
    vertical: bool = False

    def zone(self, zone: Zone) -> ZonePlacement | None:
        return next((z for z in self.zones if z.zone is zone), None)


Measure = Callable[[str, Zone], float]


# ── Dates and heights ─────────────────────────────────────────────────────

_FORMAT_TOKENS = re.compile(r"\[[^\]]*\]|M+|D+")


def compact_date_format(fmt: str) -> str:
    """*fmt* without zero padding: ``MM`` becomes ``M`` and ``DD`` becomes ``D``.

    Month names, day-of-year tokens, years, field order and ``[literals]``
    are left alone, so the date shown never changes.
    """
    return _FORMAT_TOKENS.sub(lambda m: m[0][0] if m[0] in ("MM", "DD") else m[0], fmt)


def row_sizes(rows: int, style: BarStyle) -> tuple[float, ...]:
    """The largest text size in each row, top first."""
    if rows == 1:
        return (max(style.name_size, style.date_size),)
    return (style.name_size, max(style.notes_size, style.date_size))


def bar_height(rows: int, style: BarStyle) -> float:
    """Height a bar of *rows* rows needs for its text."""
    return sum(row_sizes(rows, style)) * ROW_HEIGHT_FACTOR


def rows_for_height(requested: int, available: float, style: BarStyle) -> int:
    """Rows a bar gets in *available* height: *requested*, else 1, else 0 (overflow)."""
    for rows in (2, 1) if requested == 2 else (1,):
        if bar_height(rows, style) <= available + _EPSILON:
            return rows
    return 0


# ── Fitting ───────────────────────────────────────────────────────────────


@dataclass
class _Fitter:
    """One bar's items and the widths that decide where they go."""

    content: BarContent
    length: float
    rows: int
    style: BarStyle
    measure: Measure
    widths: ZoneWidths
    vertical: bool = False
    values: dict[Zone, str] = field(default_factory=dict)

    def width_of(self, zone: Zone, value: str) -> float:
        if zone in _ARROW_ZONES:
            return self.style.arrow_size
        if zone is Zone.ICON:
            return self.style.icon_size
        return self.measure(value, zone)

    def columns(self, values: Mapping[Zone, str]) -> list[tuple[tuple[Zone, ...], float]]:
        """Occupied columns in order, each with the natural width of its widest item."""
        occupied = []
        for column in _column_order(self.rows, self.vertical):
            zones = tuple(z for z in column if z in values)
            if zones:
                occupied.append((zones, max(self.width_of(z, values[z]) for z in zones)))
        return occupied

    def space(self, count: int) -> float:
        """Length left for contents once *count* columns have their padding and gaps."""
        return self.length - 2.0 * self.style.padding - max(0, count - 1) * self.style.gap

    def squeeze_for(self, values: Mapping[Zone, str]) -> float:
        """The scale at which *values* fill the bar, at most 1."""
        columns = self.columns(values)
        natural = sum(width for _zones, width in columns)
        if natural <= 0:
            return 1.0
        return min(1.0, max(0.0, self.space(len(columns))) / natural)

    def allocate(self, values: Mapping[Zone, str], squeeze: float) -> list[ZonePlacement]:
        """Lay out *values*, which must fit at *squeeze*.

        Side columns start at their preferred widths, held within
        ``max_slack`` of their contents, and the name column takes the rest.  When the name column is then too narrow for its text, or a
        side column for its contents, width moves from whatever each of the
        others is not using.
        """
        columns = self.columns(values)
        space = self.space(len(columns))
        needs = [width * squeeze for _zones, width in columns]
        sizes: list[float] = []
        text_at: int | None = None
        # With no name to give it to, spare width is not worth reclaiming.
        named = any(zones[0] in _TEXT_ZONES for zones, _width in columns)
        for i, (zones, _width) in enumerate(columns):
            if zones[0] in _TEXT_ZONES:
                text_at = i
                sizes.append(0.0)
            else:
                preferred = max(self.widths.of(z) for z in zones) * self.length
                if named:
                    preferred = min(preferred, needs[i] + self.style.max_slack)
                sizes.append(max(preferred, needs[i]))
        if text_at is not None:
            sizes[text_at] = max(needs[text_at], space - sum(sizes))

        excess = sum(sizes) - space
        if excess > _EPSILON:
            spare = [size - need for size, need in zip(sizes, needs, strict=True)]
            total = sum(spare)
            if total > 0:
                share = min(1.0, excess / total)
                sizes = [size - s * share for size, s in zip(sizes, spare, strict=True)]

        # With no name column the leftover is split between the ends.
        offset = self.style.padding
        if text_at is None:
            offset += max(0.0, space - sum(sizes)) / 2.0
        placements = []
        for (zones, _width), size in zip(columns, sizes, strict=True):
            for zone in zones:
                row, align = _PLACES[self.rows][zone]
                placements.append(
                    ZonePlacement(zone, offset, size, row, align, values[zone], self.width_of(zone, values[zone]))
                )
            offset += size + self.style.gap
        return placements

    def compact_dates(self) -> bool:
        """Switch to the unpadded dates; True when that changed anything."""
        changed = False
        for zone, short in (
            (Zone.START_DATE, self.content.start_date_compact),
            (Zone.END_DATE, self.content.end_date_compact),
        ):
            if zone in self.values and short and short != self.values[zone]:
                self.values[zone] = short
                changed = True
        return changed

    def truncated_values(self) -> tuple[dict[Zone, str], frozenset[Zone]] | None:
        """Name and notes cut just enough to fit at the squeeze floor, or None."""
        columns = self.columns(self.values)
        others = sum(width for zones, width in columns if zones[0] not in _TEXT_ZONES)
        room = self.space(len(columns)) / MIN_SQUEEZE - others
        values = dict(self.values)
        cut: set[Zone] = set()
        for zone in _TEXT_ZONES:
            if zone not in values or self.measure(values[zone], zone) <= room + _EPSILON:
                continue
            shorter = self._cut(values[zone], zone, room)
            if shorter is None:
                return None
            values[zone] = shorter
            cut.add(zone)
        return (values, frozenset(cut)) if cut else None

    def _cut(self, text: str, zone: Zone, room: float) -> str | None:
        """The longest word-boundary cut of *text* fitting *room* that keeps enough of it."""
        words = text.split()
        least = self.measure(text, zone) * MIN_TEXT_KEPT
        for count in range(len(words) - 1, 0, -1):
            kept = " ".join(words[:count])
            if self.measure(kept, zone) < least - _EPSILON:
                return None
            if self.measure(kept + ELLIPSIS, zone) <= room + _EPSILON:
                return kept + ELLIPSIS
        return None

    def try_text_levels(self) -> tuple[Level, float, dict[Zone, str], frozenset[Zone]] | None:
        """Levels 1-3 on the current items: full, squeezed, then cut."""
        squeeze = self.squeeze_for(self.values)
        if squeeze >= MIN_SQUEEZE - _EPSILON and self.space(len(self.columns(self.values))) >= 0:
            level = Level.FULL if squeeze >= 1.0 - _EPSILON else Level.SQUEEZED
            return level, min(1.0, squeeze), dict(self.values), frozenset()
        cut = self.truncated_values()
        if cut is None:
            return None
        values, zones = cut
        squeeze = self.squeeze_for(values)
        if squeeze < MIN_SQUEEZE - _EPSILON:
            return None
        return Level.TRUNCATED, squeeze, values, zones


def _initial_values(content: BarContent, rows: int) -> dict[Zone, str]:
    texts = {
        Zone.START_DATE: content.start_date,
        Zone.ICON: content.icon,
        Zone.WBS: content.wbs.strip(),
        Zone.END_DATE: content.end_date,
        Zone.NAME: content.name.strip(),
    }
    if rows == 2:
        texts[Zone.NOTES] = " ".join(content.notes.split())
    values = {zone: text for zone, text in texts.items() if text}
    if content.continues_before:
        values[Zone.ARROW_BEFORE] = ""
    if content.continues_after:
        values[Zone.ARROW_AFTER] = ""
    return values


def fit_bar(
    content: BarContent,
    length: float,
    rows: int,
    style: BarStyle,
    measure: Measure,
    widths: ZoneWidths | None = None,
    *,
    vertical: bool = False,
) -> BarPlan:
    """Plan what a bar *length* points long shows.

    Args:
        content: Everything the bar would show given room.
        length: The bar's length along its axis, in points.
        rows: 1 or 2; see :func:`rows_for_height`.
        style: Item sizes, padding and gap.
        measure: Natural width of a zone's text at that zone's size.
        widths: Preferred zone widths; the spec's 5% each by default.
        vertical: Order the zones for a vertical bar.
    """
    if rows not in (1, 2):
        raise ValueError("a duration bar has 1 or 2 rows")
    fitter = _Fitter(content, length, rows, style, measure, widths or ZoneWidths(), vertical)
    fitter.values = _initial_values(content, rows)
    offered = frozenset(fitter.values)
    compacted = False

    def plan(
        level: Level,
        squeeze: float,
        values: Mapping[Zone, str],
        truncated: frozenset[Zone] = frozenset(),
    ) -> BarPlan:
        return BarPlan(
            level=level,
            rows=rows,
            length=length,
            squeeze=squeeze,
            zones=tuple(fitter.allocate(values, squeeze)),
            dropped=offered - frozenset(values),
            truncated=truncated,
            dates_compacted=compacted and any(z in values for z in _DATE_ZONES),
            vertical=vertical,
        )

    def text_plan(items: Mapping[Zone, str]) -> BarPlan | None:
        """Levels 1-5 on *items*: the plan keeping the name, or None."""
        nonlocal compacted
        fitter.values = dict(items)
        compacted = False
        # Unpadded dates come before any squeezing.
        if fitter.squeeze_for(fitter.values) < 1.0:
            compacted = fitter.compact_dates()

        # A WBS too wide for the bar even without the name goes first, so it
        # does not get the name cut on its way to level 4.
        if Zone.WBS in fitter.values:
            sides = {z: v for z, v in fitter.values.items() if z not in _TEXT_ZONES}
            if fitter.squeeze_for(sides) < MIN_SQUEEZE - _EPSILON:
                without = {z: v for z, v in sides.items() if z is not Zone.WBS}
                if fitter.squeeze_for(without) >= MIN_SQUEEZE - _EPSILON:
                    del fitter.values[Zone.WBS]

        deepest = Level.FULL
        for drop_level, drops in ((None, ()), (Level.NO_WBS, (Zone.WBS,)), (Level.NO_DATES, _DATE_ZONES)):
            if drop_level is not None:
                if not any(z in fitter.values for z in drops):
                    continue
                for zone in drops:
                    fitter.values.pop(zone, None)
                deepest = drop_level
            result = fitter.try_text_levels()
            if result is not None:
                level, squeeze, values, truncated = result
                if Zone.WBS in items and Zone.WBS not in values:
                    deepest = max(deepest, Level.NO_WBS)
                return plan(max(level, deepest), squeeze, values, truncated)
        return None

    items = dict(fitter.values)
    kept = text_plan(items)
    if kept is not None:
        return kept
    if Zone.NAME in items and Zone.NOTES in items:
        without_notes = text_plan({z: v for z, v in items.items() if z is not Zone.NOTES})
        if without_notes is not None:
            return replace(without_notes, notes_yielded=True)

    return _fit_icon(fitter, offered, plan)


def _fit_icon(fitter: _Fitter, offered: frozenset[Zone], plan: Callable[..., BarPlan]) -> BarPlan:
    """Level 6 and below: the number icon, centred on the bar."""
    content, style = fitter.content, fitter.style
    icon = content.number_icon or content.icon
    substituted = bool(content.number_icon) and content.number_icon != content.icon
    arrows = {z: "" for z in _ARROW_ZONES if z in fitter.values}

    def placed(result: BarPlan, zones: list[ZonePlacement], **changes) -> BarPlan:
        shown = frozenset(z.zone for z in zones)
        return replace(
            result,
            zones=tuple(zones),
            dropped=offered - shown,
            number_substituted=substituted and Zone.ICON in shown,
            **changes,
        )

    def centred_icon(squeeze: float) -> list[ZonePlacement]:
        if not icon:
            return []
        width = style.icon_size * squeeze
        return [ZonePlacement(Zone.ICON, (fitter.length - width) / 2.0, width, "both", "middle", icon, style.icon_size)]

    # Level 6: the icon stays centred, so each end needs room for the wider arrow.
    if arrows:
        reserved = 2.0 * (style.padding + (style.gap if icon else 0.0))
        natural = 2.0 * style.arrow_size + (style.icon_size if icon else 0.0)
        squeeze = min(1.0, max(0.0, fitter.length - reserved) / natural)
        if squeeze >= MIN_SQUEEZE - _EPSILON:
            width = style.arrow_size * squeeze
            ends = {
                Zone.ARROW_BEFORE: style.padding,
                Zone.ARROW_AFTER: fitter.length - style.padding - width,
            }
            zones = centred_icon(squeeze)
            for zone in arrows:
                row, align = _PLACES[fitter.rows][zone]
                zones.append(ZonePlacement(zone, ends[zone], width, row, align, "", style.arrow_size))
            zones.sort(key=lambda z: z.offset)
            return placed(plan(Level.ICON_AND_ARROWS, squeeze, {}), zones)

    # An icon on its own needs no padding.
    squeeze = min(1.0, max(0.0, fitter.length) / style.icon_size)
    if squeeze >= MIN_SQUEEZE - _EPSILON:
        level = Level.ICON_ONLY if arrows else Level.ICON_AND_ARROWS
        return placed(plan(level, squeeze, {}), centred_icon(squeeze))

    # The bar is narrower than the icon: draw it whole and report the excess.
    overhang = max(0.0, (style.icon_size - fitter.length) / 2.0) if icon else 0.0
    return placed(plan(Level.ICON_OVERHANG, 1.0, {}), centred_icon(1.0), overhang=overhang)
