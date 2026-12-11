"""
PIT (Points in Time) SVG renderer.

Phase 1 MVP: horizontal axis, single-side labels (PRIMARY), event dots,
leaders, label boxes (packed or labella-placed), and label text.

Later phases add: vertical direction, Side.BOTH, opposite-side date
labels, milestones, custom marker icons, SVG marker-start/end on axis +
leaders + today line, fully themeable today line, ec-* CSS class
emission with data-* attrs, rule-engine integration, and the 7 theme
YAML blocks.

The renderer never imports labella directly — it goes through
`pit/labella_adapter.py`.
"""

from __future__ import annotations

import contextlib
import dataclasses
from typing import TYPE_CHECKING

import arrow
import drawsvg

from config import role_styles
from config.role_styles import role_text
from renderers.duration_bar import (
    bar_appearance,
    bar_content,
    bar_exceptions,
    bar_rows,
    draw_duration_bar,
    plan_bar,
    record_bar_notices,
)
from renderers.lines import draw_line
from renderers.svg_base import BaseSVGRenderer
from renderers.timescale import (
    ScaleContext,
    draw_axis_beside,
    draw_axis_edges,
    draw_vfills,
    draw_vlines,
    hidden_days,
    plan_axis_scale,
)
from renderers.today_line import draw_today
from shared.callouts import LeaderEnds, evaluate_callout_style, leader_ends, leader_style
from shared.data_models import Event
from shared.date_utils import format_arrow_date
from shared.duration_bar import compact_date_format, rows_for_height
from shared.orientation import Orientation, Side, opposite
from shared.palettes import effective_palettes, resolve_palette
from shared.rule_engine import StyleEngine, StyleResult
from shared.span import Frame
from visualizers.pit.labella_adapter import (
    PITPlacement,
    layout_pit_callouts,
)
from visualizers.pit.markers import draw_marker, resolve_marker
from visualizers.pit.packing import pack_pit_callouts

if TYPE_CHECKING:
    from config.config import CalendarConfig
    from shared.db_access import CalendarDB
    from visualizers.base import CoordinateDict


# Inset from the PITArea edges to the axis endpoints (in fractional axis
# coords). 0.04 = 4% margin on each end so the first/last dot has space
# to draw without colliding with the page margin.
_AXIS_INSET: float = 0.04


def _past_rounded_corner(ends: LeaderEnds, p: PITPlacement, direction: Orientation, rx: float) -> tuple[float, float]:
    """Where a straight leader should stop so it meets a rounded box's border.

    A leader landing exactly on a corner of the box's axis-facing edge stops
    at the corner of the box's bounding rect, which the rounded outline cuts
    off.  Running it ``rx`` further from the axis carries it onto the box's
    straight side, so the line and the border meet without a gap.  Leaders
    that land mid-edge are returned unchanged.
    """
    if rx <= 0:
        return ends.end
    horizontal = direction is Orientation.HORIZONTAL
    along = ends.end[0] if horizontal else ends.end[1]
    lo = p.x_label if horizontal else p.y_label
    hi = lo + (p.label_w if horizontal else p.label_h)
    if abs(along - lo) > 1e-6 and abs(along - hi) > 1e-6:
        return ends.end
    reach = min(rx, (p.label_h if horizontal else p.label_w) / 2.0)
    away = ends.start_heading
    return (ends.end[0] + away[0] * reach, ends.end[1] + away[1] * reach)


def _xml_escape(s: str) -> str:
    """Minimal XML attribute escape — & " < > only."""
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def _pit_style_rules(config: CalendarConfig) -> list:
    """The theme's conditional style rules, for the StyleEngine."""
    return role_styles.style_rules(config.theme_v3)


class PITRenderer(BaseSVGRenderer):
    """Renderer for the PIT (Points in Time) visualization.

    Phase 1 MVP — see module docstring for what is and is not yet wired.
    """

    def __init__(self):
        super().__init__()
        # Per-render dedup of <marker> defs. Key = (kind, color, size);
        # value = the assigned id used in the marker-start/end attributes.
        # Reset at the top of _render_content so re-rendering does not
        # accumulate ids across runs.
        self._pit_marker_ids: dict[tuple[str, str, float], str] = {}

    # ------------------------------------------------------------------
    # Required override
    # ------------------------------------------------------------------
    def _render_content(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        events: list,
        db: CalendarDB,
    ) -> tuple[int, list]:
        """Render the PIT axis + callouts. Returns (overflow_count, [])."""
        self._adopt_theme_roles(config)
        # Reset per-render state.
        self._pit_marker_ids = {}
        # Reset SVG pattern dedup caches (mirrors weekly renderer pattern).
        self._pattern_svg_cache: dict[str, str] = {}
        self._registered_pattern_ids: set[str] = set()
        area_x, area_y, area_w, area_h = coordinates.get("PITArea", (0.0, 0.0, config.pageX, config.pageY))

        # 1) Resolve date range. Prefer userstart/userend so the axis
        #    matches the user-typed range exactly (consistent with
        #    timeline renderer).
        user_start_str = getattr(config, "userstart", None) or config.adjustedstart
        user_end_str = getattr(config, "userend", None) or config.adjustedend
        start = arrow.get(user_start_str, "YYYYMMDD")
        end = arrow.get(user_end_str, "YYYYMMDD")
        if end < start:
            start, end = end, start

        # 2) Convert event dicts → Event dataclasses.
        event_objs: list[Event] = [Event.from_dict(e) for e in events]
        # MVP: drop any duration events that slipped past the filter.
        # The shared filter_events() already does this when
        # config.includedurations=False, but we belt-and-braces here so
        # PIT never tries to place a multi-day event.
        point_events = [e for e in event_objs if not e.is_duration]
        dropped = len(event_objs) - len(point_events)
        from renderers.details_record import KIND_MULTI_DAY_SKIPPED

        for skipped in event_objs:
            if skipped.is_duration:
                self._note_exception(
                    KIND_MULTI_DAY_SKIPPED,
                    skipped.task_name or "",
                    str(skipped.start)[:8],
                    start=str(skipped.start)[:8],
                    end=str(skipped.end)[:8],
                    detail="use the timeline visualizer for durations",
                    event=skipped,
                )
        if dropped:
            import logging

            logging.getLogger(__name__).info(
                "PIT: skipped %d multi-day events (use the timeline visualizer for durations)",
                dropped,
            )

        # 3) Compute axis geometry.
        direction = Orientation(config.theme_v3.timescale.axis.orientation)
        side = Side(config.theme_v3.pit.label_side)

        # The theme's timescale, planned for this axis: rows beside the axis (ticks,
        # holiday marks) and bands at the outer edges, which the axis makes room for.
        theme = config.theme_v3
        if direction is Orientation.HORIZONTAL:
            along0, along1 = area_x + (area_w * _AXIS_INSET), area_x + (area_w * (1.0 - _AXIS_INSET))
        else:
            along0, along1 = area_y + (area_h * _AXIS_INSET), area_y + (area_h * (1.0 - _AXIS_INSET))
        scale_frame = Frame.over_range(direction, start, end, along0, along1, 0.0, hide=hidden_days(config))
        scale = plan_axis_scale(theme, scale_frame.span, ScaleContext(theme, config, db, event_objs))
        edge_low, edge_high = scale.edge_low(scale_frame), scale.edge_high(scale_frame)

        if direction is Orientation.HORIZONTAL:
            axis_left, axis_right = along0, along1
            axis_y = area_y + edge_low + ((area_h - edge_low - edge_high) * 0.5)  # mid-band horizontally
            axis_origin = (axis_left, axis_y)
            axis_length = axis_right - axis_left
            axis_end = (axis_right, axis_y)
        else:
            axis_top, axis_bottom = along0, along1
            inner_x, inner_w = area_x + edge_low, area_w - edge_low - edge_high
            # Center the vertical axis when labels are on both sides;
            # bias to one side otherwise so the labels have room.
            if side is Side.BOTH:
                axis_x = inner_x + (inner_w * 0.5)
            elif side is Side.SECONDARY:
                axis_x = inner_x + (inner_w * (1.0 - _AXIS_INSET * 4))
            else:
                axis_x = inner_x + (inner_w * (_AXIS_INSET * 4))
            axis_origin = (axis_x, axis_top)
            axis_length = axis_bottom - axis_top
            axis_end = (axis_x, axis_bottom)

        # 4) Date → axis-position mapping: every day of the range owns a cell.
        along0, along1, cross = (
            (axis_origin[0], axis_end[0], axis_origin[1])
            if direction is Orientation.HORIZONTAL
            else (axis_origin[1], axis_end[1], axis_origin[0])
        )
        frame = Frame.over_range(direction, start, end, along0, along1, cross, hide=hidden_days(config))
        local_span = Frame.over_range(direction, start, end, 0.0, axis_length, 0.0, hide=hidden_days(config)).span

        def pos_for_day(day: arrow.Arrow) -> float:
            return local_span.center(day.date())

        # 5) Load DB caches (icons + patterns) and resolve each event's style.
        self._load_icon_svg_cache(db)
        self._db = db  # stash for palette lookups in _draw_callout_groups
        try:
            self._pattern_svg_cache = db.get_all_patterns()
        except Exception:
            self._pattern_svg_cache = {}

        style_engine = StyleEngine(_pit_style_rules(config))
        event_styles: dict[int, StyleResult] = {id(ev): evaluate_callout_style(style_engine, ev) for ev in point_events}

        # 6) Place the callouts — every box the same size — by start-aligned
        #    packing, or labella's force solve.
        min_layer_gap = scale.beside_height(*((Side.PRIMARY, Side.SECONDARY) if side is Side.BOTH else (side,)))
        if theme.pit.placement == "packed":
            # Boxes that cannot start on their date are right-aligned to the
            # drawable area's far edge, less half the box stroke so the border
            # stays on the page.
            half_stroke = float(theme.boxes.duration.stroke_width) / 2.0
            lo, hi = (area_x, area_x + area_w) if direction is Orientation.HORIZONTAL else (area_y, area_y + area_h)
            placements = pack_pit_callouts(
                point_events,
                axis_origin=axis_origin,
                axis_length=axis_length,
                direction=direction,
                side=side,
                config=config,
                pos_for_day=pos_for_day,
                min_layer_gap=min_layer_gap,
                label_bounds=(lo + half_stroke, hi - half_stroke),
            )
        else:
            placements = layout_pit_callouts(
                point_events,
                axis_origin=axis_origin,
                axis_length=axis_length,
                direction=direction,
                side=side,
                config=config,
                pos_for_day=pos_for_day,
                min_layer_gap=min_layer_gap,
            )

        # Map placement index → StyleResult so callout drawing can read it.
        per_event_styles: dict[int, StyleResult] = {
            i: event_styles.get(id(p.event), StyleResult()) for i, p in enumerate(placements)
        }

        # Draw:
        #   - <g class="ec-pit-axis-group"> axis + ticks
        #   - today line (above axis, below callouts)
        #   - per-event callout groups
        self.drawing.append(drawsvg.Raw('<g class="ec-pit-axis-group">'))
        draw_axis_beside(self, theme, scale, frame)
        self._draw_axis(config, axis_origin, axis_end)
        self.drawing.append(drawsvg.Raw("</g>"))
        # The band stacks hug the callouts: one axis padding past the outermost
        # label box on each side, instead of sitting at the page edge with
        # blank space between them and the events.
        horizontal = direction is Orientation.HORIZONTAL
        page_lo, page_hi = (area_y, area_y + area_h) if horizontal else (area_x, area_x + area_w)
        reach_lo, reach_hi = (
            (scale.beside_height(Side.PRIMARY), scale.beside_height(Side.SECONDARY))
            if horizontal
            else (scale.beside_height(Side.SECONDARY), scale.beside_height(Side.PRIMARY))
        )
        band_lo, band_hi = page_lo, page_hi
        if placements:
            lowest, highest = frame.cross - reach_lo, frame.cross + reach_hi
            for p in placements:
                box_lo, box_hi = (
                    (p.y_label, p.y_label + p.label_h) if horizontal else (p.x_label, p.x_label + p.label_w)
                )
                lowest, highest = min(lowest, box_lo), max(highest, box_hi)
            gap = float(theme.timescale.axis.padding)
            if edge_low > 0:
                band_lo = max(lowest - gap - edge_low, page_lo)
            if edge_high > 0:
                band_hi = min(highest + gap + edge_high, page_hi)
        draw_axis_edges(self, scale, frame, band_lo, band_hi)
        # Column fills and lines of the timescale rows, down the chart between the two stacks.
        for side_ in (Side.PRIMARY, Side.SECONDARY):
            for stack in (scale.edge[side_], scale.beside[side_]):
                draw_vfills(self, stack, frame, band_lo + edge_low, band_hi - edge_high)
                draw_vlines(self, stack, frame, band_lo + edge_low, band_hi - edge_high)
        draw_today(self, config.theme_v3, frame, band_lo, band_hi)
        self._draw_callout_groups(config, placements, direction, per_event_styles)

        return 0, []

    # ------------------------------------------------------------------
    # Draw helpers
    # ------------------------------------------------------------------
    # SVG <marker> defs (arrow-head etc.) — independent start/end per line
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Axis ticks (timeband segments → perpendicular marks + labels)
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Label fill resolution
    # ------------------------------------------------------------------
    def _resolve_label_fill(
        self,
        config: CalendarConfig,
        event_index: int,
        side: Side,
        label_override: dict | None,
    ) -> tuple[str, float]:
        """Return (fill_color, fill_opacity) for a label box.

        Precedence:
          1. per-rule label_override["fill_color"] / ["fill_opacity"]
          2. per-side theme_pit_label_{primary|secondary}_fill_color (not in
             config yet — reserved for future theme decomposition; skipped)
          3. theme_pit_label_fill_color
          4. theme_pit_label_palette (round-robin by chronological index)
          5. module default: ("none", 0.0)
        """
        box = config.theme_v3.boxes.callout
        # 1) Per-rule override.
        if label_override:
            fc = label_override.get("fill_color")
            fo = label_override.get("fill_opacity")
            if fc is not None:
                return str(fc), float(fo) if fo is not None else float(box.fill_opacity)

        # 2) The callout box's palette, round-robin by chronological index.
        if self._label_palette:
            return str(self._label_palette[event_index % len(self._label_palette)]), float(box.fill_opacity)

        # 3) The callout box's own fill.
        return box.fill, float(box.fill_opacity)

    def _draw_callout_groups(
        self,
        config: CalendarConfig,
        placements: list[PITPlacement],
        direction: Orientation,
        per_event_styles: dict[int, StyleResult] | None = None,
    ) -> None:
        """Emit one <g class="ec-pit-callout-group ec-pit-side-…"
        data-…> per placement containing its leader, marker, duration
        bar, and the opposite-side date label.

        Each event's box is the standard duration bar
        (docs/DURATION_BAR_SPEC.md) without continuation arrows or WBS,
        ``pit.box_length`` long.  Its fill falls back to the callout
        palette when no style rule colours it.
        """
        if not placements:
            return

        per_event_styles = per_event_styles or {}

        own = config.theme_v3.boxes.callout.fill_palette
        self._label_palette = resolve_palette(
            own if own is not None else effective_palettes(config.theme_v3.palettes).default, self._db
        )

        theme = config.theme_v3
        dot_color_default = theme.icons.event.color
        ms_color_default = theme.icons.milestone.color
        marker_size = float(theme.timescale.axis.marker_size)
        dot_size = float(theme.events.marker.radius) * 2.0
        requested_rows = bar_rows(config, "pit")

        # Date-label style (date_placement: axis)
        date = role_text(config, "event_date")
        date_color, date_font, date_size = date.color, date.font, date.size
        date_offset = float(theme.pit.date_offset)
        date_fmt = theme.events.date.format
        inline_date = theme.pit.date_placement == "inline"
        axis_date = theme.pit.date_placement == "axis"
        packed = theme.pit.placement == "packed"

        for i, p in enumerate(placements):
            ev = p.event
            sr: StyleResult = per_event_styles.get(i, StyleResult())
            leader_ovr: dict = sr.leader_override or {}
            label_ovr: dict = sr.label_override or {}

            side_class = "ec-pit-side-primary" if p.side is Side.PRIMARY else "ec-pit-side-secondary"
            groups_attr = ev.resource_group or ""
            # Open the per-event group with data-* attrs.
            self.drawing.append(
                drawsvg.Raw(
                    f'<g class="ec-pit-callout-group {side_class}" '
                    f'data-event-date="{ev.start}" '
                    f'data-milestone="{str(bool(ev.milestone)).lower()}" '
                    f'data-priority="{int(ev.priority or 0)}" '
                    f'data-groups="{_xml_escape(groups_attr)}">'
                )
            )

            # The bar's look: style rule > callout palette / fill.
            fill, _ = self._resolve_label_fill(config, i, p.side, label_ovr if label_ovr else None)
            appearance = bar_appearance(config, sr, fill)
            # ``box:callout`` style rules still restyle the box.
            box_rule = {
                key: label_ovr[src]
                for key, src in (
                    ("fill_opacity", "fill_opacity"),
                    ("stroke", "stroke_color"),
                    ("stroke_width", "stroke_width"),
                )
                if label_ovr.get(src) is not None
            }
            if box_rule:
                appearance = dataclasses.replace(appearance, box={**appearance.box, **box_rule})

            # Leader: dot to bar, styled by lines.leader (+ side colour, + rule override).
            ends = leader_ends((p.x_dot, p.y_dot), (p.x_label, p.y_label, p.label_w, p.label_h), p.side, direction)
            leader_end = ends.end
            if packed:
                leader_end = _past_rounded_corner(ends, p, direction, float(appearance.box.get("rx") or 0.0))
            draw_line(
                self,
                leader_style(config.theme_v3, p.side, leader_ovr),
                ends.start,
                leader_end,
                start_heading=ends.start_heading,
                end_heading=ends.end_heading,
                css_class="ec-callout-leader",
            )

            # Axis marker — always a built-in shape (circle for events,
            # diamond for milestones). DB icons go in the bar's icon zone.
            spec = resolve_marker(ev)
            base_color = ms_color_default if ev.milestone else dot_color_default
            color = sr.fill_color or ev.color or base_color
            m_size = marker_size if ev.milestone else dot_size
            draw_marker(
                self._drawing,
                spec,
                p.x_dot,
                p.y_dot,
                size=m_size,
                color=color,
            )
            note = self._details_note(ev)
            if note is not None:
                note.assigned_color = color
                note.color_source = "style rule" if sr.fill_color else ("event color" if ev.color else "theme")
            with self._event_scope(ev):
                self._note_mark("diamond" if ev.milestone else "dot", color, "milestone" if ev.milestone else "event")

            # The bar: name, notes, icon and (inline) the event's date; no
            # continuation arrows, no WBS, and a single day has no end date.
            default_icon = (theme.icons.milestone if ev.milestone else theme.icons.event).name
            icon = sr.icon if sr.icon is not None else (ev.icon or sr.marker_icon or default_icon or "")
            content = bar_content(config, ev, icon=icon)
            # pit.date_placement decides the date, not durations.dates.show_start.
            start_date = start_compact = ""
            if inline_date:
                with contextlib.suppress(arrow.ParserError, ValueError, TypeError):
                    day = arrow.get(str(ev.start)[:8], "YYYYMMDD")
                    bar_fmt = theme.durations.dates.format
                    start_date = format_arrow_date(day, bar_fmt)
                    start_compact = format_arrow_date(day, compact_date_format(bar_fmt))
            content = dataclasses.replace(
                content,
                wbs="",
                start_date=start_date,
                start_date_compact=start_compact,
                end_date="",
                end_date_compact="",
                continues_before=False,
                continues_after=False,
            )
            rows = max(1, rows_for_height(requested_rows, p.label_h, appearance.style))
            plan = plan_bar(config, content, appearance, p.label_w, rows)
            draw_duration_bar(self, config, plan, appearance, p.x_label, p.y_label, p.label_w, p.label_h, event=ev)
            record_bar_notices(self, ev, bar_exceptions(plan, content, requested_rows))

            if axis_date:
                # Date on the opposite side of the axis from the bar,
                # anchored at the marker (not the displaced bar).
                try:
                    date_text = format_arrow_date(arrow.get(ev.start, "YYYYMMDD"), date_fmt)
                except Exception:
                    date_text = ""
                if date_text:
                    date_side = opposite(p.side)
                    if direction is Orientation.HORIZONTAL:
                        if date_side is Side.PRIMARY:
                            dx, dy = p.x_dot, p.y_dot - date_offset
                        else:
                            dx, dy = p.x_dot, p.y_dot + date_offset + date_size
                        anchor = "middle"
                    else:
                        if date_side is Side.PRIMARY:
                            dx = p.x_dot + date_offset
                            dy = p.y_dot + date_size * 0.35
                            anchor = "start"
                        else:
                            dx = p.x_dot - date_offset
                            dy = p.y_dot + date_size * 0.35
                            anchor = "end"
                    self._draw_text(
                        dx,
                        dy,
                        date_text,
                        date_font,
                        date_size,
                        fill=date_color,
                        anchor=anchor,
                        css_class="ec-event-date",
                    )

            self.drawing.append(drawsvg.Raw("</g>"))

    def _draw_axis(
        self,
        config: CalendarConfig,
        axis_origin: tuple[float, float],
        axis_end: tuple[float, float],
    ) -> None:
        """Draw the main axis line, styled by ``lines.axis`` (markers included)."""
        draw_line(self, config.theme_v3.lines.axis, axis_origin, axis_end, css_class="ec-axis-line")
