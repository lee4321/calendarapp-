"""
Blockplan SVG renderer — a spreadsheet-like program plan.

Page anatomy (top to bottom):

    ┌────────────┬──────────────────────────────────────────┐
    │ heading    │  top time bands (one row per band dict)  │
    ├────────────┼──────────────────────────────────────────┤
    │ lane label │  swimlane 1: durations / events sections │
    │ lane label │  swimlane 2: …                           │
    ├────────────┼──────────────────────────────────────────┤
    │ heading    │  bottom time bands                       │
    └────────────┴──────────────────────────────────────────┘

The swimlane label cells occupy ``blockplan_label_column_ratio`` of the
width and the band heading cells ``blockplan_band_label_column_ratio``
(default: the same).  The timeline starts after the wider of the two and
each set of cells ends where it starts; everything right of that is the
timeline area, where X positions
come from `Span.boundary()`: each *visible* day (see
``shared.date_utils.visible_days``) gets an equal slice, so hidden
weekends take no space.

Inputs: raw event dicts (converted to ``shared.data_models.Event``),
band dicts from ``blockplan_top/bottom_time_bands``, and swimlane defs
from ``blockplan_swimlanes`` — all typically authored in a theme's
``blockplan:`` section.  Style precedence per drawn item is
token (`_tk`) → element style (``config.get_*_style``) → legacy
``blockplan_*`` config fields.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import arrow
import drawsvg

from config import role_styles
from config.config import get_font_path
from renderers.details_record import KIND_BAR_NO_ROOM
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
from renderers.svg_base import BaseSVGRenderer
from renderers.text_utils import string_width
from renderers.timescale import ScaleContext, draw_cells, draw_headings, draw_vfills, draw_vlines, plan_rows
from renderers.today_line import draw_today
from shared.data_models import Event
from shared.date_utils import format_arrow_date, visible_days
from shared.duration_bar import bar_height, rows_for_height
from shared.item_order import TYPE_TOKENS, sort_events, sort_key_for_stable
from shared.palettes import event_colors
from shared.rule_engine import StyleEngine, StyleResult
from shared.span import Frame, Span
from shared.wbs_filter import wbs_group, wbs_group_colors, wbs_sort_key


def _blockplan_style_rules(config: CalendarConfig) -> list:
    """The theme's conditional style rules, for the StyleEngine."""
    return role_styles.style_rules(config.theme_v3)


def lane_pages(lanes: list[dict[str, Any]], config: CalendarConfig) -> list[list[dict[str, Any]]]:
    """*lanes* split into pages of at most ``blockplan.max_lanes`` (0 = all on one page).

    Always at least one page, so a chart with no lanes still draws its
    frame and timescale.
    """
    per_page = int(config.theme_v3.blockplan.max_lanes)
    if per_page <= 0 or len(lanes) <= per_page:
        return [list(lanes)]
    return [lanes[i : i + per_page] for i in range(0, len(lanes), per_page)]


if TYPE_CHECKING:
    from config.config import CalendarConfig
    from shared.db_access import CalendarDB
    from visualizers.base import CoordinateDict


class BlockPlanRenderer(BaseSVGRenderer):
    """Renderer for the blockplan spreadsheet-like visualization.

    Per-render state: `_render_content()` populates the token cache
    (``self._tokens`` via ``TOKENS`` below) and ``self._style_engine``
    (a ``StyleEngine`` over the theme's ``style_rules``); everything
    else is passed as arguments — there is no other instance state to
    initialize.  Entry point is ``render()`` on the base class, which
    calls `_render_content()` here.
    """

    # Tokens pre-resolved once per render; see BaseSVGRenderer._populate_tokens.
    TOKEN_VISUALIZER = "blockplan"
    TOKENS = (
        "text:event_name",
        "text:event_notes",
        "text:event_date",
        "text:duration_date",
        "text:band_label",
        "text:swimlane_label",
        "text:label",
        "text:heading",
        "box:band",
        "box:duration",
        "box:event",
        "box:milestone",
        "line:grid",
        "icon:event",
        "icon:milestone",
    )

    def _render_content(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        events: list,
        db: CalendarDB,
    ) -> tuple[int, list]:
        """Assemble every page: bands, vertical lines, then that page's swimlanes.

        Lanes past ``blockplan.max_lanes`` continue on further pages
        (``_p2``, ``_p3`` …), each over the same dates and timescale, so
        the pages stack.  Every lane is the same height on every page.

        Draw order on a page matters — later calls paint on top:
        top bands → rule-driven vertical lines / column fills (swimlane
        region only) → top separator → swimlanes (frames, labels,
        durations, events) → today line → bottom separator → bottom
        bands.  Returns ``(0, [])``: blockplan never overflows.
        """
        area_x, area_y, area_w, area_h = coordinates.get("BlockPlanArea", (0.0, 0.0, config.pageX, config.pageY))

        plan = getattr(self, "_page_plan", None) or self._paginate(config, events)
        self._page_plan = None
        if plan is None:
            return 0, []
        start, end, visible_days, event_objects, swimlanes, lane_events, lane_pages = plan
        self._extra_page_count = 0
        self._page_total = len(lane_pages)

        self._populate_tokens(config)
        self._style_engine = StyleEngine(_blockplan_style_rules(config))

        def _label_col_w(ratio: float) -> float:
            return min(area_w * 0.45, max(80.0, area_w * ratio))

        lane_label_w = _label_col_w(float(config.theme_v3.blockplan.label_column_ratio))
        band_ratio = config.theme_v3.blockplan.band_label_column_ratio
        band_label_w = lane_label_w if band_ratio is None else _label_col_w(float(band_ratio))
        # Bands and lanes share one timeline: it starts after the wider label
        # column, and each set of label cells ends where it starts.
        label_col_w = max(lane_label_w, band_label_w)
        timeline_x = area_x + label_col_w
        timeline_w = max(1.0, area_w - label_col_w)
        band_left_x = timeline_x - band_label_w
        lane_left_x = timeline_x - lane_label_w

        # The shared timescale: primary rows above the swimlanes, secondary below.
        # Their combined height is capped so the swimlane region keeps positive height.
        theme = config.theme_v3
        span = Span(visible_days, timeline_x, timeline_x + timeline_w)
        frame = Frame(span)
        scale_ctx = ScaleContext(theme, config, db, event_objects)
        primary = plan_rows(theme.timescale.primary, span, scale_ctx, full_days=visible_days, max_height=area_h)
        secondary = plan_rows(
            theme.timescale.secondary, span, scale_ctx, full_days=visible_days, max_height=area_h - primary.height
        )

        lanes_top = area_y + primary.height
        region_bottom = area_y + area_h - secondary.height
        # One lane height for every page: the fullest page fills the region.
        lane_slots = max(1, max(len(page) for page in lane_pages))
        lane_h = max(1.0, region_bottom - lanes_top) / lane_slots

        self._load_icon_svg_cache(db)

        # Run-wide state: colors and duration numbers mean one thing on every page.
        self._event_palette = event_colors(theme, db, config.get_text_style("ec-event-name").color)
        self._duration_group_colors = self._wbs_group_colors(config, event_objects, self._event_palette)
        self._number_counts = Counter(e.number_icon for e in event_objects if e.number_icon)
        for group, group_color in self._duration_group_colors.items():
            self._note_color(group_color, group, "wbs group")
        self._note_visible_days(day.strftime("%Y%m%d") for day in visible_days)
        self._note_lanes(event_objects, lane_events, swimlanes)

        page_one_drawing = self._drawing
        for number, page_lanes in enumerate(lane_pages, start=1):
            if number > 1:
                self._begin_continuation_page(config, coordinates, number)
            for lane in page_lanes:
                for event in [*lane["events"], *lane["durations"]]:
                    note = self._details_note(event)
                    if note is not None and note.page is None:
                        note.page = number
            self._draw_page(
                config=config,
                lanes=page_lanes,
                start=start,
                end=end,
                visible_days=visible_days,
                frame=frame,
                primary=primary,
                secondary=secondary,
                area_x=area_x,
                area_y=area_y,
                area_w=area_w,
                band_left_x=band_left_x,
                band_label_w=band_label_w,
                lane_left_x=lane_left_x,
                timeline_x=timeline_x,
                timeline_w=timeline_w,
                lanes_top=lanes_top,
                lanes_bottom=region_bottom if len(lane_pages) == 1 else lanes_top + lane_h * len(page_lanes),
            )
            if number > 1:
                self._save_continuation_page(config, number)

        # The base class saves whatever is in _drawing as page 1.
        self._drawing = page_one_drawing
        self._page_number = 1
        return 0, []

    def _paginate(self, config: CalendarConfig, events: list) -> tuple | None:
        """Route events into lanes and split the lanes into pages.

        Lanes are assigned once over every lane, then chunked by
        ``blockplan.max_lanes`` (0 = no limit), so routing never depends on
        the page size.  None when the range shows no day.
        """
        range_start = str(config.userstart or config.adjustedstart)
        range_end = str(config.userend or config.adjustedend)
        start = arrow.get(range_start, "YYYYMMDD").date()
        end = arrow.get(range_end, "YYYYMMDD").date()
        if end < start:
            start, end = end, start
        days = self._visible_days(start, end, int(config.weekend_style))
        if not days:
            return None
        event_objects = [Event.from_dict(e) for e in events]
        swimlanes = [dict(lane) for lane in config.theme_v3.blockplan.swimlanes]
        lane_events = self._assign_events_to_lanes(config, event_objects, swimlanes)
        return start, end, days, event_objects, swimlanes, lane_events, lane_pages(lane_events, config)

    def _count_pages(self, config, coordinates, events, db) -> int:
        """Plan the pages before page 1's chrome is drawn, and keep the plan."""
        self._page_plan = self._paginate(config, events)
        return len(self._page_plan[-1]) if self._page_plan else 1

    def _draw_page(
        self,
        *,
        config: CalendarConfig,
        lanes: list[dict[str, Any]],
        start: date,
        end: date,
        visible_days: list[date],
        frame: Frame,
        primary: Any,
        secondary: Any,
        area_x: float,
        area_y: float,
        area_w: float,
        band_left_x: float,
        band_label_w: float,
        lane_left_x: float,
        timeline_x: float,
        timeline_w: float,
        lanes_top: float,
        lanes_bottom: float,
    ) -> None:
        """Draw one page: the timescale above and below *lanes*, which fill lanes_top..lanes_bottom."""
        theme = config.theme_v3

        # ── top rows ──────────────────────────────────────────────────────────
        draw_cells(self, primary, frame, area_y)
        draw_headings(
            self, primary, band_left_x, band_label_w, area_y, theme.timescale.heading_align, theme.boxes.header
        )

        # ── vertical lines and column fills (swimlane region only) ────────────
        for stack in (primary, secondary):
            draw_vfills(self, stack, frame, lanes_top, lanes_bottom)
            draw_vlines(self, stack, frame, lanes_top, lanes_bottom)

        # ── separator between top bands and swimlanes ─────────────────────────
        _grid_color, _grid_w, _grid_op, _grid_dash = self._grid_stroke(config)
        self._draw_line(
            area_x,
            lanes_top,
            area_x + area_w,
            lanes_top,
            stroke=_grid_color,
            stroke_width=_grid_w,
            stroke_opacity=_grid_op,
            stroke_dasharray=_grid_dash,
            css_class="ec-separator",
        )

        # ── swimlanes ─────────────────────────────────────────────────────────
        self._draw_swimlanes(
            config=config,
            lane_defs=lanes,
            start=start,
            end=end,
            visible_days=visible_days,
            left_x=lane_left_x,
            timeline_x=timeline_x,
            timeline_w=timeline_w,
            top_y=lanes_top,
            bottom_y=lanes_bottom,
        )

        draw_today(self, theme, frame, lanes_top, lanes_bottom)

        # ── separator + bottom rows (drawn after swimlanes) ───────────────────
        if secondary.rows:
            self._draw_line(
                area_x,
                lanes_bottom,
                area_x + area_w,
                lanes_bottom,
                stroke=_grid_color,
                stroke_width=_grid_w,
                stroke_opacity=_grid_op,
                stroke_dasharray=_grid_dash,
                css_class="ec-separator",
            )
            draw_cells(self, secondary, frame, lanes_bottom)
            draw_headings(
                self,
                secondary,
                band_left_x,
                band_label_w,
                lanes_bottom,
                theme.timescale.heading_align,
                theme.boxes.header,
            )

    def _grid_stroke(
        self,
        config: CalendarConfig,
    ) -> tuple[str, float, float, str | None]:
        """Stroke attrs for blockplan grid lines: ``line:grid``, else ``ec-grid-line``.

        The dash comes from ``line:grid`` alone; a theme may bind ``ec-grid-line``
        to a dashed calendar grid that blockplan never drew with.
        """
        tk_grid = self._tk("line:grid")
        element = config.get_line_style("ec-grid-line")
        color = tk_grid.get("color") or element.color
        width = tk_grid.get("width") if tk_grid.get("width") is not None else element.width
        opacity = tk_grid.get("opacity") if tk_grid.get("opacity") is not None else element.opacity
        dasharray = tk_grid.get("dasharray") or None
        return color, float(width), float(opacity), dasharray

    @staticmethod
    def _resolve_color_list(
        fill_color: Any,
        fill_palette: Any,
        db: CalendarDB,
    ) -> list[str]:
        """Return an ordered color list for cycling across band segments.

        Resolution priority:
        1. ``fill_color`` when it is already a list of color strings.
        2. ``fill_color`` when it is a named palette in the database.
        3. ``fill_palette`` when it is already a list of color strings.
        4. ``fill_palette`` when it is a named palette in the database.
        5. Empty list — caller should fall back to ``fill_color`` as a plain
           single-color string.
        """
        _resolver = getattr(db, "resolve_color_name", None) if db is not None else None

        def _resolve(c: str) -> str:
            return _resolver(c) if _resolver else c

        # fill_color as explicit list
        if isinstance(fill_color, list):
            colors = [_resolve(str(c)) for c in fill_color if c]
            if colors:
                return colors
        # fill_color as named palette
        if isinstance(fill_color, str) and fill_color:
            resolved = db.get_palette(fill_color)
            if resolved:
                return resolved
        # fill_palette as explicit list
        if isinstance(fill_palette, list):
            colors = [_resolve(str(c)) for c in fill_palette if c]
            if colors:
                return colors
        # fill_palette as named palette
        if isinstance(fill_palette, str) and fill_palette:
            resolved = db.get_palette(fill_palette)
            if resolved:
                return resolved
        return []

    @staticmethod
    def _event_matches_lane(event: Event, lane: dict[str, Any]) -> bool:
        """Legacy lane matcher for swimlane defs carrying a ``match:`` dict.

        Criteria (all present keys must pass; an empty match accepts
        everything): ``wbs_prefixes``, ``resource_groups``/``groups``,
        ``resource_names_contains``, ``task_contains``,
        ``notes_contains``, ``milestone``, ``rollup``,
        ``event_type`` ("duration"/"event"/"any"), and ``priority``
        (int or list) / ``priority_min`` / ``priority_max``.

        """
        match = lane.get("match", {}) if isinstance(lane, dict) else {}
        if not isinstance(match, dict) or not match:
            return True

        def _lc(v: Any) -> str:
            return str(v or "").strip().lower()

        def _list(v: Any) -> list[str]:
            if not isinstance(v, list):
                return []
            return [_lc(x) for x in v if _lc(x)]

        wbs_prefixes = _list(match.get("wbs_prefixes"))
        if wbs_prefixes:
            wbs = _lc(event.wbs)
            if not any(wbs.startswith(prefix) for prefix in wbs_prefixes):
                return False

        groups = _list(match.get("resource_groups") or match.get("groups"))
        if groups:
            group = _lc(event.resource_group)
            if group not in groups:
                return False

        resource_terms = _list(match.get("resource_names_contains"))
        if resource_terms:
            names = _lc(event.resource_names)
            if not any(term in names for term in resource_terms):
                return False

        task_terms = _list(match.get("task_contains"))
        if task_terms:
            name = _lc(event.task_name)
            if not any(term in name for term in task_terms):
                return False

        note_terms = _list(match.get("notes_contains"))
        if note_terms:
            notes = _lc(event.notes)
            if not any(term in notes for term in note_terms):
                return False

        if "milestone" in match and bool(match.get("milestone")) != bool(event.milestone):
            return False
        if "rollup" in match and bool(match.get("rollup")) != bool(event.rollup):
            return False

        event_type = _lc(match.get("event_type", "any"))
        if event_type == "duration" and not event.is_duration:
            return False
        if event_type == "event" and event.is_duration:
            return False

        # Priority filtering: exact list, exact int, or min/max range.
        priority_filter = match.get("priority")
        if priority_filter is not None:
            allowed = [int(p) for p in priority_filter] if isinstance(priority_filter, list) else [int(priority_filter)]
            if event.priority not in allowed:
                return False
        priority_min = match.get("priority_min")
        if priority_min is not None and event.priority < int(priority_min):
            return False
        priority_max = match.get("priority_max")
        return not (priority_max is not None and event.priority > int(priority_max))

    def _note_lanes(
        self,
        events: list[Event],
        lane_events: list[dict[str, Any]],
        swimlanes: list[dict[str, Any]],
    ) -> None:
        """Record each item's lane, and report every item no lane took."""
        from renderers.details_record import KIND_UNASSIGNED_LANE

        record = self._details
        if record is None:
            return
        placed: set[int] = set()
        for lane in lane_events:
            name = str(lane.get("name") or "")
            for event in [*lane["events"], *lane["durations"]]:
                placed.add(id(event))
                note = record.note_for(event)
                if name and name not in (note.lane or "").split(", "):
                    note.lane = f"{note.lane}, {name}" if note.lane else name
        if not swimlanes:
            return
        for event in events:
            if id(event) not in placed:
                record.add_exception(
                    KIND_UNASSIGNED_LANE,
                    event.task_name or "",
                    str(event.start)[:8],
                    detail="no swimlane matched it, and the unmatched lane is off",
                    event=event,
                )

    def _note_lane_bar(
        self,
        event: Event,
        color: str,
        style: StyleResult,
        group_color: str | None,
        continues_left: bool,
        continues_right: bool,
    ) -> None:
        """Record a drawn duration bar: its color, its source, and its clipping."""
        from renderers.details_record import DRAWN_PARTIAL

        note = self._details_note(event)
        if note is None:
            return
        note.assigned_color = color
        if style.fill_color:
            note.color_source = "style rule"
        elif group_color:
            note.color_source = "wbs group"
        elif event.color:
            note.color_source = "event color"
        else:
            note.color_source = "palette"
        with self._event_scope(event):
            self._note_mark("bar", color)
        if continues_left or continues_right:
            note.continues_before = note.continues_before or continues_left
            note.continues_after = note.continues_after or continues_right
            note.mark_drawn(DRAWN_PARTIAL)

    def _assign_events_to_lanes(
        self,
        config: CalendarConfig,
        events: list[Event],
        lanes: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Bucket events into swimlanes; returns one dict per lane.

        Routing uses each lane def's ``match:`` dict, honoring
        ``blockplan_lane_match_mode`` ("first" or "all" — "all" lets one
        event appear in several lanes).  Events matched to no lane land
        in the optional unmatched lane
        (``blockplan_show_unmatched_lane`` / ``blockplan_unmatched_lane_name``).
        Each returned dict: {name, lane (the def), events, durations}.

        With no lane defs there are no swimlanes: every item goes into a
        single unlabeled lane.
        """
        if not lanes:
            return [
                {
                    "name": "",
                    "lane": {},
                    "events": [e for e in events if not e.is_duration and self._events_shown(config)],
                    "durations": [e for e in events if e.is_duration and config.includedurations],
                }
            ]

        result: list[dict[str, Any]] = []
        for lane in lanes:
            name = str(lane.get("name", "Lane")).strip() or "Lane"
            result.append(
                {
                    "name": name,
                    "lane": lane,
                    "events": [],
                    "durations": [],
                }
            )

        mode = str(config.theme_v3.blockplan.lane_match_mode or "first").lower()
        take_events = self._events_shown(config)
        unmatched_events: list[Event] = []

        for event in events:
            matched = False
            for lane in result:
                if self._event_matches_lane(event, lane["lane"]):
                    matched = True
                    if event.is_duration and config.includedurations:
                        lane["durations"].append(event)
                    elif (not event.is_duration) and take_events:
                        lane["events"].append(event)
                    if mode != "all":
                        break
            if not matched:
                unmatched_events.append(event)

        if config.theme_v3.blockplan.show_unmatched_lane and unmatched_events:
            unmatched = {
                "name": config.theme_v3.blockplan.unmatched_lane_name,
                "lane": {"name": config.theme_v3.blockplan.unmatched_lane_name},
                "events": [e for e in unmatched_events if (not e.is_duration and take_events)],
                "durations": [e for e in unmatched_events if (e.is_duration and config.includedurations)],
            }
            result.append(unmatched)

        return result

    @staticmethod
    def _events_shown(config: CalendarConfig) -> bool:
        """Whether lanes hold single-day items: ``blockplan.show_events`` and not ``--noevents``."""
        return bool(config.includeevents and config.theme_v3.blockplan.show_events)

    @staticmethod
    def _wbs_group_colors(config: CalendarConfig, events: list[Event], palette: list[str]) -> dict[str, str]:
        """One ``palettes.event`` color per WBS group of the page's duration bars.

        Built once per page over every lane, so a family keeps its color
        across swimlanes.  Bars without a WBS are left out and keep the
        event-color / priority assignment.  ``{}`` when grouping is off.
        """
        depth = int(config.theme_v3.durations.wbs_group_depth)
        grouped = [e for e in events if e.is_duration and (e.wbs or "").strip()]
        return wbs_group_colors(grouped, depth, palette)

    @staticmethod
    def _duration_rows(
        events: list[Event],
        lane_top: float,
        lane_bottom: float,
        wbs_group_depth: int = 0,
        order: list[str | dict[str, Any]] | None = None,
        reach: dict[int, tuple[float, float]] | None = None,
    ) -> list[tuple[Event, int]]:
        """Row packing for duration bars: each bar takes the first row
        where it overlaps no bar (dates compare as YYYYMMDD strings).
        With ``reach`` (see `_bar_reach`), bars must also stay clear of the
        room their neighbours take along the row.
        Returns (event, row_index) pairs; row count drives the per-row
        height in `_draw_lane_durations`.

        With ``wbs_group_depth`` 0 bars are placed in ``order`` (the shared
        item_placement_order).  Above 0, bars sharing their first
        ``wbs_group_depth`` WBS segments form a family, placed in WBS order
        (numeric, WBS-less bars last) — this family/leader assignment is
        blockplan's own higher-order placement and sits above the common
        sort.  A family's leaders — its rollups, or the bar whose WBS is the
        family code — go first, and its other bars are kept in rows below
        every leader, so the root reads as the family's header, with
        ``order`` as the tiebreak both within a family and for its leaders.
        Rows skipped for that stay open to other families.
        """
        if not events:
            return []

        order = order if order is not None else ["wbs", "start_date"]

        def item_key(e: Event) -> tuple:
            return sort_key_for_stable(e, order)

        groups: dict[int, str] = {}
        if wbs_group_depth > 0:
            groups = {id(e): wbs_group(e.wbs, wbs_group_depth) for e in events}

        def is_leader(e: Event) -> bool:
            group = groups.get(id(e), "")
            return bool(group) and (bool(e.rollup) or (e.wbs or "").strip() == group)

        if groups:
            ordered = sorted(
                events,
                key=lambda e: (
                    0 if groups[id(e)] else 1,
                    wbs_sort_key(groups[id(e)]),
                    0 if is_leader(e) else 1,
                    wbs_sort_key(e.wbs),
                    item_key(e),
                ),
            )
        else:
            ordered = sorted(events, key=item_key)

        reach = reach or {}

        def clash(event: Event, other: Event) -> bool:
            if event.start <= other.end and other.start <= event.end:
                return True
            mine, theirs = reach.get(id(event)), reach.get(id(other))
            return bool(mine and theirs and mine[0] < theirs[1] - 1e-6 and theirs[0] < mine[1] - 1e-6)

        row_spans: list[list[Event]] = []
        leader_rows: dict[str, int] = {}
        placed: list[tuple[Event, int]] = []
        for event in ordered:
            group = groups.get(id(event), "")
            row = leader_rows.get(group, -1) + 1 if group and not is_leader(event) else 0
            while row < len(row_spans) and any(clash(event, other) for other in row_spans[row]):
                row += 1
            while len(row_spans) <= row:
                row_spans.append([])
            row_spans[row].append(event)
            if is_leader(event):
                leader_rows[group] = max(leader_rows.get(group, -1), row)
            placed.append((event, row))
        return placed

    @staticmethod
    def _event_rows(
        events: list[Event],
        min_separation_days: int = 2,
        order: list[str | dict[str, Any]] | None = None,
    ) -> list[tuple[Event, int]]:
        """Row packing for point events (markers + labels): an event
        joins a row only when it starts ``min_separation_days`` after
        the row's previous event, so labels don't collide."""
        if not events:
            return []
        order = order if order is not None else ["wbs", "start_date"]
        ordered = sorted(events, key=lambda e: sort_key_for_stable(e, order))
        last_start: list[str] = []
        placed: list[tuple[Event, int]] = []
        for event in ordered:
            row = 0
            while row < len(last_start):
                try:
                    d0 = arrow.get(last_start[row], "YYYYMMDD").date()
                    d1 = arrow.get(event.start, "YYYYMMDD").date()
                    if (d1 - d0).days >= min_separation_days:
                        break
                except Exception:
                    break
                row += 1
            if row == len(last_start):
                last_start.append(event.start)
            else:
                last_start[row] = event.start
            placed.append((event, row))
        return placed

    def _draw_swimlanes(
        self,
        *,
        config: CalendarConfig,
        lane_defs: list[dict[str, Any]],
        start: date,
        end: date,
        visible_days: list[date],
        left_x: float,
        timeline_x: float,
        timeline_w: float,
        top_y: float,
        bottom_y: float,
    ) -> None:
        """Draw the swimlane region: equal-height lanes between the bands.

        Each lane splits horizontally at ``split_ratio`` (per-lane
        ``split_ratio`` key, else ``blockplan_lane_split_ratio``) into an
        upper and lower content section; ``item_placement_order`` decides
        whether durations or events/milestones take the upper one.  A
        ratio of 0.0 or 1.0 removes the divider — the sections are then
        sized proportionally to how many packed rows each type needs.
        With single-day items off (``blockplan.show_events`` false or
        ``--noevents``) there is no split: durations fill the lane.
        """
        lane_count = max(1, len(lane_defs))
        total_h = max(1.0, bottom_y - top_y)
        lane_h = total_h / lane_count

        # Determine from item_placement_order which content type occupies the upper section.
        # The first type token present decides; no type token → durations on top (default).
        order = list(config.theme_v3.events.item_placement_order)
        type_tokens_in_order = [t for t in order if isinstance(t, str) and t in TYPE_TOKENS]
        durations_upper = not type_tokens_in_order or type_tokens_in_order[0] == "durations"

        global_split_ratio = float(config.theme_v3.blockplan.lane_split_ratio)
        events_shown = self._events_shown(config)

        for idx, lane in enumerate(lane_defs):
            lane_top = top_y + (idx * lane_h)
            lane_bottom = lane_top + lane_h

            # Per-lane split_ratio overrides the global default.
            lane_cfg = lane.get("lane", {})
            raw_sr = lane_cfg.get("split_ratio", None)
            split_ratio = float(raw_sr if raw_sr is not None else global_split_ratio)
            split_ratio = max(0.0, min(1.0, split_ratio))
            if not events_shown:
                # No single-day items: duration bars take the whole lane.
                split_ratio = 1.0

            # split = Y position of dividing line.
            # split_ratio = fraction of lane_h for the upper section.
            split = lane_top + lane_h * split_ratio
            show_split_line = 0.0 < split_ratio < 1.0

            # Per-lane visual style overrides (fall back to global config values).
            _lane_heading_cell_style = config.get_box_style("ec-heading-cell")
            _lg_color, _lg_w, _lg_op, _lg_dash = self._grid_stroke(config)
            heading_fill = lane_cfg.get("fill_color") or _lane_heading_cell_style.fill
            timeline_fill = lane_cfg.get("timeline_fill_color") or "none"

            # Lane framing
            self._draw_rect(
                left_x,
                lane_top,
                timeline_x - left_x,
                lane_h,
                fill=heading_fill,
                fill_opacity=_lane_heading_cell_style.fill_opacity,
                stroke=_lg_color,
                stroke_width=_lg_w,
                stroke_opacity=_lg_op,
                stroke_dasharray=_lg_dash,
                css_class="ec-heading-cell",
            )
            self._draw_rect(
                timeline_x,
                lane_top,
                timeline_w,
                lane_h,
                fill=timeline_fill,
                fill_opacity=config.get_box_style("ec-band-cell").fill_opacity,
                stroke=_lg_color,
                stroke_width=_lg_w,
                stroke_opacity=_lg_op,
                stroke_dasharray=_lg_dash,
                css_class="ec-band-cell",
            )
            if show_split_line:
                self._draw_line(
                    timeline_x,
                    split,
                    timeline_x + timeline_w,
                    split,
                    stroke=_lg_color,
                    stroke_width=_lg_w,
                    stroke_opacity=_lg_op,
                    stroke_dasharray=_lg_dash,
                    css_class="ec-separator",
                )

            # Lane label (single or multiline), with configurable alignment.
            self._draw_lane_label(
                config=config,
                lane_name=lane["name"],
                lane_cfg=lane_cfg,
                left_x=left_x,
                right_x=timeline_x,
                lane_bottom=lane_bottom,
                lane_top=lane_top,
            )

            durations = lane.get("durations", [])
            events = lane.get("events", [])
            if not show_split_line:
                # No divider line (ratio 0.0 or 1.0).  When both content types
                # are present, split the lane proportional to the number of rows
                # each type needs so items from different types never overlap.
                # When only one type is present, it gets the full lane.
                if durations and events:
                    dur_placed = self._duration_rows(
                        durations,
                        lane_top,
                        lane_bottom,
                        int(config.theme_v3.durations.wbs_group_depth),
                        config.theme_v3.events.item_placement_order,
                        reach=self._bar_reach(
                            config,
                            durations,
                            Span(visible_days, timeline_x, timeline_x + timeline_w),
                            start,
                            end,
                        ),
                    )
                    dur_row_count = max((r for _, r in dur_placed), default=0) + 1
                    evt_row_count = (
                        max(
                            (r for _, r in self._event_rows(events, order=config.theme_v3.events.item_placement_order)),
                            default=0,
                        )
                        + 1
                    )
                    shared_row_h = lane_h / (dur_row_count + evt_row_count)
                    if durations_upper:
                        dur_sect_top = lane_top
                        dur_sect_bot = lane_top + dur_row_count * shared_row_h
                        evt_sect_top = dur_sect_bot
                        evt_sect_bot = lane_bottom
                    else:
                        evt_sect_top = lane_top
                        evt_sect_bot = lane_top + evt_row_count * shared_row_h
                        dur_sect_top = evt_sect_bot
                        dur_sect_bot = lane_bottom
                    self._draw_lane_durations(
                        config=config,
                        events=durations,
                        start=start,
                        end=end,
                        visible_days=visible_days,
                        timeline_x=timeline_x,
                        timeline_w=timeline_w,
                        top=dur_sect_top,
                        bottom=dur_sect_bot,
                    )
                    self._draw_lane_events(
                        config=config,
                        events=events,
                        start=start,
                        end=end,
                        visible_days=visible_days,
                        timeline_x=timeline_x,
                        timeline_w=timeline_w,
                        top=evt_sect_top,
                        bottom=evt_sect_bot,
                    )
                else:
                    # Only one type present — give it the full lane.
                    self._draw_lane_durations(
                        config=config,
                        events=durations,
                        start=start,
                        end=end,
                        visible_days=visible_days,
                        timeline_x=timeline_x,
                        timeline_w=timeline_w,
                        top=lane_top,
                        bottom=lane_bottom,
                    )
                    self._draw_lane_events(
                        config=config,
                        events=events,
                        start=start,
                        end=end,
                        visible_days=visible_days,
                        timeline_x=timeline_x,
                        timeline_w=timeline_w,
                        top=lane_top,
                        bottom=lane_bottom,
                    )
            elif durations_upper:
                self._draw_lane_durations(
                    config=config,
                    events=durations,
                    start=start,
                    end=end,
                    visible_days=visible_days,
                    timeline_x=timeline_x,
                    timeline_w=timeline_w,
                    top=lane_top,
                    bottom=split,
                )
                self._draw_lane_events(
                    config=config,
                    events=events,
                    start=start,
                    end=end,
                    visible_days=visible_days,
                    timeline_x=timeline_x,
                    timeline_w=timeline_w,
                    top=split,
                    bottom=lane_bottom,
                )
            else:
                self._draw_lane_events(
                    config=config,
                    events=events,
                    start=start,
                    end=end,
                    visible_days=visible_days,
                    timeline_x=timeline_x,
                    timeline_w=timeline_w,
                    top=lane_top,
                    bottom=split,
                )
                self._draw_lane_durations(
                    config=config,
                    events=durations,
                    start=start,
                    end=end,
                    visible_days=visible_days,
                    timeline_x=timeline_x,
                    timeline_w=timeline_w,
                    top=split,
                    bottom=lane_bottom,
                )

    @staticmethod
    def _bar_x(span: Span, event: Event, start: date, end: date) -> tuple[float, float] | None:
        """The x extent of *event*'s bar within ``start``..``end``; None when it has none."""
        try:
            ev_start = arrow.get(event.start, "YYYYMMDD").date()
            ev_end = arrow.get(event.end, "YYYYMMDD").date()
        except Exception:
            return None
        if ev_end < start or ev_start > end:
            return None
        x0 = span.boundary(max(ev_start, start))
        x1 = span.boundary(min(ev_end, end) + timedelta(days=1))
        return (x0, x1) if x1 > x0 else None

    def _bar_reach(
        self,
        config: CalendarConfig,
        events: list[Event],
        span: Span,
        start: date,
        end: date,
    ) -> dict[int, tuple[float, float]]:
        """The room each bar takes along its row, by ``id(event)``.

        A bar shorter than its icon draws the icon past both ends, so it
        needs that much clear of its neighbours.
        """
        icon_size = bar_appearance(config, None, "white").style.icon_size
        reach: dict[int, tuple[float, float]] = {}
        for event in events:
            extent = self._bar_x(span, event, start, end)
            if extent is None:
                continue
            x0, x1 = extent
            overhang = max(0.0, (icon_size - (x1 - x0)) / 2.0)
            reach[id(event)] = (x0 - overhang, x1 + overhang)
        return reach

    def _draw_lane_durations(
        self,
        *,
        config: CalendarConfig,
        events: list[Event],
        start: date,
        end: date,
        visible_days: list[date],
        timeline_x: float,
        timeline_w: float,
        top: float,
        bottom: float,
    ) -> None:
        """Draw one lane section's duration bars as standard duration bars.

        Bars are packed into rows (`_duration_rows`) and clamped to the
        visible range.  A row is never made too short for one row of bar
        text: bars in rows past the section's height are reported instead
        of drawn.  A bar the theme gives two rows falls back to one where
        its row is not tall enough.
        """
        if not events:
            return
        span = Span(visible_days, timeline_x, timeline_x + timeline_w)
        rows = self._duration_rows(
            events,
            top,
            bottom,
            int(config.theme_v3.durations.wbs_group_depth),
            config.theme_v3.events.item_placement_order,
            reach=self._bar_reach(config, events, span, start, end),
        )
        row_count = max((r for _, r in rows), default=0) + 1
        section_h = bottom - top

        # Bars are centred in their rows, so the space between adjacent rows'
        # bars is row_h - bar_h.  Without a configured gap a bar may take 95%.
        gap = config.theme_v3.blockplan.duration_row_gap

        def room(row_h: float) -> float:
            return row_h * 0.95 if gap is None else row_h - max(0.0, float(gap))

        one_row = bar_height(1, bar_appearance(config, None, "white").style)
        least_row_h = one_row / 0.95 if gap is None else one_row + max(0.0, float(gap))
        capacity = min(row_count, int((section_h + 1e-6) // least_row_h))
        row_h = section_h / capacity if capacity else 0.0

        requested = bar_rows(config, "blockplan")
        palette_default = config.get_text_style("ec-event-name").color
        for event, row in rows:
            extent = self._bar_x(span, event, start, end)
            if extent is None:
                continue
            x0, x1 = extent
            ev_start = arrow.get(event.start, "YYYYMMDD").date()
            ev_end = arrow.get(event.end, "YYYYMMDD").date()

            palette = self._event_palette or [palette_default]
            group_colors: dict[str, str] = getattr(self, "_duration_group_colors", {})
            group_color = group_colors.get(wbs_group(event.wbs, int(config.theme_v3.durations.wbs_group_depth)))
            fallback = group_color or event.color or palette[event.priority % len(palette)]
            style_engine = getattr(self, "_style_engine", None)
            rule = style_engine.evaluate_event(event) if style_engine is not None else StyleResult()
            appearance = bar_appearance(config, rule, fallback)

            rows_fit = rows_for_height(requested, room(row_h), appearance.style) if row < capacity else 0
            if not rows_fit:
                record_bar_notices(self, event, [(KIND_BAR_NO_ROOM, "its lane has no height left for another row")])
                continue

            continues_before = ev_start < start
            continues_after = ev_end > end
            content = bar_content(
                config,
                event,
                continues_before=continues_before,
                continues_after=continues_after,
                icon=rule.icon if rule.icon is not None else event.icon,
                number_icon=event.number_icon,
            )
            plan = plan_bar(config, content, appearance, x1 - x0, rows_fit)
            height = bar_height(rows_fit, appearance.style)
            y = top + (row * row_h) + ((row_h - height) / 2.0)

            self._note_lane_bar(event, appearance.box["fill"], rule, group_color, continues_before, continues_after)
            draw_duration_bar(self, config, plan, appearance, x0, y, x1 - x0, height, event=event)

            notices = bar_exceptions(plan, content, requested)
            repeated = repeated_number(plan, content, getattr(self, "_number_counts", {}))
            record_bar_notices(self, event, [*notices, repeated] if repeated else notices)

    def _draw_lane_events(
        self,
        *,
        config: CalendarConfig,
        events: list[Event],
        start: date,
        end: date,
        visible_days: list[date],
        timeline_x: float,
        timeline_w: float,
        top: float,
        bottom: float,
    ) -> None:
        """Draw one lane section's point events: marker/icon + stacked
        name, optional notes, and date text at the event's day position.
        Row packing via `_event_rows` keeps nearby labels apart."""
        if not events or self._drawing is None:
            return

        ordered = sort_events(events, config.theme_v3.events.item_placement_order)
        _evt_name_style = config.get_text_style("ec-event-name")
        _evt_notes_style = config.get_text_style("ec-event-notes")
        _evt_date_style = config.get_text_style("ec-event-date")
        tk_event_name = self._tk("text:event_name")
        tk_event_notes = self._tk("text:event_notes")
        tk_event_date = self._tk("text:event_date")
        event_size = float(tk_event_name.get("size"))
        notes_size = float(tk_event_notes.get("size"))
        date_size = float(tk_event_date.get("size") or max(6.0, event_size * 0.9))
        show_date = bool(config.theme_v3.events.date.show)
        icon_r = max(1.5, float(config.theme_v3.events.marker.radius))
        _evt_name_font = tk_event_name.get("font") or _evt_name_style.font
        try:
            event_font_path = get_font_path(_evt_name_font)
        except Exception:
            event_font_path = ""
        _event_notes_font_name = tk_event_notes.get("font") or _evt_notes_style.font
        _event_notes_color = tk_event_notes.get("color") or _evt_notes_style.color
        try:
            notes_font_path = get_font_path(_event_notes_font_name)
        except Exception:
            notes_font_path = event_font_path
        _evt_date_font = tk_event_date.get("font") or _evt_date_style.font
        try:
            date_font_path = get_font_path(_evt_date_font)
        except Exception:
            date_font_path = event_font_path

        # Each row keeps the occupied [x0,x1] spans already placed on that row.
        row_spans: list[list[tuple[float, float]]] = []
        placements: list[tuple[Event, int, float, bool, bool, str]] = []
        visible_set = set(visible_days)
        span = Span(visible_days, timeline_x, timeline_x + timeline_w)

        for event in ordered:
            try:
                ev_day = arrow.get(event.start, "YYYYMMDD").date()
            except Exception:
                continue
            if ev_day < start or ev_day > end:
                continue
            if ev_day not in visible_set:
                continue
            x = span.boundary(ev_day)
            has_notes = bool(shows_event_notes(config, "blockplan") and event.notes and str(event.notes).strip())
            has_date = show_date
            date_text = ""
            if has_date:
                try:
                    date_text = format_arrow_date(
                        arrow.get(event.start, "YYYYMMDD"),
                        config.theme_v3.events.date.format,
                    )
                except Exception:
                    date_text = str(event.start)
            name_w = (
                string_width(event.task_name, event_font_path, event_size)
                if event_font_path
                else (len(event.task_name) * event_size * 0.55)
            )
            notes_w = (
                string_width(str(event.notes), notes_font_path, notes_size)
                if (has_notes and notes_font_path)
                else (len(str(event.notes or "")) * notes_size * 0.52)
            )
            date_w = (
                string_width(date_text, date_font_path, date_size)
                if (has_date and date_font_path)
                else (len(date_text) * date_size * 0.52)
            )
            label_w = max(name_w, notes_w if has_notes else 0.0, date_w if has_date else 0.0)
            span_x0 = x - icon_r - 2.0
            span_x1 = x + icon_r + 4.0 + label_w
            pad = 4.0

            target_row = 0
            while True:
                if target_row >= len(row_spans):
                    row_spans.append([])
                overlaps = any(not ((span_x1 + pad) <= x0 or span_x0 >= (x1 + pad)) for x0, x1 in row_spans[target_row])
                if not overlaps:
                    row_spans[target_row].append((span_x0, span_x1))
                    placements.append((event, target_row, x, has_notes, has_date, date_text))
                    break
                target_row += 1

        row_count = max(1, len(row_spans))
        row_h = (bottom - top) / row_count

        _style_engine = getattr(self, "_style_engine", None)
        for event, row, x, has_notes, has_date, date_text in placements:
            y_center = top + ((row + 0.5) * row_h)
            marker_drawn = False
            icon_size = max(6.0, event_size * 1.1)

            event_color = tk_event_name.get("color") or _evt_name_style.color
            _sr = _style_engine.evaluate_event(event) if _style_engine is not None else StyleResult()
            if _sr.fill_color:
                event_color = _sr.fill_color
            ev_name_font, _, ev_name_color, ev_name_opacity = _sr.text_override(
                "event_name",
                font=_evt_name_font,
                color=event_color,
                opacity=self._tk_opacity("text:event_name", _evt_name_style),
            )
            ev_notes_font, _, ev_notes_color, ev_notes_opacity = _sr.text_override(
                "event_notes",
                font=_event_notes_font_name,
                color=_event_notes_color,
                opacity=self._tk_opacity("text:event_notes", _evt_notes_style),
            )
            ev_date_font, _, ev_date_color, ev_date_opacity = _sr.text_override(
                "event_date",
                font=_evt_date_font,
                color=tk_event_date.get("color") or _evt_date_style.color,
                opacity=self._tk_opacity("text:event_date", _evt_date_style),
            )
            ev_icon_to_draw = _sr.icon if _sr.icon is not None else event.icon
            ev_icon_color = _sr.icon_color or event_color
            ev_marker_stroke = _sr.stroke_color if _sr.stroke_color is not None else event_color
            if has_notes and has_date:
                name_baseline = y_center - (event_size * 0.70)
                notes_baseline = y_center + (notes_size * 0.15)
                date_baseline = y_center + (notes_size * 1.30)
            elif has_notes:
                date_baseline = None
                name_baseline = y_center - (event_size * 0.35)
                notes_baseline = y_center + (notes_size * 0.85)
            elif has_date:
                # Date sits above the name (smaller Y in SVG = higher on page)
                date_baseline = y_center - (date_size * 0.85)
                name_baseline = y_center + (event_size * 0.35)
                notes_baseline = None
            else:
                date_baseline = None
                name_baseline = y_center + (event_size * 0.35)
                notes_baseline = None
            if ev_icon_to_draw:
                with self._event_scope(event):
                    marker_drawn = self._draw_icon_svg(
                        ev_icon_to_draw,
                        x,
                        name_baseline,
                        icon_size,
                        anchor="start",
                        color=ev_icon_color,
                        fallback_name=config.theme_v3.icons.missing.name,
                        fallback_size=config.theme_v3.icons.missing.size,
                        fallback_color=config.theme_v3.icons.missing.color,
                        css_class="ec-event-icon",
                        box_token="box:milestone" if getattr(event, "milestone", False) else "box:event",
                        box_ctx=self._event_ctx(event),
                        details_role="milestone" if getattr(event, "milestone", False) else "event",
                    )

            if not marker_drawn:
                _circle = drawsvg.Circle(
                    x,
                    y_center,
                    icon_r,
                    fill=event_color,
                    stroke=ev_marker_stroke,
                    class_="ec-milestone-marker",
                )
                self.drawing.append(_circle)
                with self._event_scope(event):
                    self._note_mark("dot", event_color, "milestone" if event.milestone else "event")
            marker_extent = icon_size if marker_drawn else icon_r
            label_x = x + marker_extent + 2.0
            max_width = max(8.0, (timeline_x + timeline_w) - x - 6)
            if has_date and date_baseline is not None:
                self._draw_text(
                    label_x,
                    date_baseline,
                    date_text,
                    ev_date_font,
                    date_size,
                    fill=ev_date_color,
                    fill_opacity=ev_date_opacity,
                    anchor="start",
                    max_width=max_width,
                    css_class="ec-event-date",
                )
            if has_notes:
                self._draw_text(
                    label_x,
                    name_baseline,
                    event.task_name,
                    ev_name_font,
                    event_size,
                    fill=ev_name_color,
                    fill_opacity=ev_name_opacity,
                    anchor="start",
                    max_width=max_width,
                    css_class="ec-event-name",
                )
                self._draw_text(
                    label_x,
                    notes_baseline if notes_baseline is not None else y_center - (notes_size * 0.85),
                    str(event.notes),
                    ev_notes_font,
                    notes_size,
                    fill=ev_notes_color,
                    fill_opacity=ev_notes_opacity,
                    anchor="start",
                    max_width=max_width,
                    css_class="ec-event-notes",
                )
            else:
                self._draw_text(
                    label_x,
                    name_baseline,
                    event.task_name,
                    ev_name_font,
                    event_size,
                    fill=ev_name_color,
                    fill_opacity=ev_name_opacity,
                    anchor="start",
                    max_width=max_width,
                    css_class="ec-event-name",
                )

    # Day-axis visibility lives in shared/date_utils.visible_days().
    _visible_days = staticmethod(visible_days)

    def _draw_lane_label(
        self,
        *,
        config: CalendarConfig,
        lane_name: str,
        lane_cfg: dict[str, Any],
        left_x: float,
        right_x: float,
        lane_bottom: float,
        lane_top: float,
    ) -> None:
        """Draw the heading-column lane label (multi-line supported).

        Alignment comes from per-lane ``label_align_h``/``label_align_v``
        falling back to the global ``blockplan_lane_label_align_*``;
        color from per-lane ``label_color`` → ``text:swimlane_label``
        token → the ec-label element style.  ``label_rotation`` (per-lane
        or global) rotates around the cell center.
        """
        text = str(lane_name or "")
        lines = [ln for ln in text.splitlines() if ln != ""]
        if not lines:
            return

        tk_swimlane_label = self._tk("text:swimlane_label")
        tk_event_name = self._tk("text:event_name")
        fs = float(tk_swimlane_label.get("size") or tk_event_name.get("size") or 9.0)
        line_gap = fs * 1.20
        total_baseline_span = (len(lines) - 1) * line_gap

        # ── rotation ───────────────────────────────────────────────────────────
        raw_rot = lane_cfg.get("label_rotation")
        if raw_rot is None:
            raw_rot = config.theme_v3.blockplan.lane_label_rotation
        rotation = float(raw_rot or 0.0)
        cell_cx = (left_x + right_x) / 2.0
        cell_cy = (lane_top + lane_bottom) / 2.0
        xform = f"rotate({rotation:.6g},{cell_cx:.4f},{cell_cy:.4f})" if rotation else None
        # For ±90° rotations the text runs along the lane height, so clamp
        # max_width to the lane height rather than the narrow column width.
        cross_axis = 45.0 < abs(rotation % 180.0) < 135.0

        align_h = (
            str(
                lane_cfg.get("label_align_h", config.theme_v3.blockplan.lane_label_align_h)
                or config.theme_v3.blockplan.lane_label_align_h
            )
            .strip()
            .lower()
        )
        align_v = (
            str(
                lane_cfg.get("label_align_v", config.theme_v3.blockplan.lane_label_align_v)
                or config.theme_v3.blockplan.lane_label_align_v
            )
            .strip()
            .lower()
        )
        align_h = {"start": "left", "middle": "center", "end": "right"}.get(align_h, align_h)
        if align_h not in {"left", "center", "right"}:
            align_h = "left"
        if align_v not in {"top", "middle", "bottom"}:
            align_v = "middle"

        if align_h == "center":
            x = left_x + ((right_x - left_x) * 0.5)
            anchor = "middle"
        elif align_h == "right":
            x = right_x - 6.0
            anchor = "end"
        else:
            x = left_x + 6.0
            anchor = "start"

        if align_v == "top":
            first_baseline = lane_top + (fs * 0.85)
        elif align_v == "bottom":
            last_baseline = lane_bottom - (fs * 0.25)
            first_baseline = last_baseline - total_baseline_span
        else:
            lane_mid = (lane_top + lane_bottom) / 2.0
            first_baseline = lane_mid - (total_baseline_span * 0.5)

        _lane_label_style = config.get_text_style("ec-heading")
        label_color = lane_cfg.get("label_color") or tk_swimlane_label.get("color") or _lane_label_style.color
        label_font = tk_swimlane_label.get("font") or _lane_label_style.font
        # Lane labels take the band-heading token's opacity; a per-lane
        # label_opacity would mirror band.label_opacity if one is ever wanted.
        label_opacity = self._tk_opacity("text:swimlane_label", _lane_label_style)
        max_width = max(8.0, lane_bottom - lane_top - 10.0) if cross_axis else max(8.0, right_x - left_x - 10.0)
        for i, line in enumerate(lines):
            y = first_baseline + (i * line_gap)
            self._draw_text(
                x,
                y,
                line,
                label_font,
                fs,
                fill=label_color,
                fill_opacity=label_opacity,
                anchor=anchor,
                max_width=max_width,
                transform=xform,
                css_class="ec-heading",
            )

    @staticmethod
    def _normalize_halign(value: str | None, default: str = "left") -> str:
        v = str(value or default).strip().lower()
        return v if v in {"left", "center", "right"} else default
