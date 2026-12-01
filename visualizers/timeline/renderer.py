"""
Timeline SVG renderer.

Renders a horizontal, date-scaled timeline with distinct point-event callouts
and duration bars aligned to start/end dates.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import arrow

from config import role_styles
from config.config import get_font_path
from config.role_styles import role_text
from config.styles import BoxStyle
from renderers.duration_bar import (
    bar_appearance,
    bar_content,
    bar_exceptions,
    bar_rows,
    draw_duration_bar,
    plan_bar,
    record_bar_notices,
    repeated_number,
    shows_event_notes,
)
from renderers.glyph_cache import get_ink_extents
from renderers.lines import draw_line
from renderers.svg_base import BaseSVGRenderer
from renderers.timescale import (
    AxisScale,
    Plan,
    ScaleContext,
    draw_axis_beside,
    draw_axis_edges,
    draw_vfills,
    draw_vlines,
    hidden_days,
    plan_axis_scale,
)
from renderers.today_line import draw_today
from shared.callouts import evaluate_callout_style, leader_ends, leader_style
from shared.data_models import Event
from shared.date_utils import format_arrow_date
from shared.duration_bar import BarStyle, bar_height
from shared.item_order import sort_events, sort_key_for_stable
from shared.orientation import Orientation, Side
from shared.palettes import effective_palettes, resolve_event_palette
from shared.rule_engine import StyleEngine, StyleResult
from shared.span import Frame
from shared.wbs_filter import wbs_group, wbs_group_colors, wbs_sort_key
from visualizers.timeline.labella_adapter import (
    layout_callouts as _labella_layout_callouts,
)
from visualizers.timeline.packing import pack_callouts as _pack_callouts

if TYPE_CHECKING:
    from config.config import CalendarConfig
    from shared.db_access import CalendarDB
    from visualizers.base import CoordinateDict

#: Breathing room between the top of the axis tick labels and the innermost
#: row of callout boxes.
_AXIS_LABEL_MARGIN = 2.0


def _timeline_style_rules(config: CalendarConfig) -> list:
    """The theme's conditional style rules, for the StyleEngine."""
    return role_styles.style_rules(config.theme_v3)


def _empty_scale() -> AxisScale:
    """An axis scale with no rows, for a renderer that has not planned one."""
    empty = Plan((), (), 0.0)
    return AxisScale({Side.PRIMARY: empty, Side.SECONDARY: empty}, {Side.PRIMARY: empty, Side.SECONDARY: empty})


@dataclass(frozen=True)
class TimelineCallout:
    """Point-in-time event callout placement.

    Coordinates are absolute SVG (Y-down). `x_dot` / `y_dot` mark the
    location of the dot on the axis line where the leader originates;
    `box_*` give the label rectangle; the leader between them is drawn by
    the shared line engine (see :func:`shared.callouts.leader_ends`).
    """

    event: Event
    color: str
    # Dot on the axis line (leader origin).
    x_dot: float
    y_dot: float
    # Label box.
    lane: int
    box_x: float
    box_y: float
    box_width: float
    box_height: float
    axis_origin: tuple[float, float] = (0.0, 0.0)
    orientation: Orientation = Orientation.HORIZONTAL
    #: Which side of the axis the label sits on.
    side: Side = Side.PRIMARY
    style: StyleResult | None = None
    #: False when packing found no room for the box. The leader is still
    #: drawn, capped with the theme's missing-box icon; nothing else is.
    placed: bool = True

    @property
    def x(self) -> float:
        """Backwards-compat alias for the dot x position (used by older
        renderer code paths that pre-date the orientation refactor)."""
        return self.x_dot


@dataclass(frozen=True)
class TimelineDuration:
    """Duration bar placement alongside the timeline axis.

    The bar's ends are exactly the positions of the event's start and end
    dates along the axis (``along_start`` / ``along_end``), so bars sharing
    a date share an edge; `lane` stacks away from the axis on `lane_side`.
    Those positions live in `start_x`/`end_x` on a horizontal axis and in
    `start_y`/`end_y` on a vertical one, where `start_x`/`end_x` hold the
    axis x.  `continues_left` / `continues_right` mean "starts before" /
    "ends after" the visible range, whichever way the axis runs.

    Across the axis the bar's near edge is `offset` from the axis and it is
    `thickness` deep, which holds `rows` rows of text.
    """

    event: Event
    color: str
    start_x: float
    end_x: float
    lane: int
    continues_left: bool = False
    continues_right: bool = False
    style: StyleResult | None = None
    orientation: Orientation = Orientation.HORIZONTAL
    start_y: float = 0.0
    end_y: float = 0.0
    # Which side of the axis this bar sits on: PRIMARY is above a horizontal
    # axis and right of a vertical one (see visualizers/timeline/axis.py).
    lane_side: Side = Side.SECONDARY
    rows: int = 1
    offset: float = 0.0
    thickness: float = 0.0

    @property
    def along_start(self) -> float:
        """The bar's start date's position along the axis (x or y)."""
        return self.start_y if self.orientation is Orientation.VERTICAL else self.start_x

    @property
    def along_end(self) -> float:
        """The bar's end date's position along the axis."""
        return self.end_y if self.orientation is Orientation.VERTICAL else self.end_x


class TimelineRenderer(BaseSVGRenderer):
    """Renderer for timeline visualization."""

    # Tokens pre-resolved once per render; see BaseSVGRenderer._populate_tokens.
    TOKEN_VISUALIZER = "timeline"
    TOKENS = (
        "text:event_name",
        "text:event_notes",
        "text:event_date",
        "text:duration_date",
        "text:label",
        "text:today_label",
        "line:axis",
        "line:today",
        "line:tick",
        "line:duration_bar",
        "line:grid",
        "icon:event",
        "icon:milestone",
    )

    #: Outermost ink drawn beside a vertical axis — tick dates, holiday
    #: marks, fiscal columns, timeband columns — tracked during the draw
    #: pass so ``--shrink`` does not crop what the layout never placed.
    #: ``None`` until something is drawn; reset per page.
    _axis_scale: AxisScale | None = None
    _top_band_y: float = 0.0
    _bottom_band_y: float = 0.0

    # NOTE: ``_callout_metrics`` is defined near the bottom of the file.
    # An earlier duplicate definition existed at this point pre-migration
    # (Python silently used the last one); removed during this migration
    # so the token-aware version is the single source of truth.

    @staticmethod
    def _ink_extents_pt(font_path: str | None, size: float) -> tuple[float, float]:
        """Ink height above and below the baseline, in points."""
        if not font_path or size <= 0:
            return size * 0.75, size * 0.22
        ascent, descent = get_ink_extents(font_path)
        return ascent * size, descent * size

    def _render_content(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        events: list,
        db: CalendarDB,
    ) -> tuple[int, list]:
        """Assemble the timeline page for either axis orientation.

        Sequence: compute axis geometry (horizontal or vertical) →
        labella callout layout for point events (`_layout_callouts`) and
        lane layout for durations → draw in layers: leader paths first
        (under everything), then durations, callout boxes, the axis with
        ticks/timebands, and finally the today marker.  Returns
        ``(0, [])`` — the timeline emits no overflow *page*; density is
        labella's problem, not pagination's.  (A duration bar fits what it
        can into its length — see :mod:`shared.duration_bar`.)
        """
        area_x, area_y, area_w, area_h = coordinates.get("TimelineArea", (0.0, 0.0, config.pageX, config.pageY))

        # Timeline is a continuous time axis — use the user-typed range so the
        # axis edges match the requested dates exactly. Fall back to the
        # weekend-style-adjusted range only when no user range was captured.
        user_start_str = getattr(config, "userstart", None) or config.adjustedstart
        user_end_str = getattr(config, "userend", None) or config.adjustedend
        start = arrow.get(user_start_str, "YYYYMMDD")
        end = arrow.get(user_end_str, "YYYYMMDD")
        if end < start:
            start, end = end, start

        orient = Orientation(config.theme_v3.timescale.axis.orientation)
        label_side = Side(config.theme_v3.timeline.label_side)
        # A vertical axis has two sides to spend, and the horizontal layout
        # spends its two on callouts above and bars below.  Mirror that by
        # default rather than stacking both on one side, where the bars end
        # up under the callout boxes.
        duration_side = self._duration_side(config, label_side)

        event_objs = [Event.from_dict(e) for e in events]
        self._number_counts = Counter(e.number_icon for e in event_objs if e.number_icon)
        self._load_icon_svg_cache(db)
        self._populate_tokens(config)
        resolve_event_palette(config, db)

        # The theme's timescale, planned for this axis.  Rows with a tick facet
        # and holiday rows sit beside the axis on their side; the rest are
        # bands at the outer edges of the content area: above and below a
        # horizontal chart, left and right of a vertical one.
        theme = config.theme_v3
        along0, along1 = (
            (area_x + area_w * 0.04, area_x + area_w * 0.96)
            if orient is Orientation.HORIZONTAL
            else (area_y + area_h * 0.04, area_y + area_h * 0.96)
        )
        scale_span = Frame.over_range(orient, start, end, along0, along1, 0.0, hide=hidden_days(config))
        scale = plan_axis_scale(theme, scale_span.span, ScaleContext(theme, config, db, event_objs))
        self._axis_scale = scale
        top_bands_h = scale.edge_low(scale_span)
        bottom_bands_h = scale.edge_high(scale_span)
        point_events, duration_events = self._split_events(config, event_objs)
        style_engine = StyleEngine(_timeline_style_rules(config))
        # One color per WBS group for the whole chart, so a phase's events,
        # milestones and bars match instead of each layout cycling its own
        # palette independently.
        group_colors = self._wbs_group_colors(config, list(point_events) + list(duration_events))
        for group, group_color in group_colors.items():
            self._note_color(group_color, group, "wbs group")

        # Compute the axis geometry for the chosen orientation. axis_origin
        # is the (x, y) where the 1-D idealPos=0 maps in absolute SVG. For
        # horizontal this is the left end of the axis; for vertical, the
        # top end. axis_length is the extent along the axis.
        if orient is Orientation.HORIZONTAL:
            axis_left = area_x + (area_w * 0.04)
            axis_right = area_x + (area_w * 0.96)
            inner_y = area_y + top_bands_h
            inner_h = max(1.0, area_h - top_bands_h - bottom_bands_h)
            if getattr(config, "includeevents", True):
                axis_y = inner_y + (inner_h * 0.44)
            else:
                # With --noevents only the bars and the tick dates share the
                # page: the axis goes to the edge the bars leave free, just
                # far enough in for its dates (see the vertical branch).
                clear_above = scale.beside_height(Side.PRIMARY) + 4.0
                clear_below = scale.beside_height(Side.SECONDARY) + 4.0
                if duration_side is Side.BOTH:
                    axis_y = max(
                        inner_y + clear_above, min(inner_y + (inner_h * 0.50), inner_y + inner_h - clear_below)
                    )
                elif duration_side is Side.PRIMARY:
                    axis_y = inner_y + inner_h - clear_below
                else:
                    axis_y = inner_y + clear_above
            axis_origin = (axis_left, axis_y)
            axis_length = axis_right - axis_left
            # End-of-axis coordinates for the line draw and downstream uses.
            axis_end = (axis_right, axis_y)
        else:
            axis_top = area_y + (area_h * 0.04)
            axis_bottom = area_y + (area_h * 0.96)
            # The band stacks claim the outer edges; the axis is placed in
            # what is left, exactly as the horizontal branch does with the
            # top and bottom of its area.
            inner_x = area_x + top_bands_h
            inner_w = max(1.0, area_w - top_bands_h - bottom_bands_h)
            # Pick the axis x so each populated side has room. With events
            # visible, callouts dominate the layout: keep the 44% bias that
            # leaves a wider label column. With --noevents the only
            # across-axis content is the duration lanes, so the axis goes by
            # where the bars went: centred when they split across both
            # sides, hard right when they stack to the left, hard left when
            # they stack to the right.
            if getattr(config, "includeevents", True):
                axis_x = inner_x + (inner_w * 0.44)
            elif duration_side is Side.BOTH:
                axis_x = inner_x + (inner_w * 0.50)
            elif duration_side is Side.SECONDARY:
                axis_x = inner_x + (inner_w * 0.90)
            else:
                axis_x = inner_x + (inner_w * 0.10)
            if not getattr(config, "includeevents", True):
                # The tick dates take the side the bars left free; keep the
                # axis far enough in for them, as the horizontal branch does
                # for the dates above its own axis.
                axis_x = max(axis_x, inner_x + scale.beside_height(Side.SECONDARY) + 4.0)
                axis_x = min(axis_x, inner_x + inner_w - scale.beside_height(Side.PRIMARY) - 4.0)
            axis_origin = (axis_x, axis_top)
            axis_length = axis_bottom - axis_top
            axis_end = (axis_x, axis_bottom)
            # Legacy locals so the horizontal-only feature blocks below can
            # safely no-op when checked.
            axis_left = axis_x
            axis_right = axis_x
            axis_y = axis_top

        # Room one side of the axis has for its stack of callout rows. The
        # axis sits at 44% of the content area, so the near side is the
        # smaller of the two — using it bounds both sides safely.
        # A box stroked exactly on the page edge loses half its border to
        # the clip, so the bounds are inset by half the stroke.
        _edge_inset = config.get_box_style("ec-callout-box").stroke_width / 2.0
        if orient is Orientation.HORIZONTAL:
            room_low = max(0.0, axis_y - (area_y + top_bands_h))
            room_high = max(0.0, (area_y + area_h - bottom_bands_h) - axis_y)
            label_bounds = (area_x + _edge_inset, area_x + area_w - _edge_inset)
        else:
            room_low = max(0.0, axis_origin[0] - (area_x + top_bands_h))
            room_high = max(0.0, (area_x + area_w - bottom_bands_h) - axis_origin[0])
            label_bounds = (area_y + _edge_inset, area_y + area_h - _edge_inset)
        callout_room = self._callout_room(orient, label_side, room_low, room_high)
        frame = Frame.over_range(
            orient,
            start,
            end,
            axis_origin[1] if orient is Orientation.VERTICAL else axis_left,
            axis_end[1] if orient is Orientation.VERTICAL else axis_right,
            axis_origin[0] if orient is Orientation.VERTICAL else axis_y,
            hide=hidden_days(config),
        )

        callouts = self._layout_callouts(
            config,
            point_events,
            start,
            end,
            axis_origin=axis_origin,
            axis_length=axis_length,
            orientation=orient,
            side=label_side,
            # Rows past the edge of the drawable area carry labels nobody
            # can read, so the layout stops buying them there. Under
            # --shrink there is no such edge — the viewBox is grown to
            # whatever the layout needs — so the stack goes as deep as it
            # likes, the same licence the duration lanes get below.
            max_extent=None if config.shrink_to_content else callout_room,
            # A box that runs off the paper is a box the reader loses the
            # end of, so placement is bounded by the page, not the axis.
            label_bounds=label_bounds,
            group_colors=group_colors,
            style_engine=style_engine,
        )
        # How far from the axis each side's bars may reach before they leave
        # the paper — the axis is not centred, so each side has its own room.
        # None under --shrink: the viewBox is grown to whatever the bars
        # need, so every lane is drawn however deep the stack goes.
        if orient is Orientation.HORIZONTAL:
            duration_rooms = {
                Side.PRIMARY: max(0.0, axis_y - (area_y + top_bands_h)),
                Side.SECONDARY: max(0.0, (area_y + area_h - bottom_bands_h) - axis_y),
            }
        else:
            duration_rooms = {
                Side.PRIMARY: max(0.0, area_x + area_w - axis_origin[0]),
                Side.SECONDARY: max(0.0, axis_origin[0] - area_x),
            }

        durations = self._layout_durations(
            config,
            duration_events,
            frame,
            duration_side,
            style_engine,
            group_colors=group_colors,
            rooms=None if config.shrink_to_content else duration_rooms,
        )

        _horizontal = orient is Orientation.HORIZONTAL
        # The band stacks hug the content: one row gap past the outermost
        # callout or bar on each side (above and below a horizontal chart,
        # left and right of a vertical one), instead of sitting at the page
        # edge with blank space between them and the events.
        half_stroke = config.get_box_style("ec-callout-box").stroke_width / 2.0
        if _horizontal:
            page_lo, page_hi = area_y, area_y + area_h
            reach_lo, reach_hi = scale.beside_height(Side.PRIMARY), scale.beside_height(Side.SECONDARY)
        else:
            page_lo, page_hi = area_x, area_x + area_w
            reach_lo, reach_hi = scale.beside_height(Side.SECONDARY), scale.beside_height(Side.PRIMARY)
        band_top, band_bottom = page_lo, page_hi
        if callouts or durations:
            lowest_coord = frame.cross - reach_lo
            highest_coord = frame.cross + reach_hi
            for callout in callouts:
                if _horizontal:
                    box_lo, box_hi = callout.box_y, callout.box_y + callout.box_height
                else:
                    box_lo, box_hi = callout.box_x, callout.box_x + callout.box_width
                lowest_coord = min(lowest_coord, box_lo - half_stroke)
                highest_coord = max(highest_coord, box_hi + half_stroke)
            for duration in durations:
                near, thickness, sign = self._duration_bar_across(config, duration, frame)
                bar_lo, bar_hi = (near, near + thickness) if sign > 0 else (near - thickness, near)
                lowest_coord = min(lowest_coord, bar_lo)
                highest_coord = max(highest_coord, bar_hi)
            gap = self._row_gap(config)
            if top_bands_h > 0:
                band_top = lowest_coord - gap - top_bands_h
                if not config.shrink_to_content:
                    band_top = max(band_top, page_lo)
            if bottom_bands_h > 0:
                band_bottom = highest_coord + gap + bottom_bands_h
                if not config.shrink_to_content:
                    band_bottom = min(band_bottom, page_hi)
        self._top_band_y = band_top
        self._bottom_band_y = band_bottom

        # Column fills and lines of the timescale rows, down the chart between the two stacks.
        cross_lo, cross_hi = band_top + top_bands_h, band_bottom - bottom_bands_h
        for side in (Side.PRIMARY, Side.SECONDARY):
            for stack in (scale.edge[side], scale.beside[side]):
                draw_vfills(self, stack, frame, cross_lo, cross_hi)
                draw_vlines(self, stack, frame, cross_lo, cross_hi)

        # Pass 1: leaders under everything else.
        for callout in callouts:
            ends = leader_ends(
                (callout.x_dot, callout.y_dot),
                (callout.box_x, callout.box_y, callout.box_width, callout.box_height),
                callout.side,
                orient,
            )
            spec = leader_style(config.theme_v3, callout.side, callout.style.leader_override if callout.style else None)
            draw_line(
                self,
                spec,
                ends.start,
                ends.end,
                start_heading=ends.start_heading,
                end_heading=ends.end_heading,
                css_class="ec-callout-leader",
            )

        def _duration_room(item: TimelineDuration) -> float | None:
            return None if config.shrink_to_content else duration_rooms[item.lane_side]

        for duration in durations:
            with self._event_scope(duration.event):
                self._draw_duration_connectors(config, duration, frame, _duration_room(duration))

        # Main axis line. Vertical orientation: line runs (axis_x, axis_top)
        # → (axis_x, axis_bottom).
        draw_line(self, config.theme_v3.lines.axis, axis_origin, axis_end, css_class="ec-axis-line")

        # Rows beside the axis (ticks, holiday marks) sit just off the line.
        draw_axis_beside(self, theme, scale, frame)

        draw_today(self, theme, frame, band_top, band_bottom)

        # Pass 2: draw all boxes, markers, and text on top.
        for callout in callouts:
            with self._event_scope(callout.event):
                self._draw_callout(config, callout, axis_y)
        for duration in durations:
            with self._event_scope(duration.event):
                self._draw_duration(config, duration, frame, _duration_room(duration))

        # Edge bands: the first stack above a horizontal chart (left of a vertical one),
        # the second below it (right of it), each read in coordinate order.
        draw_axis_edges(self, scale, frame, band_top, band_bottom)

        # After all content is laid out, tighten the SVG viewBox to the actual
        # rendered extent. _shrink_drawing_to_content() runs before
        # _render_content() and uses only the coordinate dict, so it cannot see
        # the dynamic callout / duration row positions computed here. Override
        # the viewBox directly now that all bounds are known.
        if config.shrink_to_content:
            tight = self._actual_content_bounds(
                config,
                frame,
                callouts,
                durations,
                axis_left,
                axis_right,
                axis_y,
                area_x,
                area_y,
                area_w,
                area_h,
            )
            coordinates["TimelineArea"] = tight
            tx, ty, tw, th = tight
            self.drawing.view_box = (tx, ty, tw, th)
            self.drawing.width = tw
            self.drawing.height = th
            self._content_bbox_svg = (tx, ty, tx + tw, ty + th)

        # Timeline view does not use overflow pages.
        return 0, []

    def _actual_content_bounds(
        self,
        config: CalendarConfig,
        frame: Frame,
        callouts: list[TimelineCallout],
        durations: list[TimelineDuration],
        axis_left: float,
        axis_right: float,
        axis_y: float,
        area_x: float,
        area_y: float,
        area_w: float,
        area_h: float = 0.0,
    ) -> tuple[float, float, float, float]:
        """
        Compute the tight bounding box (SVG space) of all rendered timeline content.

        Returns (x, y, w, h) suitable for replacing coordinates["TimelineArea"].
        """
        # Seed bounds with the axis line and the rows beside it (ticks, holiday marks),
        # which reach out on their own side of it.
        scale = self._axis_scale or _empty_scale()
        reach_low = scale.beside_height(Side.SECONDARY if frame.vertical else Side.PRIMARY)
        reach_high = scale.beside_height(Side.PRIMARY if frame.vertical else Side.SECONDARY)
        half = config.theme_v3.lines.axis.width / 2.0
        if frame.vertical:
            min_x, max_x = frame.cross - reach_low - half, frame.cross + reach_high + half
            min_y, max_y = frame.along0, frame.along1
        else:
            min_x, max_x = axis_left, axis_right
            min_y, max_y = axis_y - reach_low - half, axis_y + reach_high + half

        # Callouts extend above axis_y (box_y is the SVG top of the box), and
        # along the axis as well: a packed box starts on its own date and runs
        # a full box-width from there, so the last one reaches the axis end.
        # Half the box's stroke sits outside its rect, so count that too or
        # the final border is shaved off by the viewBox.
        half_stroke = config.get_box_style("ec-callout-box").stroke_width / 2.0
        for callout in callouts:
            min_y = min(min_y, callout.box_y - half_stroke)
            max_y = max(max_y, callout.box_y + callout.box_height + half_stroke)
            min_x = min(min_x, callout.box_x - half_stroke)
            max_x = max(max_x, callout.box_x + callout.box_width + half_stroke)

        icon_size = self._duration_base_style(config).icon_size
        for dur in durations:
            near, thickness, sign = self._duration_bar_across(config, dur, frame)
            lo, hi = (near, near + thickness) if sign > 0 else (near - thickness, near)
            # An icon longer than its bar reaches past both ends of it.
            overhang = max(0.0, (icon_size - (dur.along_end - dur.along_start)) / 2.0)
            if frame.vertical:
                min_x = min(min_x, lo)
                max_x = max(max_x, hi)
                min_y = min(min_y, dur.start_y - overhang)
                max_y = max(max_y, dur.end_y + overhang)
            else:
                min_x = min(min_x, dur.start_x - overhang)
                max_x = max(max_x, dur.end_x + overhang)
                min_y = min(min_y, lo)
                max_y = max(max_y, hi)

        # Extend bounds for the edge bands (only when present).
        if frame.vertical:
            if scale.edge_low(frame) > 0:
                min_x = min(min_x, self._top_band_y)
            if scale.edge_high(frame) > 0:
                max_x = max(max_x, self._bottom_band_y)
        else:
            if scale.edge_low(frame) > 0:
                min_y = min(min_y, self._top_band_y)
            if scale.edge_high(frame) > 0:
                max_y = max(max_y, self._bottom_band_y)

        x = min(axis_left, min_x)
        w = max(axis_right, max_x) - x

        # Y: min_y is SVG top, max_y is SVG bottom
        y = min_y
        h = max(1.0, max_y - min_y)

        return (round(x, 2), round(y, 2), round(w, 2), round(h, 2))

    @staticmethod
    def _row_gap(config: CalendarConfig) -> float:
        """The theme's ``timeline.events.row_gap``: the gap between rows of events."""
        from visualizers.timeline.packing import _row_gap

        return float(_row_gap(config))

    @staticmethod
    def _split_events(
        config: CalendarConfig,
        events: list[Event],
    ) -> tuple[list[Event], list[Event]]:
        """Split into (point_events, duration_events), honoring the
        --noevents / --nodurations content filters."""
        point_events: list[Event] = []
        duration_events: list[Event] = []

        for event in events:
            if event.is_duration:
                if config.includedurations:
                    duration_events.append(event)
            else:
                if config.includeevents:
                    point_events.append(event)

        return point_events, duration_events

    def _layout_callouts(
        self,
        config: CalendarConfig,
        events: list[Event],
        start: arrow.Arrow,
        end: arrow.Arrow,
        *,
        axis_origin: tuple[float, float],
        axis_length: float,
        orientation: Orientation,
        side: Side,
        max_extent: float | None = None,
        label_bounds: tuple[float, float] | None = None,
        group_colors: dict[str, str] | None = None,
        style_engine: StyleEngine | None = None,
    ) -> list[TimelineCallout]:
        """Place point-event callouts using the labella VPSC algorithm.

        Delegates label-position optimization to the vendored labella
        primitives (`vendor/labella/`). For each event, returns a
        `TimelineCallout` carrying both the axis dot position and the
        post-VPSC label box position, plus the bezier leader path in
        axis-local coordinates.

        Events whose start date falls outside the user-requested range
        (or that fail to parse) are dropped.
        """
        if not events:
            return []

        # User-range filtering — matches the legacy behavior so events
        # outside the requested window don't get drawn even though the
        # axis itself spans the rendered range.
        user_start = self._safe_day(config.userstart, fallback=start) if config.userstart else start
        user_end = self._safe_day(config.userend, fallback=end) if config.userend else end

        # Filter events to the user-requested window and assign palette
        # colors in chronological order BEFORE labella runs, so colour
        # assignment is independent of the layout algorithm.
        in_range: list[Event] = []
        for ev in events:
            day = self._safe_day(ev.start, fallback=start)
            if day.floor("day") < user_start.floor("day") or day.floor("day") > user_end.floor("day"):
                continue
            in_range.append(ev)
        if not in_range:
            return []

        ordered = sort_events(in_range, config.theme_v3.events.item_placement_order)

        group_colors = group_colors or {}
        group_depth = int(config.theme_v3.durations.wbs_group_depth)

        palette_primary = palette_secondary = self._palette_of(config)

        # Pre-resolve color + rule-engine style per event, keyed by identity
        # so the post-labella lookup is robust to reordering (Side.BOTH
        # partitions events into two groups).
        per_event: dict[int, tuple[str, StyleResult | None, int]] = {}
        for idx, event in enumerate(ordered):
            base_palette = palette_secondary if side is Side.SECONDARY else palette_primary
            group = wbs_group(event.wbs, group_depth) if group_colors else None
            color = (
                group_colors[group]
                if group is not None and group in group_colors
                else base_palette[idx % len(base_palette)]
            )
            sr = evaluate_callout_style(style_engine, event) if style_engine else None
            if sr is not None and sr.fill_color:
                color = sr.fill_color
            per_event[id(event)] = (color, sr, idx)

        # Build the date → axis-local position closure. axis_length spans
        # the entire date window; the labella adapter handles minPos/maxPos
        # clamping based on config.
        local_span = Frame.over_range(orientation, start, end, 0.0, axis_length, 0.0, hide=hidden_days(config)).span

        def pos_for_day(day: arrow.Arrow) -> float:
            return local_span.center(day.date())

        place = _pack_callouts if config.theme_v3.timeline.events.placement == "packed" else _labella_layout_callouts
        placements = place(
            ordered,
            axis_origin=axis_origin,
            axis_length=axis_length,
            orientation=orientation,
            side=side,
            config=config,
            pos_for_day=pos_for_day,
            # The tick dates are written between the axis and the first
            # row of callouts, whichever way the axis runs, so the row has
            # to start past them.  Zero when no labels will be drawn.
            min_layer_gap=self._beside_height(side),
            max_extent=max_extent,
            label_bounds=label_bounds,
        )

        # For Side.BOTH the secondary-side events get the secondary palette
        # — unless a WBS group already decided the color, which has to hold
        # on both sides of the axis or the group stops being one color.
        out: list[TimelineCallout] = []
        for p in placements:
            color, sr, _ = per_event[id(p.event)]
            out.append(
                TimelineCallout(
                    event=p.event,
                    color=color,
                    x_dot=p.x_dot,
                    y_dot=p.y_dot,
                    lane=p.layer,
                    box_x=p.x_label,
                    box_y=p.y_label,
                    box_width=p.label_w,
                    box_height=p.label_h,
                    axis_origin=p.axis_origin,
                    orientation=p.orientation,
                    side=p.side,
                    style=sr,
                    placed=getattr(p, "placed", True),
                )
            )

        return out

    @staticmethod
    def _palette_of(config: CalendarConfig) -> list[str]:
        """``palettes.event`` as colours (resolved at render start), else the event-name ink."""
        colors = effective_palettes(config.theme_v3.palettes).event
        return list(colors) if isinstance(colors, list) and colors else [role_text(config, "event_name").color]

    @staticmethod
    def _wbs_group_colors(config: CalendarConfig, events: Sequence[Event]) -> dict[str, str]:
        """One color per WBS group, shared by every item drawn on the chart.

        Events, milestones and duration bars are laid out separately but
        belong to one schedule, so a phase reads as a phase only if its
        colour is the same above and below the axis.  The map is therefore
        built once over all of them, in date order, so a group takes the
        palette entry its earliest item would have taken.

        ``palettes.event`` is the palette, for callouts and bars alike.

        Returns ``{}`` when grouping is off, which leaves each layout to its
        own per-item palette cycling.
        """
        depth = int(config.theme_v3.durations.wbs_group_depth)
        if depth <= 0:
            return {}

        palette = TimelineRenderer._palette_of(config)

        return wbs_group_colors(events, depth, palette)

    @staticmethod
    def _order_durations(
        config: CalendarConfig,
        events: list[Event],
        group_colors: dict[str, str] | None = None,
    ) -> tuple[list[Event], dict[int, str]]:
        """Order duration events and decide what color each one gets.

        Bars are grouped by the first ``timeline_wbs_group_depth``
        segments of their WBS, so ``NP.3.S1.4`` and ``NP.3.S2.1`` both land
        in ``NP.3``.  A group's bars sort together and take one color from
        the palette, which is what lets a phase read as a band without a
        legend.  Unnumbered bars form their own block after the numbered
        ones — interleaving them by date would scatter them through the
        hierarchy, the same reasoning the gantt's row ordering uses.

        Depth 0 turns grouping off: bars run in date order and the palette
        cycles per bar, as it did before grouping existed.

        ``group_colors`` is the chart-wide map from
        :py:meth:`_wbs_group_colors`, so a bar takes the same colour as the
        milestones and events in its phase.

        Returns ``(ordered_events, {id(event): color})``.
        """
        # A caller that lays bars out on their own — a test, or any future
        # path that skips _render_content — still gets grouped colors; the
        # map is only passed in so events and bars agree chart-wide.
        if not group_colors:
            group_colors = TimelineRenderer._wbs_group_colors(config, events)

        order = config.theme_v3.events.item_placement_order

        def item_key(event: Event) -> tuple:
            return sort_key_for_stable(event, order)

        depth = int(config.theme_v3.durations.wbs_group_depth)

        if depth > 0:
            groups = {id(e): wbs_group(e.wbs, depth) for e in events}
            ordered = sorted(
                events,
                key=lambda e: (
                    0 if groups[id(e)] else 1,
                    wbs_sort_key(groups[id(e)]),
                    # A group's rollups lead it, so the lane they take is
                    # known before the parts they summarise are placed and
                    # floored beneath it (_rollup_lane_floor). A rollup
                    # whose own code is a prefix of its parts' already led
                    # them; this also covers one whose code is not.
                    0 if e.rollup else 1,
                    wbs_sort_key(e.wbs),
                    item_key(e),
                ),
            )
        else:
            groups = {id(e): "" for e in events}
            ordered = sorted(events, key=item_key)

        colors: dict[int, str] = {}
        if depth > 0:
            for event in ordered:
                colors[id(event)] = group_colors.get(groups[id(event)], "")
        else:
            palette = TimelineRenderer._palette_of(config)
            for index, event in enumerate(ordered):
                colors[id(event)] = palette[index % len(palette)]

        return ordered, colors

    def _layout_durations(
        self,
        config: CalendarConfig,
        events: list[Event],
        frame: Frame,
        side: Side = Side.SECONDARY,
        style_engine: StyleEngine | None = None,
        group_colors: dict[str, str] | None = None,
        rooms: Mapping[Side, float] | None = None,
    ) -> list[TimelineDuration]:
        """Lay out duration bars in lanes beside the axis, on ``side``.

        Both ends of a bar are the positions of its dates and nothing else,
        so every bar starting on a given day shares an edge with the others
        and every bar ending on one shares the other — the alignment that
        lets a reader compare bars against the axis and against each other.
        A bar too short for its contents is not lengthened: the standard bar
        fits what it can into the length it has.  One shorter than its icon
        keeps the icon's room clear along its lane.  ``rooms`` is how far from
        the axis each side may reach, which decides each lane's row count
        (:py:meth:`_stack_lanes`); None leaves every lane the theme's rows.

        Chronologically sorted bars pack greedily into the first lane whose
        previous bar ends at least ``min_gap`` earlier; lanes stack away from
        the axis.  ``Side.BOTH`` alternates bars between the two sides by
        start date, each side keeping its own lanes.  Bars are clamped to the
        user-typed range with ``continues_left/right`` ("before"/"after")
        flagged for the continuation icons; events wholly outside the range
        are dropped.  Returns placement records only.
        """
        if not events:
            return []

        ordered, duration_colors = self._order_durations(config, events, group_colors)

        if side is Side.BOTH:
            # Chronological alternation mirrors how callouts split for
            # Side.BOTH; gives a balanced layout regardless of input order.
            return self._layout_durations(
                config,
                [e for i, e in enumerate(ordered) if i % 2 == 0],
                frame,
                Side.PRIMARY,
                style_engine,
                group_colors,
                rooms,
            ) + self._layout_durations(
                config,
                [e for i, e in enumerate(ordered) if i % 2 == 1],
                frame,
                Side.SECONDARY,
                style_engine,
                group_colors,
                rooms,
            )

        icon_size = self._duration_base_style(config).icon_size
        lane_last_end: list[float] = []
        # Lane each group's rollups reached, so the bars they summarise can
        # be kept further from the axis than their header is.
        rollup_floors: dict[str, int] = {}
        min_gap = max(10.0, (self._page_height if frame.vertical else self._page_width) * 0.01)

        out: list[TimelineDuration] = []

        # Compare to the user-typed range (not the weekend-adjusted range)
        # so events ending on an excluded weekend day are not flagged as
        # continuing past the visible diagram.
        start, end = frame.start, frame.end
        user_start = self._safe_day(config.userstart, fallback=start) if config.userstart else start
        user_end = self._safe_day(config.userend, fallback=end) if config.userend else end

        for event in ordered:
            start_day = self._safe_day(event.start, fallback=start)
            end_day = self._safe_day(event.end, fallback=start_day)
            if end_day < start_day:
                start_day, end_day = end_day, start_day

            # Skip events entirely outside the visible date range.
            if end_day.floor("day") < user_start.floor("day"):
                continue
            if start_day.floor("day") > user_end.floor("day"):
                continue

            a0 = frame.pos(start_day)
            a1 = frame.pos(end_day.shift(days=1))  # the bar covers its last day's whole cell

            overhang = max(0.0, (icon_size - (a1 - a0)) / 2.0)
            group = self._rollup_group(config, event)
            lane = self._place_span_in_lane(
                lane_last_end,
                a0 - overhang,
                a1 + overhang,
                min_gap,
                self._rollup_lane_floor(rollup_floors, group, event),
            )
            if group is not None and event.rollup:
                rollup_floors[group] = max(rollup_floors.get(group, -1), lane)
            color = duration_colors[id(event)]
            _sr = evaluate_callout_style(style_engine, event) if style_engine is not None else None
            if _sr is not None and _sr.fill_color:
                color = _sr.fill_color
            out.append(
                TimelineDuration(
                    event=event,
                    color=color,
                    start_x=frame.cross if frame.vertical else a0,
                    end_x=frame.cross if frame.vertical else a1,
                    lane=lane,
                    continues_left=start_day.floor("day") < user_start.floor("day"),
                    continues_right=end_day.floor("day") > user_end.floor("day"),
                    style=_sr,
                    orientation=frame.orientation,
                    start_y=a0 if frame.vertical else 0.0,
                    end_y=a1 if frame.vertical else 0.0,
                    lane_side=side,
                )
            )

        return self._stack_lanes(config, out, side, None if rooms is None else rooms[side])

    def _stack_lanes(
        self,
        config: CalendarConfig,
        bars: list[TimelineDuration],
        side: Side,
        limit: float | None,
    ) -> list[TimelineDuration]:
        """Give each lane its rows, thickness and distance from the axis.

        Lanes stack outward.  Each takes the theme's rows while it fits
        within ``limit`` of the axis, and one row otherwise; a lane that
        still does not fit is left past the limit for the drawing to report.
        """
        if not bars:
            return bars
        base = self._duration_base_style(config)
        requested = bar_rows(config, "timeline")
        styles = [bar_appearance(config, bar.style, bar.color).style for bar in bars]
        axis_gap = config.theme_v3.timeline.axis_gap
        if axis_gap is not None:
            # The one gap events use too: the theme's value, or the rows beside the axis if they need more.
            offset = max(float(axis_gap), self._beside_height(side))
        else:
            offset = max(config.theme_v3.timeline.duration_offset_y, self._min_duration_offset(base.date_size, side))
        lane_gap = max(config.theme_v3.timeline.duration_lane_gap_y, base.date_size * 0.9)

        placed = list(bars)
        for lane in range(max(bar.lane for bar in bars) + 1):
            members = [i for i, bar in enumerate(bars) if bar.lane == lane]
            in_lane = [styles[i] for i in members] or [base]
            rows = requested
            if rows == 2 and limit is not None and offset + max(bar_height(2, st) for st in in_lane) > limit:
                rows = 1
            for i in members:
                placed[i] = replace(bars[i], rows=rows, offset=offset, thickness=bar_height(rows, styles[i]))
            offset += max(bar_height(rows, st) for st in in_lane) + lane_gap
        return placed

    @staticmethod
    def _duration_base_style(config: CalendarConfig) -> BarStyle:
        """The sizes of a bar no style rule resizes."""
        return bar_appearance(config, None, "white").style

    @staticmethod
    def _place_span_in_lane(
        lane_last_end: list[float],
        start_x: float,
        end_x: float,
        min_gap: float,
        min_lane: int = 0,
    ) -> int:
        """First lane at or beyond ``min_lane`` with room for this span.

        ``min_lane`` is how a group's parts are kept outside the lanes its
        rollup claimed — see :py:meth:`_rollup_lane_floor`.  Lanes skipped
        because of it stay open for bars from other groups, so the floor
        costs depth only where it actually applies.
        """
        for lane in range(min_lane, len(lane_last_end)):
            if start_x >= (lane_last_end[lane] + min_gap):
                lane_last_end[lane] = end_x
                return lane

        # A floor past the end of the stack opens the lanes it skipped as
        # empty, not as used: another group's bar may still take them.
        while len(lane_last_end) < min_lane:
            lane_last_end.append(float("-inf"))
        lane_last_end.append(end_x)
        return len(lane_last_end) - 1

    @staticmethod
    def _rollup_group(config: CalendarConfig, event: Event) -> str | None:
        """The WBS group whose rollup outranks this bar, or ``None``.

        ``None`` when WBS grouping is off (``timeline_wbs_group_depth`` 0):
        bars then run in date order with no hierarchy to express, so there
        is no "same root WBS" for a rollup to lead.
        """
        depth = int(config.theme_v3.durations.wbs_group_depth)
        if depth <= 0:
            return None
        return wbs_group(event.wbs, depth)

    @staticmethod
    def _rollup_lane_floor(floors: dict[str, int], group: str | None, event: Event) -> int:
        """Lowest lane a bar may take, given its group's rollup.

        A rollup summarises the bars under it, so it has to read as their
        header: it sits nearer the axis than every other bar sharing its
        root WBS.  Greedy first-fit alone will not do that — a child that
        starts after the rollup's neighbours have ended happily reuses a
        lane the rollup could not reach — so the group's parts are floored
        one lane past whatever its rollups claimed.

        Rollups themselves are unfloored, and are ordered ahead of their
        group in :py:meth:`_order_durations`, so the floor is always known
        by the time the parts are placed.
        """
        if group is None or event.rollup:
            return 0
        return floors.get(group, -1) + 1

    @classmethod
    def _cell_baseline(
        cls,
        cell_top: float,
        cell_h: float,
        font_path: str | None,
        size: float,
    ) -> float:
        """Baseline that centres one line's ink in a cell.

        The 2x2 grid gives each line a band of its own, so a line is
        centred in its band rather than the four of them being centred
        together as one block.
        """
        ascent, descent = cls._ink_extents_pt(font_path, size)
        return cell_top + ((cell_h - (ascent + descent)) / 2.0) + ascent

    @classmethod
    def _cell_font_size(cls, cell_h: float, font_path: str | None, size: float) -> float:
        """``size``, capped so its ink fits the cell's height.

        Width is not consulted: a callout box is never stretched to its
        text, and over-wide text is compressed horizontally at draw time
        (``_draw_text(max_width=...)``) rather than shrunk, which keeps
        every box's four lines at a consistent size.
        """
        ascent, descent = cls._ink_extents_pt(font_path, 1.0)
        per_point = max(1e-6, ascent + descent)
        return max(4.0, min(size, cell_h / per_point))

    def _note_duration(self, item: TimelineDuration, color: str) -> None:
        """Record a drawn duration bar: its color, and whether it was clipped."""
        from renderers.details_record import DRAWN_PARTIAL

        note = self._details_note(item.event)
        if note is None:
            return
        style = item.style or StyleResult()
        note.assigned_color = color
        note.color_source = "style rule" if style.fill_color else "timeline palette"
        self._note_mark("bar", color)
        if item.continues_left or item.continues_right:
            note.continues_before = note.continues_before or item.continues_left
            note.continues_after = note.continues_after or item.continues_right
            note.mark_drawn(DRAWN_PARTIAL)

    def _note_lane_clipped(self, item: TimelineDuration) -> None:
        """Report a bar whose lane ran past the page, so it was not drawn."""
        from renderers.details_record import DRAWN_NO, KIND_LANE_CLIPPED

        self._note_exception(
            KIND_LANE_CLIPPED,
            item.event.task_name or "",
            str(item.event.start)[:8],
            start=str(item.event.start)[:8],
            end=str(item.event.end)[:8],
            detail="its lane runs past the page; only the leader is drawn",
            event=item.event,
        )
        self._note_drawn(item.event, DRAWN_NO)

    def _draw_callout(
        self,
        config: CalendarConfig,
        item: TimelineCallout,
        axis_y: float,
    ) -> None:
        """Draw one placed callout: the axis dot, the label box, and the
        box's contents.

        A callout whose box found no room (packed placement, page full)
        draws its dot and the theme's missing-box icon at the end of its
        leader, and nothing else — the same treatment a duration bar past
        its limit gets in :py:meth:`_draw_duration_connectors`.

        The leader path itself was drawn in ``_render_content``'s underlay
        pass, so it runs beneath every box rather than over the ones it
        crosses.  ``axis_y`` is retained for backwards compatibility;
        ``item.x_dot`` / ``item.y_dot`` already account for orientation.
        """
        # Always draw a plain circle on the axis — icons go in the label box.
        self._draw_timeline_marker(
            config,
            x=item.x_dot,
            y=item.y_dot,
            color=item.color,
            icon_name=None,
        )

        if not item.placed:
            self._draw_missing_box_marker(
                config,
                item.box_x,
                item.box_y,
                max(8.0, float(config.theme_v3.icons.event.size or 8.0)),
                item.color,
            )
            from renderers.details_record import DRAWN_PARTIAL, KIND_LABEL_UNPLACED

            self._note_exception(
                KIND_LABEL_UNPLACED,
                item.event.task_name or "",
                str(item.event.start)[:8],
                detail="no room for its label box; only the axis dot is drawn",
                event=item.event,
            )
            self._note_drawn(item.event, DRAWN_PARTIAL)
            return

        _callout_style = config.get_box_style("ec-callout-box")
        _sr = item.style or StyleResult()
        rect_kwargs = _sr.rect_overrides(
            fill=item.color,
            fill_opacity=_callout_style.fill_opacity,
            stroke=item.color,
            stroke_width=_callout_style.stroke_width,
            stroke_opacity=_callout_style.stroke_opacity,
            stroke_dasharray=_callout_style.stroke_dasharray or None,
        )
        self._draw_rect(
            item.box_x,
            item.box_y,
            item.box_width,
            item.box_height,
            css_class="ec-callout-box",
            **rect_kwargs,
        )
        self._draw_callout_contents(config, item, _sr)
        note = self._details_note(item.event)
        if note is not None:
            note.assigned_color = item.color
            note.color_source = "style rule" if _sr.fill_color else "timeline palette"
            note.mark_drawn()

    def _draw_callout_contents(
        self,
        config: CalendarConfig,
        item: TimelineCallout,
        _sr: StyleResult,
    ) -> None:
        """Fill a callout box's two columns of two rows.

        The box is divided once, into a narrow leading column carrying the
        icon over the start date and a wide one carrying the name over the
        notes.  ``timeline_events.icon_column_ratio`` sets the split (15%
        by default) and ``inner_pad`` keeps a border clear on all four
        sides, so nothing is drawn on or outside the box's own stroke.

        Every line is measured against its own cell and compressed to it.
        Nothing here resizes the box: the theme's width and height are the
        box, and the text yields.
        """
        pad = max(0.0, float(config.theme_v3.timeline.events.inner_pad or 0.0))
        inner_x = item.box_x + pad
        inner_y = item.box_y + pad
        inner_w = max(1.0, item.box_width - 2.0 * pad)
        inner_h = max(1.0, item.box_height - 2.0 * pad)

        ratio = min(0.9, max(0.02, float(config.theme_v3.timeline.events.icon_column_ratio)))
        col1_w = inner_w * ratio
        col2_w = inner_w - col1_w
        row_h = inner_h / 2.0
        col2_x = inner_x + col1_w
        row2_y = inner_y + row_h

        title_size, notes_size, date_size = self._callout_metrics(config)

        _name_style = config.get_text_style("ec-event-name")
        _notes_style = config.get_text_style("ec-event-notes")
        tk_name = self._tk("text:event_name")
        tk_notes = self._tk("text:event_notes")
        name_font_default = tk_name.get("font") or _name_style.font
        notes_font_default = tk_notes.get("font") or _notes_style.font

        event_text_color = tk_name.get("color") or _name_style.color or item.color
        name_font, _, name_color, name_opacity = _sr.text_override(
            "event_name",
            font=name_font_default,
            color=event_text_color,
            opacity=_name_style.opacity,
        )
        notes_font, _, notes_color, notes_opacity = _sr.text_override(
            "event_notes",
            font=notes_font_default,
            color=(tk_notes.get("color") or _notes_style.color or event_text_color),
            opacity=_notes_style.opacity,
        )
        name_path = self._safe_font_path(name_font)
        notes_path = self._safe_font_path(notes_font)

        # Column 1, row 1: the icon, centred in its cell and sized to
        # whichever of the cell's two dimensions is tighter.
        icon_to_draw = _sr.icon if _sr.icon is not None else item.event.icon
        if icon_to_draw and self._resolve_icon_svg(icon_to_draw):
            icon_size = max(1.0, min(col1_w, row_h))
            self._draw_icon_svg(
                icon_to_draw,
                inner_x + (col1_w / 2.0),
                self._icon_baseline(inner_y + (row_h / 2.0), icon_size),
                icon_size,
                anchor="middle",
                color=_sr.icon_color or event_text_color,
                css_class="ec-event-icon",
                box_token=("box:milestone" if getattr(item.event, "milestone", False) else "box:event"),
                box_ctx=self._event_ctx(item.event),
            )

        # Column 2, row 1: the name.
        fitted_name = self._cell_font_size(row_h, name_path, title_size)
        self._draw_text(
            col2_x,
            self._cell_baseline(inner_y, row_h, name_path, fitted_name),
            item.event.task_name or "(untitled)",
            name_font,
            fitted_name,
            fill=name_color,
            fill_opacity=name_opacity,
            max_width=col2_w,
            css_class="ec-event-name",
        )

        # Column 2, row 2: the notes.
        notes = (item.event.notes or "").strip()
        if notes and shows_event_notes(config, "timeline"):
            fitted_notes = self._cell_font_size(row_h, notes_path, notes_size)
            self._draw_text(
                col2_x,
                self._cell_baseline(row2_y, row_h, notes_path, fitted_notes),
                notes,
                notes_font,
                fitted_notes,
                fill=notes_color,
                fill_opacity=notes_opacity,
                max_width=col2_w,
                css_class="ec-event-notes",
            )

        # Column 1, row 2: the start date, under the icon.
        date_label = self._callout_date_label(config, item)
        if not date_label:
            return
        _event_date_style = config.get_text_style("ec-event-date")
        tk_event_date = self._tk("text:event_date")
        date_font, _, date_color, date_opacity = _sr.text_override(
            "event_date",
            font=(_event_date_style.font or tk_event_date.get("font")),
            color=(_event_date_style.color or tk_event_date.get("color") or event_text_color),
            opacity=self._tk_opacity("text:event_date", _event_date_style),
        )
        date_path = self._safe_font_path(date_font)
        fitted_date = self._cell_font_size(row_h, date_path, date_size)
        self._draw_text(
            inner_x,
            self._cell_baseline(row2_y, row_h, date_path, fitted_date),
            date_label,
            date_font,
            fitted_date,
            fill=date_color,
            fill_opacity=date_opacity,
            anchor="start",
            max_width=col1_w,
            css_class="ec-event-date",
        )

    def _duration_bar_across(
        self, config: CalendarConfig, item: TimelineDuration, frame: Frame
    ) -> tuple[float, float, float]:
        """``(near, thickness, sign)`` for one bar, across the axis.

        ``near`` is the bar's edge nearest the axis and ``sign`` the
        direction its lanes stack in (see :py:meth:`Frame.sign`), so the
        far edge is ``near + sign * thickness``.  The connector, the bar and
        the --shrink bounds all place the bar from here.
        """
        sign = frame.sign(item.lane_side)
        return frame.cross + sign * item.offset, item.thickness, sign

    @staticmethod
    def _duration_fits(bar_far_edge: float, limit: float | None) -> bool:
        """True when a bar's far edge is inside the drawable area.

        ``limit`` is None whenever nothing constrains the band — no page
        bound was supplied, or --shrink is growing the page to fit the
        content, in which case every bar is drawn however deep the stack
        goes.
        """
        return limit is None or bar_far_edge <= limit

    def _draw_missing_box_marker(
        self,
        config: CalendarConfig,
        x: float,
        y: float,
        size: float,
        color: str,
    ) -> None:
        """Mark a leader whose box ran out of room with the missing icon.

        Without it the leader still gets drawn and simply runs off the page,
        which reads as a line pointing at a bar that is not there.  The glyph
        is the theme's ``base.default_missing_icon``; a theme that leaves it
        unset gets a leader that stops at the edge and nothing else, which is
        still better than one that leaves the paper.
        """
        icon = config.theme_v3.icons.missing.name
        if not icon:
            return
        configured = config.theme_v3.icons.missing.size
        if configured and configured > 0:
            size = float(configured)
        self._draw_icon_svg(
            str(icon),
            x,
            self._icon_baseline(y, size),
            size,
            anchor="middle",
            color=color,
            css_class="ec-overflow-icon",
        )

    def _draw_duration_connectors(
        self,
        config: CalendarConfig,
        item: TimelineDuration,
        frame: Frame,
        limit: float | None = None,
    ) -> None:
        """Draw the aligner line from the axis to the duration bar.

        Start edge only.  Both edges stand on real dates (see
        :py:meth:`_layout_durations`), but one leader is enough to tie a lane
        deep off the axis back to it, and a second would cross every bar
        stacked between the two edges.

        ``limit`` is how far from the axis the bar's side may reach.  A lane
        past it gets a leader that stops at the edge and ends in the theme's
        missing-box icon, instead of one running off the page toward a bar
        nobody drew.
        """
        near, thickness, sign = self._duration_bar_across(config, item, frame)
        fits = self._duration_fits(abs(near + sign * thickness - frame.cross), limit)
        end = near if fits or limit is None else frame.cross + sign * (limit - thickness)
        _dur_bar_style = config.get_line_style("ec-duration-bar")
        x1, y1 = frame.xy(item.along_start, frame.cross)
        x2, y2 = frame.xy(item.along_start, end)
        self._draw_line(
            x1,
            y1,
            x2,
            y2,
            stroke=item.color,
            stroke_width=0.9,
            stroke_opacity=_dur_bar_style.opacity,
            stroke_dasharray=_dur_bar_style.dasharray or None,
            css_class="ec-connector",
        )
        if not fits:
            mx, my = frame.xy(item.along_start, end + sign * (thickness / 2.0))
            self._draw_missing_box_marker(config, mx, my, thickness, item.color)

    def _draw_duration(
        self,
        config: CalendarConfig,
        item: TimelineDuration,
        frame: Frame,
        limit: float | None = None,
    ) -> None:
        """Draw one placed duration as the standard duration bar, with its
        start marker on the axis, and report what the bar could not show.

        A bar whose lane falls past ``limit`` (distance from the axis) is not
        drawn at all — its leader carries the missing-box icon instead (see
        :py:meth:`_draw_duration_connectors`), which says more than a bar
        printed off the edge of the paper.
        """
        near, thickness, sign = self._duration_bar_across(config, item, frame)
        if not self._duration_fits(abs(near + sign * thickness - frame.cross), limit):
            self._note_lane_clipped(item)
            return

        across_lo = near if sign > 0 else near - thickness
        along_lo = item.along_start
        length = max(1.0, item.along_end - along_lo)

        rule = item.style or StyleResult()
        appearance = bar_appearance(config, rule, item.color)
        content = bar_content(
            config,
            item.event,
            continues_before=item.continues_left,
            continues_after=item.continues_right,
            icon=rule.icon if rule.icon is not None else item.event.icon,
            number_icon=item.event.number_icon,
        )
        plan = plan_bar(config, content, appearance, length, item.rows, orientation=frame.orientation)
        self._note_duration(item, appearance.box["fill"])
        draw_duration_bar(
            self, config, plan, appearance, *frame.rect(along_lo, length, across_lo, thickness), event=item.event
        )

        # Start marker on the main axis.  The end date gets none: the bar's
        # own far end already stands on it, and a dot out on the axis with no
        # leader running to the bar belongs to no bar in particular once
        # several lanes share the day.
        _marker_style = self._marker_box_style(config)
        marker_fill = rule.fill_color if rule.fill_color is not None else item.color
        marker_stroke = rule.stroke_color if rule.stroke_color is not None else _marker_style.stroke
        self._draw_circle(
            *frame.xy(along_lo, frame.cross),
            radius=max(2.7, config.theme_v3.events.marker.radius * 0.8),
            fill=marker_fill,
            stroke=marker_stroke,
            stroke_width=max(0.6, _marker_style.stroke_width * 0.8),
        )

        requested = bar_rows(config, "timeline")
        notices = bar_exceptions(plan, content, requested)
        repeated = repeated_number(plan, content, getattr(self, "_number_counts", {}))
        record_bar_notices(self, item.event, [*notices, repeated] if repeated else notices)

    def _draw_timeline_marker(
        self,
        config: CalendarConfig,
        x: float,
        y: float,
        color: str,
        icon_name: str | None,
    ) -> None:
        """Draw default filled circle marker or icon-in-circle marker."""
        radius = max(2.5, config.theme_v3.events.marker.radius)

        # Resolve effective icon: fall back to "position-align" (red) when the
        # requested icon name exists but is not found in the icon table.
        effective_icon = icon_name
        effective_color = color
        if icon_name and self._resolve_icon_svg(icon_name) is None:
            effective_icon = "position-align"
            effective_color = config.theme_v3.icons.missing.color

        icon_found = self._resolve_icon_svg(effective_icon) is not None

        _marker_style = self._marker_box_style(config)
        if icon_found:
            self._draw_circle(
                x,
                y,
                radius=radius,
                fill="none",
                stroke=effective_color,
                stroke_width=_marker_style.stroke_width,
            )
            # DB-provided SVG icon centered in the circle.
            self._draw_icon_svg(
                effective_icon,
                x,
                y,
                max(7.0, config.theme_v3.icons.event.size or 8.0),
                anchor="middle",
                color=effective_color,
                css_class="ec-event-icon",
            )
            return

        self._draw_circle(
            x,
            y,
            radius=radius,
            fill=color,
            stroke=_marker_style.stroke,
            stroke_width=_marker_style.stroke_width,
        )

    def _event_date_font(self, config: CalendarConfig) -> str:
        """Font for date text drawn along the axis (ticks, bands, fiscal columns)."""
        return self._tk("text:event_date").get("font") or config.get_text_style("ec-event-date").font

    @staticmethod
    def _marker_box_style(config: CalendarConfig) -> Any:
        """The axis marker's stroke: ``timeline.marker_stroke_color`` / ``_width``."""
        return BoxStyle(
            stroke=config.theme_v3.events.marker.stroke_color, stroke_width=config.theme_v3.events.marker.stroke_width
        )

    def _min_duration_offset(self, date_size: float, side: Side) -> float:
        """Minimum axis-to-bar clearance so what sits beside the axis stays legible.

        The clearance covers the dates under the axis and whatever rows the
        timescale draws beside the axis on the bars' side (ticks, holiday marks).
        """
        return max(22.0, date_size * 3.2, self._beside_height(side) + 2.0)

    def _beside_height(self, side: Side) -> float:
        """Room the timescale's rows beside the axis take on *side* (both sides for ``BOTH``)."""
        scale = self._axis_scale
        if scale is None:
            return 0.0
        sides = (Side.PRIMARY, Side.SECONDARY) if side is Side.BOTH else (side,)
        return scale.beside_height(*sides)

    @staticmethod
    def _callout_room(orient: Orientation, label_side: Side, room_low: float, room_high: float) -> float:
        """How deep the callout stack may go before it leaves the paper.

        ``room_low`` / ``room_high`` are the space on the two sides of the
        axis in coordinate order — above / below a horizontal axis, left /
        right of a vertical one — and the answer is whichever the callouts
        actually take.  PRIMARY is above on a horizontal axis but *right* on
        a vertical one, which is why this cannot just read ``room_low``;
        doing that cost a vertical chart the wider half of its page.
        ``Side.BOTH`` is bounded by the smaller, since a stack has to fit
        on each.
        """
        if label_side is Side.BOTH:
            return min(room_low, room_high)
        primary_is_low = orient is Orientation.HORIZONTAL
        if label_side is Side.PRIMARY:
            return room_low if primary_is_low else room_high
        return room_high if primary_is_low else room_low

    @staticmethod
    def _duration_side(config: CalendarConfig, label_side: Side) -> Side:
        """Which side of the axis the duration bars (and holiday marks) take.

        ``timeline.duration_side: opposite`` — the default — puts them
        across the axis from the event callouts: with the default
        ``label_side: primary`` that is callouts above and bars below a
        horizontal axis, callouts right and bars left of a vertical one.
        Naming a concrete side pins them there instead, wherever the
        callouts went.
        """
        configured = str(config.theme_v3.timeline.duration_side or "opposite").lower()
        if configured != "opposite":
            return Side(configured)
        if label_side is Side.BOTH:
            return Side.BOTH
        return Side.SECONDARY if label_side is Side.PRIMARY else Side.PRIMARY

    def _callout_date_label(self, config: CalendarConfig, item: TimelineCallout) -> str:
        """The date shown inside a callout box, or "" when it has none.

        A vertical timeline used to leave this blank on the theory that the
        axis already orders the events — but the box reserves the cell
        whichever way the axis runs, and a reader looking for a date should
        not have to measure the leader against the ticks.
        """
        return format_arrow_date(
            self._safe_day(item.event.start, fallback=arrow.now()),
            config.theme_v3.events.date.format,
        )

    @staticmethod
    def _safe_day(date_str: str, fallback: arrow.Arrow) -> arrow.Arrow:
        try:
            return arrow.get(str(date_str)[:8], "YYYYMMDD")
        except Exception:
            return fallback

    @staticmethod
    def _safe_font_path(font_name: str) -> str:
        try:
            return get_font_path(font_name)
        except KeyError:
            return get_font_path("RobotoCondensed-Bold")

    def _callout_metrics(self, config: CalendarConfig) -> tuple[float, float, float]:
        """Return (title_size, notes_size, date_size) for point-event callouts.

        Consults ``text:event_name`` / ``text:event_notes`` / ``text:event_date``
        tokens first; falls back to the legacy ``timeline_*_font_size`` fields
        and finally to the page-scaled ``weekly_name_text_font_size``.
        """
        title_size = role_text(config, "event_name").size
        notes_size = role_text(config, "event_notes").size
        date_size = role_text(config, "event_date").size
        return title_size, notes_size, date_size
