"""
Compact Activities Plan SVG renderer.

Renders a compressed timeline with duration lines above/below a central axis
and milestone flag markers.  What each bar, flag and symbol stands for is
recorded as the chart draws it and written to the run's details document
(see :mod:`renderers.details_record`).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from datetime import date
from typing import TYPE_CHECKING

import arrow
import drawsvg

from config import role_styles
from config.config import get_font_path, resolve_continuation_icon
from renderers.duration_bar import (
    BarAppearance,
    bar_appearance,
    bar_content,
    bar_exceptions,
    bar_rows,
    draw_duration_bar,
    plan_bar,
    record_bar_notices,
    repeated_number,
)
from renderers.lines import draw_line
from renderers.svg_base import BaseSVGRenderer
from renderers.text_utils import string_width
from renderers.timescale import ScaleContext, draw_cells, draw_vfills, draw_vlines, plan_rows
from renderers.today_line import draw_today
from shared.data_models import Event
from shared.date_utils import visible_days
from shared.duration_bar import bar_height
from shared.item_order import sort_events
from shared.palettes import event_colors
from shared.rule_engine import StyleEngine, StyleResult
from shared.span import Frame, Span
from shared.wbs_filter import wbs_group, wbs_group_colors, wbs_sort_key

# Clear space kept after a milestone label before the next one may share
# its lane, and the label line height as a multiple of the font size.
_MILESTONE_LABEL_GAP = 6.0
_MILESTONE_LABEL_LINE_RATIO = 1.25
_MILESTONE_PENNANT_RATIO = 0.7

# Clear space between a milestone's stem and the icon standing in for its
# pennant, and between the topmost such icon and the header bands.
_MILESTONE_ICON_GAP = 0.5
_MILESTONE_ICON_HEADER_CLEARANCE = 1.0

# Least clear space between two adjacent duration rows.
_DURATION_ROW_GAP = 1.5

# Clear space between the top of the activity band and the lowest
# milestone pennant, so labels never land on a duration bar.
_MILESTONE_BAND_CLEARANCE = 3.0


def _resolve_style_rules(config: CalendarConfig) -> list:
    """The theme's conditional style rules, for the StyleEngine."""
    return role_styles.style_rules(config.theme_v3)


if TYPE_CHECKING:
    from config.config import CalendarConfig
    from shared.db_access import CalendarDB
    from visualizers.base import CoordinateDict


# ---------------------------------------------------------------------------
# Internal data structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _PlacedDuration:
    """A duration bar positioned on a rendering row: centred on ``row_y``, ``height`` deep."""

    event: Event
    color: str
    x1: float
    x2: float
    row_y: float
    continues: bool = False  # True when the event extends beyond the timeline end date
    starts_early: bool = False  # True when the event begins before the timeline start date
    icon_name: str | None = None  # icon drawn at the start (left) of the line
    style: StyleResult | None = None
    appearance: BarAppearance | None = None
    rows: int = 1
    height: float = 0.0
    wbs_grouped: bool = False  # True when the bar has a WBS group color

    @property
    def top(self) -> float:
        return self.row_y - self.height / 2.0

    @property
    def bottom(self) -> float:
        return self.row_y + self.height / 2.0

    @property
    def look(self) -> BarAppearance:
        assert self.appearance is not None, "a placed bar always has an appearance"
        return self.appearance


# ---------------------------------------------------------------------------
# Renderer
# ---------------------------------------------------------------------------


class CompactPlanRenderer(BaseSVGRenderer):
    """Renderer for compact activities plan visualization."""

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def _render_content(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        events: list,
        db: CalendarDB,
    ) -> tuple[int, list]:
        area_x, area_y, area_w, area_h = coordinates.get("CompactPlanArea", (0.0, 0.0, config.pageX, config.pageY))

        range_start = str(config.userstart or config.adjustedstart)
        range_end = str(config.userend or config.adjustedend)
        start = arrow.get(range_start, "YYYYMMDD").date()
        end = arrow.get(range_end, "YYYYMMDD").date()
        if end < start:
            start, end = end, start

        visible_days = self._visible_days(start, end, int(config.weekend_style))
        if not visible_days:
            return 0, []

        span = Span(visible_days, area_x, area_x + area_w)
        frame = Frame(span)

        # The shared timescale: primary rows form the header above the chart,
        # secondary rows a footer below it.
        self._adopt_theme_roles(config)
        theme = config.theme_v3
        evt_objects = [Event.from_dict(e) if isinstance(e, dict) else e for e in events]
        scale_ctx = ScaleContext(theme, config, db, evt_objects)
        header = plan_rows(theme.timescale.primary, span, scale_ctx, full_days=visible_days)
        footer = plan_rows(theme.timescale.secondary, span, scale_ctx, full_days=visible_days)
        bands_h = header.height

        # header_bottom_y is the gap (pts) between the header bands and the
        # topmost duration line or milestone.
        header_gap = float(config.theme_v3.compact_plan.header_bottom_y or 0.0)

        # ------------------------------------------------------------------
        # PHASE 1 — Place duration rows.
        # Axis is fixed at the vertical centre of the content area so that
        # the greedy row-placement algorithm has a stable reference point.
        # ------------------------------------------------------------------
        axis_y = area_y + area_h / 2.0

        # Pre-load icon SVG cache so continuation icons and milestone icons can be drawn.
        self._load_icon_svg_cache(db)

        self._style_engine = StyleEngine(_resolve_style_rules(config))
        durations = [e for e in evt_objects if e.is_duration and not e.milestone]
        palette = event_colors(config.theme_v3, db, "steelblue")
        wbs_depth = int(config.theme_v3.durations.wbs_group_depth)
        wbs_colors = wbs_group_colors([e for e in durations if (e.wbs or "").strip()], wbs_depth, palette)
        # Bars outside every WBS group fall back to their resource group, whose
        # palette slots follow the WBS groups' so the two do not start alike.
        ungrouped = [e for e in durations if wbs_group(e.wbs, wbs_depth) not in wbs_colors]
        group_color_map = self._assign_group_colors(ungrouped, palette, len(wbs_colors))
        milestones = [e for e in evt_objects if e.milestone]
        self._note_visible_days(day.strftime("%Y%m%d") for day in visible_days)

        placed = self._place_durations(durations, wbs_colors, group_color_map, span, config, axis_y)
        # The color key lists the rule colors a bar took, in rule order, then
        # the WBS groups' in WBS order, then the resource group palette's -- the order the details' color_rank sorts by.
        used_rules = {p.style.fill_source for p in placed if p.style is not None and p.style.fill_color}
        for rule_name, rule_color in self._style_engine.event_fills():
            if rule_name in used_rules:
                self._note_color(rule_color, rule_name, "style rule")
        for group in sorted(wbs_colors, key=wbs_sort_key):
            self._note_color(wbs_colors[group], group, "wbs group")
        for group, group_color in group_color_map.items():
            self._note_color(group_color, group or "(no group)", "group palette")
        milestone_lanes = self._place_milestone_labels(milestones, span, config, area_x + area_w)
        # Duration rows sit both above and below the axis, and milestone
        # labels ride at the stem tip — so a stem only as tall as the
        # configured flag height plants its label in the middle of the bars.
        # Lift the base stem clear of the topmost row; the label lanes then
        # stack above that.
        ms_stem_base = float(config.theme_v3.compact_plan.milestone_flag_height)
        if placed:
            band_top_offset = axis_y - min(p.top for p in placed)
            ms_stem_base = max(ms_stem_base, band_top_offset + _MILESTONE_BAND_CLEARANCE + self._milestone_drop(config))

        # ------------------------------------------------------------------
        # PHASE 2 — Compute actual content bounds from placed rows and flags.
        # Duration bars are centred on row_y; milestone stems reach up from
        # the axis by ms_stem_base plus their label lane.
        # ------------------------------------------------------------------
        if placed:
            min_content_y = min(p.top for p in placed)
            max_content_y = max(p.bottom for p in placed)
        else:
            min_content_y = axis_y
            max_content_y = axis_y

        if milestones:
            # Staggered labels ride on taller stems, so the tallest lane in
            # use — not the configured flag height — sets the top edge.
            top_lane = max(milestone_lanes.values(), default=0)
            tallest_flag = self._milestone_flag_height(config, top_lane, ms_stem_base)
            min_content_y = min(min_content_y, axis_y - tallest_flag)
            max_content_y = max(max_content_y, axis_y)
            # An icon standing in for a pennant sits on the label's baseline
            # and so rises above the stem tip; the header must clear it, with
            # a point to spare so the band's rule does not sit on its edge.
            if any(self._milestone_icon_name(m, self._milestone_style(m, config)[1], config) for m in milestones):
                icon_rise = (
                    0.8 * self._milestone_icon_size(config)
                    - (float(config.theme_v3.compact_plan.milestone_flag_height) * _MILESTONE_PENNANT_RATIO / 2.0)
                    + _MILESTONE_ICON_HEADER_CLEARANCE
                )
                min_content_y = min(min_content_y, axis_y - tallest_flag - max(0.0, icon_rise))

        # ------------------------------------------------------------------
        # PHASE 3 — Float the header relative to content bounds.
        # Header bottom is header_gap pts above the topmost content edge.
        # ------------------------------------------------------------------
        bands_y = min_content_y - header_gap - bands_h

        # Header rows at the computed floating position
        draw_cells(self, header, frame, bands_y)
        # Column fills and lines run from the header's bottom edge to the lowest ink.
        chart_bottom = self._chart_bottom(config, placed, max_content_y, axis_y)
        for stack in (header, footer):
            draw_vfills(self, stack, frame, bands_y + bands_h, chart_bottom)
            draw_vlines(self, stack, frame, bands_y + bands_h, chart_bottom)

        # Axis (optional) and today
        if theme.timescale.axis.show:
            draw_line(self, theme.lines.axis, (area_x, axis_y), (area_x + area_w, axis_y), css_class="ec-axis-line")
        draw_today(self, theme, frame, bands_y + bands_h, chart_bottom)

        # Milestone stems go down first, so bars and what is on them cover them.
        for m in milestones:
            self._draw_milestone_stem_for(
                m, span, axis_y, config, label_lane=milestone_lanes.get(id(m), 0), stem_base_h=ms_stem_base
            )

        # Duration bars
        self._number_counts = Counter(e.number_icon for e in evt_objects if e.number_icon)
        requested = bar_rows(config, "compact_plan")
        for p in placed:
            self._draw_bar(p, requested, config)

        show_continuation = bool(config.theme_v3.continuation.show)
        has_continuations = any(p.continues for p in placed)
        has_early_starts = any(p.starts_early for p in placed)

        # Milestones
        for m in milestones:
            with self._event_scope(m):
                self._draw_milestone(
                    m,
                    span,
                    axis_y,
                    config,
                    label_lane=milestone_lanes.get(id(m), 0),
                    stem_base_h=ms_stem_base,
                    max_label_x=area_x + area_w,
                )

        # The bars as placed, for callers that measure the chart.
        self._placed_durations = placed
        # What the chart's symbols mean, for the run's details document.
        self._note_key_symbols(config, show_continuation and has_early_starts, show_continuation and has_continuations)

        # ------------------------------------------------------------------
        # REFIT — override the viewBox to the actual rendered vertical extent.
        # _shrink_drawing_to_content() runs before _render_content() and uses
        # only the coordinate dict, so it sees the full CompactPlanArea box
        # and cannot know the floating bands_y computed here.  We correct the
        # viewBox directly now that all bounds are known: the chart runs from
        # the top of the header bands to the lowest ink below the axis.
        # ------------------------------------------------------------------
        if footer.rows:
            # Secondary rows hang below the lowest ink, the same gap away as the header sits above.
            draw_cells(self, footer, frame, chart_bottom + header_gap)
            chart_bottom += header_gap + footer.height
        if config.shrink_to_content:
            content_w = round(area_w, 4)
            content_h = round(max(1.0, chart_bottom - bands_y), 4)
            vb_x = round(area_x, 4)
            vb_y = round(bands_y, 4)
            self.drawing.view_box = (vb_x, vb_y, content_w, content_h)
            self.drawing.width = content_w
            self.drawing.height = content_h
            self._content_bbox_svg = (area_x, bands_y, area_x + area_w, chart_bottom)

        return 0, []

    # ------------------------------------------------------------------
    # Band / column header drawing
    # ------------------------------------------------------------------

    def _note_bar(self, p: _PlacedDuration) -> None:
        """Record a placed bar: its color, where the color came from, its clipping."""
        from renderers.details_record import DRAWN_PARTIAL

        note = self._details_note(p.event)
        if note is None:
            return
        if p.style is not None and p.style.fill_color:
            source = "style rule"
        elif p.wbs_grouped:
            source = "wbs group"
        elif p.event.color:
            source = "event color"
        else:
            source = "group palette"
        note.assigned_color = p.look.box["fill"]
        note.color_source = source
        note.continues_before = note.continues_before or p.starts_early
        note.continues_after = note.continues_after or p.continues
        with self._event_scope(p.event):
            self._note_mark("bar", p.look.box["fill"])
        if p.starts_early or p.continues:
            note.mark_drawn(DRAWN_PARTIAL)

    def _note_key_symbols(self, config: CalendarConfig, early_starts: bool, continuations: bool) -> None:
        """Record the chart's symbols, each with the meaning the key gives it."""
        from renderers.details_record import IconUse, mark

        record = self._details
        if record is None:
            return
        legend_color = str(config.get_text_style("ec-legend-text").color)
        if early_starts:
            name, _size, configured = self._continuation_icon_style(config, before=True)
            record.add_symbol(
                IconUse(name.strip().lower(), configured or legend_color, "continuation_before"),
                str(config.theme_v3.compact_plan.continuation_before_legend_text or "activity began earlier"),
            )
        if continuations:
            name, _size, configured = self._continuation_icon_style(config)
            record.add_symbol(
                IconUse(name.strip().lower(), configured or legend_color, "continuation_after"),
                str(config.theme_v3.compact_plan.continuation_legend_text or "activity continues"),
            )
        if config.theme_v3.compact_plan.show_axis_legend and config.theme_v3.timescale.axis.show:
            axis = config.get_line_style("ec-axis-line")
            record.add_symbol(
                mark("bar", axis.color, "axis"), str(config.theme_v3.compact_plan.legend_axis_text or "timeline")
            )

    def _assign_group_colors(self, events: list[Event], palette: list[str], first_slot: int = 0) -> dict[str, str]:
        groups = sorted({(e.resource_group or "").strip() for e in events if e.is_duration and not e.milestone})
        return {g: palette[(first_slot + i) % len(palette)] for i, g in enumerate(groups)}

    def _assign_bar_color(self, evt: Event, wbs_color: str | None, group_color_map: dict[str, str]) -> str:
        """A bar's default color: its WBS group's palette color, else its own
        ``Color``, else its resource group's palette color.  A style rule's
        fill layers over any of them.
        """
        if wbs_color:
            return wbs_color
        group = (evt.resource_group or "").strip()
        return evt.color or group_color_map.get(group, "steelblue")

    # ------------------------------------------------------------------
    # Greedy row placement
    # ------------------------------------------------------------------

    def _place_durations(
        self,
        durations: list[Event],
        wbs_colors: dict[str, str],
        group_color_map: dict[str, str],
        span: Span,
        config: CalendarConfig,
        axis_y: float,
    ) -> list[_PlacedDuration]:
        """Pack bars into rows, alternating above and below the axis.

        A bar takes the first row it fits without overlapping, then each row
        is stacked outward by its tallest bar (:meth:`_stack_rows`).  A bar
        shorter than its icon also keeps the icon's room clear.
        """
        timeline_x_end, px_per_day = span.along1, span.day_width
        rows = bar_rows(config, "compact_plan")
        icon_size = bar_appearance(config, None, "white").style.icon_size

        # Sort by item_placement_order for deterministic placement.
        sorted_durations = sort_events(durations, config.theme_v3.events.item_placement_order)

        # row_occupancy[i] = list of (x1, x2) intervals already placed in row i
        row_occupancy: list[list[tuple[float, float]]] = []
        row_indexes: list[int] = []

        placed: list[_PlacedDuration] = []
        first_day = span.first

        for evt in sorted_durations:
            start_d = self._parse_date(evt.start)
            end_d = self._parse_date(evt.end)
            if start_d is None or end_d is None:
                continue

            x1 = span.boundary(start_d)
            starts_early = start_d < first_day
            x2_raw = span.boundary(end_d) + px_per_day
            continues = x2_raw > timeline_x_end
            x2 = min(x2_raw, timeline_x_end)

            wbs_color = wbs_colors.get(wbs_group(evt.wbs, int(config.theme_v3.durations.wbs_group_depth)))
            color = self._assign_bar_color(evt, wbs_color, group_color_map)
            _style_engine = getattr(self, "_style_engine", None)
            _sr = _style_engine.evaluate_event(evt) if _style_engine is not None else None
            if _sr is not None and _sr.fill_color:
                color = _sr.fill_color

            # The bar's icon is a style rule's, else its event's own -- which
            # is the numbered one when numbering is on (see shared.number_icons).
            icon_name: str | None = (
                (_sr.icon if _sr is not None and _sr.icon is not None else evt.icon) or ""
            ).strip() or None

            overhang = max(0.0, (icon_size - (x2 - x1)) / 2.0)
            reach = (x1 - overhang, x2 + overhang)
            target_row = next(
                (i for i, occupied in enumerate(row_occupancy) if not self._overlaps(*reach, occupied)),
                len(row_occupancy),
            )
            if target_row == len(row_occupancy):
                row_occupancy.append([])
            row_occupancy[target_row].append(reach)

            appearance = bar_appearance(config, _sr, color)
            row_indexes.append(target_row)
            placed.append(
                _PlacedDuration(
                    event=evt,
                    color=color,
                    wbs_grouped=wbs_color is not None,
                    x1=x1,
                    x2=x2,
                    row_y=axis_y,
                    continues=continues,
                    starts_early=starts_early,
                    icon_name=icon_name,
                    style=_sr,
                    appearance=appearance,
                    rows=rows,
                    height=bar_height(rows, appearance.style),
                )
            )

        return self._stack_rows(placed, row_indexes, config, axis_y)

    @staticmethod
    def _stack_rows(
        placed: list[_PlacedDuration],
        row_indexes: list[int],
        config: CalendarConfig,
        axis_y: float,
    ) -> list[_PlacedDuration]:
        """Set each bar's ``row_y``: even rows stack up from the axis, odd rows down.

        ``timescale.axis.padding`` separates the axis from the nearest bars.
        From one row to the next on a side is the row's tallest bar plus a
        small gap, or ``compact_plan.lane_spacing`` when that is more.  The
        chart is sized to its content, so rows are never too tall to fit.
        """
        heights: dict[int, float] = {}
        for p, row in zip(placed, row_indexes, strict=True):
            heights[row] = max(heights.get(row, 0.0), p.height)
        spacing = float(config.theme_v3.compact_plan.lane_spacing)
        offsets: dict[int, float] = {}
        edges = [float(config.theme_v3.timescale.axis.padding)] * 2
        for row in sorted(heights):
            side = row % 2
            offsets[row] = edges[side] + heights[row] / 2.0
            edges[side] += max(spacing, heights[row] + _DURATION_ROW_GAP)
        return [
            replace(p, row_y=axis_y + (offsets[row] if row % 2 else -offsets[row]))
            for p, row in zip(placed, row_indexes, strict=True)
        ]

    # ------------------------------------------------------------------
    # Milestone drawing
    # ------------------------------------------------------------------

    @staticmethod
    def _milestone_x(start_d: date, span: Span) -> float:
        """Centre x of the day column a milestone falls in; a hidden day takes the next column."""
        return span.boundary(start_d) + span.day_width / 2.0

    def _place_milestone_labels(
        self,
        milestones: list[Event],
        span: Span,
        config: CalendarConfig,
        max_label_x: float | None = None,
    ) -> dict[int, int]:
        """
        Assign each milestone a label lane so labels never overlap.

        Every label used to be drawn at one fixed y beside its pennant, so any
        two milestones close together in time wrote their names on top of each
        other.  Labels are packed into lanes the same way durations are packed
        into rows: walk them left to right and take the first lane whose
        occupied x-intervals this label clears.  The lane then raises that
        milestone's stem, so the label rides at its own pennant and stays
        visibly tied to its date.

        Returns {id(event): lane index}; lane 0 is the original height.
        """
        if not config.theme_v3.compact_plan.show_milestone_labels:
            return {}

        font_name = self._resolve_font(
            config.theme_v3.text.event_name.font,
            config,
            italic=True,
        )
        font_size = float(config.theme_v3.text.event_name.size or 8.0)
        try:
            font_path = get_font_path(font_name)
        except Exception:
            font_path = None

        dated: list[tuple[float, float, int]] = []
        for evt in milestones:
            start_d = self._parse_date(evt.start)
            if start_d is None or not evt.task_name:
                continue
            x = self._milestone_x(start_d, span)
            mark_w = self._milestone_mark_width(evt, config)
            try:
                text_w = (
                    string_width(evt.task_name, font_path, font_size)
                    if font_path
                    else font_size * 0.5 * len(evt.task_name)
                )
            except Exception:
                text_w = font_size * 0.5 * len(evt.task_name)
            # The label starts past the pennant (or icon); keep a gap so
            # adjacent labels in one lane never touch.  Near the right edge
            # the drawing code flips the label to the left of the stem, so
            # pack the interval it will actually occupy.
            if max_label_x is not None and x + mark_w + 3.0 + text_w > max_label_x:
                x1 = x - 3.0 - text_w - _MILESTONE_LABEL_GAP
                x2 = x
            else:
                x1 = x
                x2 = x + mark_w + 3.0 + text_w + _MILESTONE_LABEL_GAP
            dated.append((x1, x2, id(evt)))

        lanes: list[list[tuple[float, float]]] = []
        assigned: dict[int, int] = {}
        for x1, x2, key in sorted(dated):
            target = None
            for lane_idx, occupied in enumerate(lanes):
                if not self._overlaps(x1, x2, occupied):
                    target = lane_idx
                    break
            if target is None:
                lanes.append([])
                target = len(lanes) - 1
            lanes[target].append((x1, x2))
            assigned[key] = target
        return assigned

    def _draw_milestone(
        self,
        evt: Event,
        span: Span,
        axis_y: float,
        config: CalendarConfig,
        label_lane: int = 0,
        stem_base_h: float | None = None,
        max_label_x: float | None = None,
    ) -> None:
        start_d = self._parse_date(evt.start)
        if start_d is None:
            return

        x = self._milestone_x(start_d, span)

        color, _sr = self._milestone_style(evt, config)
        flag_w = float(config.theme_v3.compact_plan.milestone_flag_width)
        # A milestone in a higher label lane gets a longer stem so its name
        # clears the labels below it and still rides on its own pennant.
        # Only the stem grows: the pennant and the icon keep their configured
        # size, or milestones would appear to change importance by lane.
        base_h = float(config.theme_v3.compact_plan.milestone_flag_height)
        stem_h = self._milestone_flag_height(config, label_lane, stem_base_h)
        pennant_h = base_h * _MILESTONE_PENNANT_RATIO
        # The label's baseline: centred on the pennant at the top of the stem.
        label_y = axis_y - stem_h + pennant_h / 2.0

        # An icon takes the pennant's place at the stem tip, on the label's
        # baseline; the stem (drawn under the bars) keeps it planted on its date.
        icon_name = self._milestone_icon_name(evt, _sr, config)
        if icon_name:
            self._draw_icon_svg(
                icon_name,
                x + _MILESTONE_ICON_GAP,
                label_y,
                self._milestone_icon_size(config),
                anchor="start",
                color=_sr.icon_color or color,
                css_class="ec-milestone-marker",
                box_token="box:milestone",
                box_ctx=self._event_ctx(evt),
            )
        else:
            self._draw_flag_marker(x, axis_y, stem_h, flag_w, color, pennant_h)
            self._note_mark("flag", color, "milestone")

        # Milestone label
        if config.theme_v3.compact_plan.show_milestone_labels and evt.task_name:
            _name_style = config.get_text_style("ec-event-name")
            font_name = self._resolve_font(config.theme_v3.text.event_name.font, config, italic=True)
            font_size = float(config.theme_v3.text.event_name.size or 8.0)
            label_color = str(_name_style.color)
            label_opacity = float(_name_style.opacity)
            label_font, _, label_color, label_opacity = _sr.text_override(
                "event_name",
                font=font_name,
                color=label_color,
                opacity=label_opacity,
            )
            label_x = x + self._milestone_mark_width(evt, config) + 3.0
            # A milestone near the end of the range would otherwise run its
            # label off the page; flip it to the left of the stem instead.
            anchor = "start"
            if max_label_x is not None:
                try:
                    text_w = string_width(evt.task_name, get_font_path(label_font), font_size)
                except Exception:
                    text_w = 0.0
                if text_w and label_x + text_w > max_label_x:
                    label_x = x - 3.0
                    anchor = "end"
            self._draw_text(
                label_x,
                label_y,
                evt.task_name,
                label_font,
                font_size,
                fill=label_color,
                fill_opacity=label_opacity,
                anchor=anchor,
                css_class="ec-event-name",
            )

    def _draw_milestone_stem_for(
        self,
        evt: Event,
        span: Span,
        axis_y: float,
        config: CalendarConfig,
        *,
        label_lane: int,
        stem_base_h: float,
    ) -> None:
        """The stem of *evt*'s milestone, from the axis to its marker."""
        start_d = self._parse_date(evt.start)
        if start_d is None:
            return
        color, _rule = self._milestone_style(evt, config)
        with self._event_scope(evt):
            self._draw_milestone_stem(
                self._milestone_x(start_d, span),
                axis_y,
                self._milestone_flag_height(config, label_lane, stem_base_h),
                color,
            )

    @classmethod
    def _milestone_drop(cls, config: CalendarConfig) -> float:
        """How far below its stem's tip a milestone's pennant, icon and label reach.

        The label's baseline is half a pennant below the tip; its descenders
        take about a quarter of its size more, an icon a fifth of its own.
        """
        pennant_h = float(config.theme_v3.compact_plan.milestone_flag_height) * _MILESTONE_PENNANT_RATIO
        descent = 0.25 * float(config.theme_v3.text.event_name.size or 8.0)
        below_baseline = max(descent, 0.2 * cls._milestone_icon_size(config))
        return max(pennant_h, pennant_h / 2.0 + below_baseline)

    @staticmethod
    def _milestone_label_step(config: CalendarConfig) -> float:
        """Vertical distance between milestone label lanes (one text line)."""
        font_size = float(config.theme_v3.text.event_name.size or 8.0)
        return font_size * _MILESTONE_LABEL_LINE_RATIO

    @classmethod
    def _milestone_flag_height(
        cls,
        config: CalendarConfig,
        label_lane: int,
        base: float | None = None,
    ) -> float:
        """
        Stem height for a milestone in ``label_lane``.

        ``base`` is the lane-0 stem length, raised by the caller to clear the
        activity band; it falls back to the configured flag height.
        """
        if base is None:
            base = float(config.theme_v3.compact_plan.milestone_flag_height)
        return base + max(0, label_lane) * cls._milestone_label_step(config)

    def _draw_milestone_stem(self, x: float, axis_y: float, stem_h: float, color: str) -> None:
        """A milestone's stem, standing *stem_h* up from its foot on the axis."""
        # Vertical stem
        self._draw_line(x, axis_y, x, axis_y - stem_h, stroke=color, stroke_width=1.0, css_class="ec-milestone-marker")
        # Short horizontal foot tick at axis
        self._draw_line(
            x - 1.0, axis_y, x + 1.0, axis_y, stroke=color, stroke_width=1.0, css_class="ec-milestone-marker"
        )

    def _draw_flag_marker(
        self,
        x: float,
        axis_y: float,
        flag_h: float,
        flag_w: float,
        color: str,
        pennant_h: float | None = None,
    ) -> None:
        """
        Draw the pennant of a flag milestone marker, at the tip of its stem.

        ``flag_h`` is the stem length; ``pennant_h`` sizes the pennant and
        defaults to a fixed share of it.  Staggered labels pass the two
        separately so a taller stem does not also inflate the pennant.
        """
        stem_top = axis_y - flag_h

        # Pennant: a parallelogram/trapezoid to the right of stem tip
        if pennant_h is None:
            pennant_h = flag_h * _MILESTONE_PENNANT_RATIO
        p_top = stem_top
        p_bot = stem_top + pennant_h
        indent = flag_w * 0.23  # taper indent at attachment points

        path = drawsvg.Path(
            stroke=color,
            stroke_width=1.0,
            fill="none",
            stroke_linejoin="round",
        )
        path.M(x, p_top + indent)
        path.L(x + flag_w * 0.4, p_top + indent)
        path.L(x + flag_w, p_top + pennant_h * 0.2)
        path.L(x + flag_w, p_bot - pennant_h * 0.2)
        path.L(x + flag_w * 0.4, p_bot - indent)
        path.L(x, p_bot - indent)
        path.Z()
        self.drawing.append(path)

    # ------------------------------------------------------------------
    # Mark styling — shared by the chart and its key, so a swatch on the
    # key page is painted exactly as the bar it stands for.
    # ------------------------------------------------------------------

    def _draw_bar(self, p: _PlacedDuration, requested_rows: int, config: CalendarConfig) -> None:
        """Draw one placed bar as the standard duration bar and report what it could not show."""
        content = bar_content(
            config,
            p.event,
            continues_before=p.starts_early,
            continues_after=p.continues,
            icon=p.icon_name or "",
            number_icon=p.event.number_icon,
        )
        plan = plan_bar(config, content, p.look, p.x2 - p.x1, p.rows)
        self._note_bar(p)
        draw_duration_bar(self, config, plan, p.look, p.x1, p.top, p.x2 - p.x1, p.height, event=p.event)
        notices = bar_exceptions(plan, content, requested_rows)
        repeated = repeated_number(plan, content, getattr(self, "_number_counts", {}))
        record_bar_notices(self, p.event, [*notices, repeated] if repeated else notices)

    @staticmethod
    def _continuation_icon_style(config: CalendarConfig, *, before: bool = False) -> tuple[str, float, str]:
        """``(icon, size, configured color)`` of a continuation icon.

        Theme `icon:continuation` (bound to ec-continuation-icon) takes
        precedence; each field falls back to the global continuation_*
        config keys when the theme is silent.  The theme's single icon name
        is the "after" arrow's; the *before* arrow always reads
        continuation_icon_before, as blockplan's does.  Size and color are
        shared by both.
        """
        style = config.get_icon_style("ec-continuation-icon")
        if before:
            name = resolve_continuation_icon(config.theme_v3.continuation.icon_before, "horizontal", "arrow-left")
        else:
            name = str(
                style.icon
                or resolve_continuation_icon(config.theme_v3.continuation.icon_after, "horizontal", "arrow-right")
            )
        size = float(style.size if style.size is not None else (config.theme_v3.continuation.icon_height or 8.0))
        color = (style.color or config.theme_v3.continuation.icon_color or "").strip()
        return name, size, color

    def _milestone_style(self, evt: Event, config: CalendarConfig) -> tuple[str, StyleResult]:
        """A milestone's marker color, and the style rules it matched."""
        engine = getattr(self, "_style_engine", None)
        rule = engine.evaluate_event(evt) if engine is not None else StyleResult()
        color = rule.fill_color or evt.color or config.get_element_color("ec-milestone-marker", "black")
        return color, rule

    def _milestone_icon_name(self, evt: Event, rule: StyleResult, config: CalendarConfig) -> str | None:
        """The icon a milestone is marked with instead of a pennant, if any.

        A style rule's icon, then the event's own, then the theme's
        ``compact_plan.milestone_icon``.  ``None`` -- a flag -- when none is
        named or the name is not in the icons table.  The chart and its key
        both ask here, so the key never shows a mark the chart did not.
        """
        name = rule.icon if rule.icon is not None else (evt.icon or config.theme_v3.icons.milestone.name)
        return name if self._resolve_icon_svg(name) else None

    @classmethod
    def _milestone_icon_size(cls, config: CalendarConfig) -> float:
        """Size of a milestone icon: the flag's height, but never taller than
        a label lane, so icons in neighbouring lanes cannot touch."""
        return min(
            float(config.theme_v3.compact_plan.milestone_flag_height),
            cls._milestone_label_step(config),
        )

    def _milestone_mark_width(self, evt: Event, config: CalendarConfig) -> float:
        """How far right of the stem a milestone's pennant or icon reaches."""
        _, rule = self._milestone_style(evt, config)
        if self._milestone_icon_name(evt, rule, config):
            return _MILESTONE_ICON_GAP + self._milestone_icon_size(config)
        return float(config.theme_v3.compact_plan.milestone_flag_width)

    def _chart_bottom(
        self,
        config: CalendarConfig,
        placed: list[_PlacedDuration],
        content_bottom: float,
        axis_y: float,
    ) -> float:
        """Lowest ink the chart drew: its bars and the axis."""
        bottom = content_bottom
        if placed:
            bottom = max(bottom, max(p.bottom for p in placed))
        if config.theme_v3.timescale.axis.show:
            bottom = max(bottom, axis_y + float(config.theme_v3.lines.axis.width) / 2.0)
        return bottom

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    # Day-axis visibility lives in shared/date_utils.visible_days().
    _visible_days = staticmethod(visible_days)

    @staticmethod
    def _parse_date(date_str: str) -> date | None:
        """Parse YYYYMMDD or ISO date string → date; returns None on failure."""
        if not date_str:
            return None
        s = str(date_str).replace("-", "")
        try:
            return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        except (ValueError, IndexError):
            return None

    @staticmethod
    def _overlaps(x1: float, x2: float, occupied: list[tuple[float, float]]) -> bool:
        """Return True if interval [x1, x2) overlaps any interval in occupied.

        Intervals that meet do not overlap, whatever floating point makes of
        the shared edge of two back-to-back bars.
        """
        return any(x1 < ox2 - 1e-6 and x2 > ox1 + 1e-6 for ox1, ox2 in occupied)

    @staticmethod
    def _row_y(row_idx: int, axis_y: float, axis_padding: float, lane_spacing: float) -> float:
        """Y coordinate for row index: even=above axis, odd=below."""
        half = row_idx // 2
        if row_idx % 2 == 0:
            return axis_y - axis_padding - half * lane_spacing
        else:
            return axis_y + axis_padding + half * lane_spacing

    @staticmethod
    def _resolve_font(font_setting: str | None, config: CalendarConfig, italic: bool = False) -> str:
        """Resolve a font name: explicit setting → base config font → safe fallback."""
        from config.config import FONT_REGISTRY, Fonts

        if font_setting:
            if font_setting in FONT_REGISTRY:
                return font_setting
        # Try notes/base compactplan font from config
        if italic:
            candidates = [
                config.theme_v3.text.event_notes.font,
                config.theme_v3.text.event_name.font,
            ]
        else:
            candidates = [config.theme_v3.text.event_name.font]
        for c in candidates:
            if c and c in FONT_REGISTRY:
                return c
        return Fonts.RC_LIGHT
