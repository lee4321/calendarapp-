"""
Gantt dependency arrows: resolution and orthogonal routing.

Links are resolved against ``events.source_id`` -- the identifier the
source system assigned -- and each one is drawn from the edge its type
implies:

    ┌──────────────┐
    │ predecessor  │──┐
    └──────────────┘  │   ┌──────────────┐
                      └──▶│ successor    │
                          └──────────────┘

======  =================  ==============================
type    exits predecessor  enters successor
======  =================  ==============================
FS      right edge         left edge, from the left
SS      left edge          left edge, from the left
FF      right edge         right edge, from the right
SF      right edge         left edge, from the right
======  =================  ==============================

Anchoring by type matters even though v1 ignores lag: in a real
schedule most overlapping work is expressed as ``SS``/``FF``, and
forcing those to finish-to-start geometry would draw correct schedules
as backward-running arrows.

Routing is orthogonal: only horizontal and vertical segments.  The
normal shape is out-down-in -- a run out of the exit edge, one vertical
channel, a run into the entry edge -- with the channel moved sideways to
miss the bars of the rows it passes.  When no clear channel exists (a
backward link) the arrow folds into a five-segment dogleg that travels
along the gap between two rows, where no bar is.

The arrowhead is an SVG ``<marker>`` with ``orient="auto"``, so it points
along the final segment instead of being fixed left or right.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from renderers.details_record import (
    KIND_OFFCHART_DEPENDENCY,
    KIND_UNPARSEABLE_PREDECESSOR,
    KIND_UNRESOLVED_PREDECESSOR,
    DetailsException,
)
from shared.predecessors import Link, parse_links_with_rejects
from vendor.labella.renderer import lineTo as _lineTo
from vendor.labella.renderer import moveTo as _moveTo

#: Distance the route stands off from a bar edge before turning, in points.
DEFAULT_STUB = 4.0

#: ``apply_to`` target a theme uses to style dependency arrows.  Spelled
#: as a ``<kind>:<name>`` token because that is the only form the unified
#: theme parser accepts alongside ``element`` and ``lane``.
ARROW_STYLE_TARGET = "line:dependency"

#: Which edge each link type leaves and enters.  ``exit_dir`` and
#: ``entry_dir`` are +1 for the right side and -1 for the left, where
#: ``entry_dir`` is the side the arrow *approaches from*.
_ANCHORS: dict[str, tuple[str, int, str, int]] = {
    "FS": ("right", +1, "left", -1),
    "SS": ("left", -1, "left", -1),
    "FF": ("right", +1, "right", +1),
    "SF": ("right", +1, "left", +1),
}


@dataclass(frozen=True)
class RowAnchor:
    """Where a drawn row's mark sits, for arrows to attach to.

    Attributes:
        left: Left edge of the bar, bracket or glyph.
        right: Right edge of the same.
        y: Vertical center to enter and leave at.
    """

    left: float
    right: float
    y: float

    def edge(self, side: str) -> float:
        return self.right if side == "right" else self.left


@dataclass(frozen=True)
class ArrowRoute:
    """An orthogonal leader: its SVG path plus where it starts and ends.

    ``head_dir`` is retained for callers that need to know which way the
    arrow travels, but the drawn arrowhead orients itself from the path
    tangent rather than from this value.
    """

    path_d: str
    points: list[tuple[float, float]]
    head_dir: int  # +1 when the head points right, -1 when left

    @property
    def tip(self) -> tuple[float, float]:
        return self.points[-1]

    @property
    def tail(self) -> tuple[float, float]:
        return self.points[0]


@dataclass(frozen=True)
class Dependency:
    """One resolved link, ready to draw.

    ``predecessor_index`` is ``None`` when the predecessor is not on the
    chart at all; the renderer then draws an unnumbered stub (answer 27)
    rather than a full arrow.
    """

    successor_index: int
    predecessor_index: int | None
    link_type: str
    ref: str


@dataclass(frozen=True)
class CrossPageReference:
    """One numbered cross-page reference.

    A number belongs to one *link*: every task off the current page gets a
    number of its own.  An event that cannot reach three successors gets
    three numbers, drawn side by side at the end of its one stub, and each
    successor row carries only its own.

    Attributes:
        number: 1-based, unique within the chart.
        icon: Icon name for *number*, resolved against the configured
            families.
        source_index: Row of the event the stub is drawn from.
        target_index: Row that carries the icon in its reference column
            and bar.
    """

    number: int
    icon: str
    source_index: int
    target_index: int


def resolve_dependencies(rows: list, drawn_indices: set[int]) -> tuple[list[Dependency], list[DetailsException]]:
    """Turn every row's predecessor cell into drawable dependencies.

    Args:
        rows: All :class:`~visualizers.gantt.rows.GanttRow` values for the
            chart, drawn or not.
        drawn_indices: Row indices actually on this page.  A predecessor
            that exists but is not drawn is off-chart, not missing.

    Returns:
        ``(dependencies, exceptions)``.  Dependencies are produced for
        successors that are themselves drawn; everything that could not
        be resolved is reported in the run's details document.
    """
    by_source_id: dict[str, int] = {}
    for row in rows:
        source_id = str(row.event.source_id or "").strip()
        if source_id and source_id not in by_source_id:
            by_source_id[source_id] = row.index

    dependencies: list[Dependency] = []
    exceptions: list[DetailsException] = []

    for row in rows:
        if row.index not in drawn_indices:
            continue

        links, rejects = parse_links_with_rejects(row.event.predecessors)

        for token in rejects:
            exceptions.append(
                DetailsException(
                    visualizer="gantt",
                    kind=KIND_UNPARSEABLE_PREDECESSOR,
                    task=row.event.task_name,
                    detail=f"could not read {token!r}",
                )
            )

        for link in links:
            dependency, exception = _resolve_one(link, row, by_source_id, drawn_indices)
            if dependency is not None:
                dependencies.append(dependency)
            if exception is not None:
                exceptions.append(exception)

    return dependencies, exceptions


def _resolve_one(
    link: Link,
    row,
    by_source_id: dict[str, int],
    drawn_indices: set[int],
) -> tuple[Dependency | None, DetailsException | None]:
    """Resolve one link to a dependency, an exception, or both."""
    predecessor_index = by_source_id.get(link.ref)

    if predecessor_index is not None and predecessor_index in drawn_indices:
        return (
            Dependency(row.index, predecessor_index, link.type, link.ref),
            None,
        )

    # Drawn as a stub either way; only the reason differs.
    stub = Dependency(row.index, None, link.type, link.ref)

    if predecessor_index is None:
        return stub, DetailsException(
            visualizer="gantt",
            kind=KIND_UNRESOLVED_PREDECESSOR,
            task=row.event.task_name,
            detail=f"no task carries source_id {link.ref!r}",
        )

    return stub, DetailsException(
        visualizer="gantt",
        kind=KIND_OFFCHART_DEPENDENCY,
        task=row.event.task_name,
        detail=f"predecessor {link.ref!r} is not on this page",
    )


def icon_for_number(
    number: int,
    families: list[str],
    family_size: int,
    available: set[str] | None = None,
) -> str | None:
    """Icon name for a 1-based reference *number*, or None past the end.

    Families are consumed in order -- ``circle-`` 1-100, then
    ``darkcircle-`` 1-100, then ``square-`` 1-100 -- giving 300 references
    before numbering degrades (answer 1).

    Naming is padding-tolerant because the families disagree: ``circle-7``
    and ``square-7`` exist unpadded while ``darkcircle`` zero-pads its
    single digits (``darkcircle-07``).  Pass *available* (the icon cache's
    key set) to pick whichever spelling that family actually uses.
    """
    if number < 1 or family_size < 1:
        return None
    index = number - 1
    family_number = index // family_size
    if family_number >= len(families):
        return None

    prefix = families[family_number]
    within = index % family_size + 1
    candidates = (f"{prefix}{within}", f"{prefix}{within:02d}")
    if available is None:
        return candidates[0]
    for candidate in candidates:
        if candidate.lower() in available:
            return candidate
    return None


def assign_cross_page_references(
    dependencies: list[Dependency],
    same_page: Callable[[int, int], bool],
    families: list[str],
    family_size: int,
    available: set[str] | None = None,
) -> tuple[dict[tuple[int, int], CrossPageReference], list[Dependency]]:
    """Number the links whose two ends never share a page.

    Args:
        dependencies: Every resolved link in the chart.
        same_page: ``(row_a, row_b) -> bool`` — whether two rows are ever
            drawn together.  Pagination decides this, so it is a property
            of the chart rather than of one page.
        families: Icon-family prefixes, used in order.
        family_size: Numbers available per family.
        available: Icon names that actually exist, for padding tolerance.

    Returns:
        ``(references_by_link, unnumbered)`` — the numbered references
        keyed by ``(source_row, target_row)`` and numbered in that order,
        and the links that could not be numbered because they have no far
        end.
    """
    unnumbered = [d for d in dependencies if d.predecessor_index is None]

    links: set[tuple[int, int]] = set()
    for dependency in dependencies:
        source = dependency.predecessor_index
        if source is None or same_page(source, dependency.successor_index):
            continue
        # A repeated pair (e.g. FS and SS to the same task) is one link.
        links.add((source, dependency.successor_index))

    references: dict[tuple[int, int], CrossPageReference] = {}
    for number, (source, target) in enumerate(sorted(links), start=1):
        icon = icon_for_number(number, families, family_size, available)
        if icon is None:
            # Numbering exhausted: the remaining links stay unnumbered.
            break
        references[(source, target)] = CrossPageReference(
            number=number,
            icon=icon,
            source_index=source,
            target_index=target,
        )

    return references, unnumbered


#: How far past the nearer stub an open-ended vertical channel may sit, points.
_CHANNEL_REACH = 40.0

#: Clearance a vertical channel keeps from a bar it passes, in points.
_CHANNEL_MARGIN = 2.0

#: Spacing of candidate channel positions, in points.
_CHANNEL_STEP = 2.0


def _blocked(x: float, obstacles: Sequence[RowAnchor]) -> int:
    """How many obstacle bars a vertical run at *x* would cut through."""
    return sum(1 for o in obstacles if o.left - _CHANNEL_MARGIN <= x <= o.right + _CHANNEL_MARGIN)


def _pick_channel(lo: float, hi: float, near: float, obstacles: Sequence[RowAnchor]) -> float | None:
    """Closest x to *near* in ``[lo, hi]`` that clears every obstacle, else None."""
    if hi < lo:
        return None
    steps = int((hi - lo) / _CHANNEL_STEP)
    candidates = sorted({lo, hi, *(lo + i * _CHANNEL_STEP for i in range(steps + 1))}, key=lambda x: abs(x - near))
    for x in candidates:
        if not _blocked(x, obstacles):
            return x
    return None


def route_arrow(
    predecessor: RowAnchor,
    successor: RowAnchor,
    link_type: str,
    stub: float = DEFAULT_STUB,
    obstacles: Sequence[RowAnchor] = (),
    row_h: float = 0.0,
    entry_run: float | None = None,
    bar_h: float | None = None,
) -> ArrowRoute:
    """Route one arrow between two anchors using only horizontal and vertical runs.

    The preferred shape is out-down-in: a horizontal run out of the exit
    edge, one vertical run in a clear channel, and a horizontal run into
    the entry edge.  The channel is placed as close to the exit as
    *obstacles* (the bars of the rows the vertical run passes) allow.
    *entry_run* is the minimum length of the final straight run into the
    successor -- the renderer passes the arrowhead size.  *bar_h*, the
    drawn bar height, lets a start-to-start arrow begin on the lower left
    corner of the predecessor's bar instead of at its vertical centre.
    """
    exit_side, exit_dir, entry_side, entry_dir = _ANCHORS.get(link_type.upper(), _ANCHORS["FS"])

    exit_x = predecessor.edge(exit_side)
    entry_x = successor.edge(entry_side)
    y1, y2 = predecessor.y, successor.y
    if bar_h and link_type.upper() == "SS":
        y1 += bar_h / 2

    # The last horizontal run must be at least as long as the arrowhead so
    # the head sits on a straight segment and points squarely into the bar.
    exit_stub = exit_x + exit_dir * stub
    entry_stub = entry_x + entry_dir * max(stub, entry_run or 0.0)
    head_dir = -entry_dir

    def build(*xy: tuple[float, float]) -> ArrowRoute:
        points = [(exit_x, y1), *xy, (entry_x, y2)]
        return ArrowRoute(
            path_d=orthogonal_path(points),
            points=points,
            head_dir=head_dir,
        )

    if y1 == y2 and (entry_x - exit_x) * exit_dir > 0 and exit_dir == -entry_dir:
        return build()

    # Three segments: one vertical channel xa.  It must lie on the exit
    # side of the exit stub and on the approach side of the entry stub.
    lo, hi = -math.inf, math.inf
    for bound, direction in ((exit_stub, exit_dir), (entry_stub, entry_dir)):
        if direction > 0:
            lo = max(lo, bound)
        else:
            hi = min(hi, bound)
    if math.isinf(hi):
        hi = lo + _CHANNEL_REACH
    if math.isinf(lo):
        lo = hi - _CHANNEL_REACH
    # A finish-to-start arrow runs straight out of the finish edge and turns
    # down as late as it can, just short of the successor's start, so it
    # always arrives horizontally on the left side of the bar.
    near = entry_stub if link_type.upper() == "FS" else exit_stub
    xa = _pick_channel(lo, hi, near, obstacles)
    if xa is not None:
        return build((xa, y1), (xa, y2))

    # Five segments.  Stay straight along the predecessor's row to the
    # nearest clear column (the exit stub when none is), drop there, and
    # make the jog in the gap just above the successor, so nothing turns
    # down-and-back at the exit.
    step = 1.0 if y2 >= y1 else -1.0
    half = row_h / 2 if row_h > 0 else abs(y2 - y1) / 2 or 1.0
    gap_y = y2 - step * half
    reach = _CHANNEL_REACH * exit_dir
    xv = _pick_channel(*sorted((exit_stub, exit_stub + reach)), exit_stub, obstacles)
    if xv is None:
        xv = exit_stub
    return build(
        (xv, y1),
        (xv, gap_y),
        (entry_stub, gap_y),
        (entry_stub, y2),
    )


def orthogonal_path(points: Sequence[tuple[float, float]]) -> str:
    """``M`` the first point, ``L`` through the rest, dropping collinear joints."""
    kept = [points[0]]
    for i in range(1, len(points) - 1):
        (px, py), (cx, cy), (nx, ny) = kept[-1], points[i], points[i + 1]
        if (px == cx == nx) or (py == cy == ny):
            continue
        kept.append(points[i])
    kept.append(points[-1])
    return " ".join([_moveTo(list(kept[0])), *(_lineTo(list(p)) for p in kept[1:])])


def stub_route(successor: RowAnchor, length: float, stub: float = DEFAULT_STUB) -> ArrowRoute:
    """A short arrow into *successor* standing in for an off-chart predecessor.

    The renderer caps the far end with the off-chart icon (answer 27).
    """
    entry_x = successor.left
    tail = (entry_x - length - stub, successor.y)
    head = (entry_x, successor.y)
    return ArrowRoute(
        path_d=" ".join(
            [
                _moveTo(list(tail)),
                _lineTo(list(head)),
            ]
        ),
        points=[tail, head],
        head_dir=+1,
    )
