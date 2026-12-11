"""
Start-aligned packing for PIT callouts — ``pit.placement: packed``.

The alternative to :mod:`visualizers.pit.labella_adapter`.  Labella keeps
boxes apart by sliding them along the axis; here a box never leaves its
date, so a collision can only be resolved by moving the box away from the
axis, onto another row.

Everything is computed in **axis-local ``(u, v)``**: ``u`` runs along the
axis from its origin, ``v`` is distance away from the axis.  "Left" is the
start-date end of a box, "lower" is its axis-facing edge, and the "right
edge" is the far end of the drawable area along the axis — so one set of
rules serves both orientations and both sides.

The rules:

1. A box's left edge sits on its event's date, and its leader meets the
   lower-left corner.
2. A box that would run past the right edge is right-aligned to it.  Its
   date then falls inside the box, and the leader meets the lower edge
   there.  Either way every leader is straight and perpendicular.
3. No leader passes through another box.  Boxes are packed latest date
   first, which settles almost every case on its own: each box nearer the
   axis then starts after the dates of the boxes beyond it.  Right-aligned
   and very wide boxes can still cover an earlier date, so every candidate
   row is checked, and a new row may be opened *between* existing ones when
   that is the only way to keep a leader clear.  Where no arrangement can
   (two right-aligned boxes that each cover the other's date), the one with
   the fewest crossings wins.

Rows are unbounded, as labella's are.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import arrow

from config.config import CalendarConfig
from shared.data_models import Event
from shared.item_order import sort_events
from shared.labella_layout import CalloutPlacement, partition_for_both
from shared.orientation import Orientation, Side, axis_to_xy, perp_offset
from visualizers.pit.labella_adapter import _node_along_axis_extent, _renderer_node_height

logger = logging.getLogger(__name__)

__all__ = ["pack_pit_callouts"]

#: Overlap smaller than this is rounding, not a collision.  A leader that
#: runs exactly along a box edge (two events on one day) is not a crossing.
_EPS = 0.01


@dataclass
class _Item:
    event: Event
    u_date: float
    lo: float
    hi: float
    row: int = 0


def _row_gap(config: CalendarConfig) -> float:
    pit = config.theme_v3.pit
    if pit.row_gap is not None and float(pit.row_gap) >= 0:
        return float(pit.row_gap)
    return float(pit.labella.layer_gap)


def _inside(u: float, lo: float, hi: float) -> bool:
    """True when the leader at ``u`` runs through the interior of ``[lo, hi]``."""
    return lo + _EPS < u < hi - _EPS


def _cost(new: _Item, placed: Sequence[_Item], row: int, *, insert: bool, gap: float) -> int | None:
    """Leader crossings if ``new`` goes on ``row``, or None when boxes would overlap.

    ``insert`` opens a fresh row at ``row``, pushing that row and every one
    beyond it outward, instead of joining the row as it stands.
    """
    crossings = 0
    for other in placed:
        outer = other.row >= row if insert else other.row > row
        if not insert and other.row == row:
            if new.lo < other.hi + gap and other.lo < new.hi + gap:
                return None
            continue
        if outer:
            # Its leader passes through the row ``new`` would sit on.
            crossings += _inside(other.u_date, new.lo, new.hi)
        else:
            # ``new``'s leader passes through its row.
            crossings += _inside(new.u_date, other.lo, other.hi)
    return crossings


def _place(new: _Item, placed: list[_Item], gap: float) -> None:
    """Assign ``new`` a row: join the innermost clean row, else open one.

    Candidates in order of preference — joining rows from the axis outward,
    then opening a row from the outside inward (disturbing least) — and the
    first with the fewest crossings wins, so a clean slot always beats a
    crossing one.
    """
    n_rows = 1 + max((p.row for p in placed), default=-1)
    candidates = [(r, False) for r in range(n_rows)] + [(k, True) for k in range(n_rows, -1, -1)]
    best: tuple[int, int, bool] | None = None
    for row, insert in candidates:
        cost = _cost(new, placed, row, insert=insert, gap=gap)
        if cost is None:
            continue
        if best is None or cost < best[0]:
            best = (cost, row, insert)
            if cost == 0:
                break
    assert best is not None  # opening the outermost row is always possible
    cost, row, insert = best
    if insert:
        for other in placed:
            if other.row >= row:
                other.row += 1
    if cost:
        logger.info(
            "PIT: leader for %r crosses %d other box(es); no row keeps it clear.",
            new.event.task_name,
            cost,
        )
    new.row = row
    placed.append(new)


def _to_svg(
    u: float, v: float, orientation: Orientation, side: Side, axis_origin: tuple[float, float]
) -> tuple[float, float]:
    x, y = axis_to_xy(u, orientation, axis_origin)
    dx, dy = perp_offset(orientation, side, v)
    return (x + dx, y + dy)


def _pack_side(
    events: Sequence[Event],
    *,
    axis_origin: tuple[float, float],
    axis_length: float,
    orientation: Orientation,
    side: Side,
    config: CalendarConfig,
    pos_for_day: Callable[[arrow.Arrow], float],
    extra: Callable[[Event], float],
    min_layer_gap: float,
    label_bounds: tuple[float, float] | None,
) -> list[CalloutPlacement]:
    if not events:
        return []
    horizontal = orientation is Orientation.HORIZONTAL
    origin_along = axis_origin[0] if horizontal else axis_origin[1]
    if label_bounds is not None:
        u_min, u_max = label_bounds[0] - origin_along, label_bounds[1] - origin_along
    else:
        u_min, u_max = 0.0, axis_length

    extent_v = _renderer_node_height(events, config, orientation, extra_width_for_event=extra)
    row_gap = _row_gap(config)
    box_gap = max(0.0, float(config.theme_v3.pit.box_gap or 0.0))
    v0 = max(row_gap, float(min_layer_gap))
    stride = extent_v + row_gap

    items: list[_Item] = []
    for ev in sort_events(list(events), config.theme_v3.events.item_placement_order):
        try:
            day = arrow.get(str(ev.start)[:8], "YYYYMMDD")
        except (arrow.ParserError, ValueError, TypeError):
            continue
        u_date = pos_for_day(day)
        extent_u = _node_along_axis_extent(ev, config, orientation, extra_name_width=extra(ev))
        lo = u_date if u_date + extent_u <= u_max else u_max - extent_u
        lo = max(lo, u_min)
        items.append(_Item(ev, u_date, lo, lo + extent_u))

    # Latest first; the sort is stable, so same-day events keep the theme's
    # placement order and the first of them lands nearest the axis.
    placed: list[_Item] = []
    for item in sorted(items, key=lambda it: -it.u_date):
        _place(item, placed, box_gap)

    out: list[CalloutPlacement] = []
    for it in items:
        v_near = v0 + it.row * stride
        a = _to_svg(it.lo, v_near, orientation, side, axis_origin)
        b = _to_svg(it.hi, v_near + extent_v, orientation, side, axis_origin)
        dot = axis_to_xy(it.u_date, orientation, axis_origin)
        out.append(
            CalloutPlacement(
                event=it.event,
                x_dot=dot[0],
                y_dot=dot[1],
                x_label=min(a[0], b[0]),
                y_label=min(a[1], b[1]),
                label_w=abs(b[0] - a[0]),
                label_h=abs(b[1] - a[1]),
                layer=it.row,
                axis_origin=axis_origin,
                side=side,
                orientation=orientation,
            )
        )
    return out


def pack_pit_callouts(
    events: Sequence[Event],
    *,
    axis_origin: tuple[float, float],
    axis_length: float,
    direction: Orientation,
    side: Side,
    config: CalendarConfig,
    pos_for_day: Callable[[arrow.Arrow], float],
    extra_width_for_event: Callable[[Event], float] | None = None,
    min_layer_gap: float = 0.0,
    label_bounds: tuple[float, float] | None = None,
) -> list[CalloutPlacement]:
    """Start-aligned PIT callouts; signature mirrors ``layout_pit_callouts``.

    ``label_bounds`` are the drawable area's edges along the axis, in
    absolute SVG; the high one is the "right edge" boxes are aligned to when
    they cannot start on their date.  For ``Side.BOTH`` primary placements
    come first, then secondary, each in ``events.item_placement_order``.
    """

    def extra(ev: Event) -> float:
        if extra_width_for_event is None:
            return 0.0
        return float(extra_width_for_event(ev) or 0.0)

    def pack(group: Sequence[Event], concrete: Side) -> list[CalloutPlacement]:
        return _pack_side(
            group,
            axis_origin=axis_origin,
            axis_length=axis_length,
            orientation=direction,
            side=concrete,
            config=config,
            pos_for_day=pos_for_day,
            extra=extra,
            min_layer_gap=min_layer_gap,
            label_bounds=label_bounds,
        )

    if side is Side.BOTH:
        primary, secondary = partition_for_both(events)
        return pack(primary, Side.PRIMARY) + pack(secondary, Side.SECONDARY)
    return pack(events, side)
