"""
Gantt SVG renderer.

Page structure::

    ┌──────────────────────────────────────────────────────────────┐
    │ header                                                       │
    ├───────────────────────┬──────────────────────────────────────┤
    │                       │ top time bands                       │
    ├───────────────────────┼──────────────────────────────────────┤
    │ column headers        │                                      │
    ├───────────────────────┼──────────────────────────────────────┤
    │ task table            │ bars, marks, dependency arrows        │
    │ (one row per task)    │ over non-working-day shading         │
    ├───────────────────────┼──────────────────────────────────────┤
    │                       │ bottom time bands                    │
    ├───────────────────────┴──────────────────────────────────────┤
    │ footer                                                       │
    └──────────────────────────────────────────────────────────────┘

The day axis is a list of *visible* days: with ``weekend_style == 0``
non-working days are dropped from the axis entirely, so all horizontal
geometry is column-index based rather than linear in date (answer 13).
Every other weekend style keeps all seven days and shades the
non-working ones behind the content.

Phase 3 draws the frame, bands, shading, rows and cells.  Bars, marks
and dependency arrows arrive in phases 4-5; pagination in phase 6, so
rows past the bottom of the body are not drawn yet.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING

import arrow

from config import role_styles
from config.config import resolve_continuation_icon
from renderers.details_record import (
    DRAWN_PARTIAL,
    KIND_CLIPPED_END,
    KIND_CLIPPED_START,
    KIND_HIDDEN_HOLIDAY,
    KIND_OFFCHART_DEPENDENCY,
    KIND_SNAPPED_EVENT,
    KIND_UNDRAWN,
    DetailsException,
    split_reference,
)
from renderers.svg_base import BaseSVGRenderer
from renderers.timescale import (
    ScaleContext,
    draw_cells,
    draw_headings,
    draw_vfills,
    draw_vlines,
    plan_rows,
    row_segments,
)
from renderers.today_line import draw_today
from shared import style_trace
from shared.date_utils import visible_days
from shared.day_classifier import classify_day
from shared.holidays import resolve_day_styles
from shared.palettes import bar_group_colors
from shared.rule_engine import StyleEngine, StyleResult
from shared.span import Frame, Span, paginate
from visualizers.gantt.bars import (
    BarGeometry,
    bar_geometry,
    float_spans,
    page_progress_width,
)
from visualizers.gantt.columns import (
    LINK_REF_FIELD,
    cell_icon_visible,
    cell_value,
    column_x_positions,
    fit_lines,
    resolve_columns,
)
from visualizers.gantt.dependencies import (
    ARROW_STYLE_TARGET,
    DEFAULT_STUB,
    ArrowRoute,
    CrossPageReference,
    RowAnchor,
    assign_cross_page_references,
    resolve_dependencies,
    route_arrow,
    stub_route,
)
from visualizers.gantt.layout import plan_pages
from visualizers.gantt.rows import build_rows

if TYPE_CHECKING:
    from config.config import CalendarConfig
    from shared.db_access import CalendarDB
    from visualizers.base import CoordinateDict
    from visualizers.gantt.columns import GanttColumn

#: Horizontal breathing room inside a table cell, in points.
_CELL_PAD = 2.0

#: Fallback bar fill when neither a rule, the event, nor the theme says.

#: Horizontal gap between two flags sharing one holiday-band day cell.
_HOLIDAY_FLAG_GAP = 1.0


def _page_output_path(output_path: str, page_number: int) -> str:
    """``chart.svg`` → ``chart_p2.svg``; see ``BaseSVGRenderer._page_output_path``."""
    return BaseSVGRenderer._page_output_path(output_path, page_number)


def _gantt_style_rules(config: CalendarConfig) -> list:
    """The theme's conditional style rules, for the StyleEngine."""
    return role_styles.style_rules(config.theme_v3)


def _to_date(value) -> date | None:
    """Parse a ``YYYYMMDD`` field into a date, or None when unusable."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return arrow.get(text, "YYYYMMDD").date()
    except (ValueError, arrow.parser.ParserError):
        return None


class GanttRenderer(BaseSVGRenderer):
    """Renderer for the Gantt visualization.

    Per-render state is populated by `_render_content()`: the token cache
    (``self._tokens`` via ``TOKENS``) and, from phase 5, the style engine
    over the theme's ``style_rules``.  Entry point is ``render()`` on the
    base class.
    """

    # Tokens pre-resolved once per render; see BaseSVGRenderer._populate_tokens.
    TOKEN_VISUALIZER = "gantt"
    TOKENS = (
        "text:heading",
        "text:label",
        "text:body",
        "text:band_label",
        "text:event_name",
        "text:event_notes",
        "text:duration_date",
        "box:cell",
        "box:header",
        "box:band",
        "box:duration",
        "box:milestone",
        "line:grid",
        "line:axis",
        "line:separator",
        "line:today",
        "icon:event",
        "icon:duration",
        "icon:milestone",
    )

    def _render_content(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        events: list,
        db: CalendarDB,
    ) -> tuple[int, list]:
        """Draw the chart.

        Returns ``(0, [])``: the Gantt never uses the weekly overflow
        page -- items that cannot be drawn faithfully are reported on the
        companion details page instead (see the plan, §8).
        """
        area = coordinates.get("GanttArea")
        if area is None:
            return 0, []

        self._populate_tokens(config)
        self._load_icon_svg_cache(db)

        plan = getattr(self, "_page_plan", None) or self._paginate(config, coordinates, events)
        self._page_plan = None
        if plan is None:
            return 0, []
        days, rows, pages = plan

        self._ensure_details_record(events)
        self._extra_page_count = 0
        self._page_total = len(pages)
        self._style_engine = StyleEngine(_gantt_style_rules(config))

        self._bar_group_colors = bar_group_colors(config, [r.event for r in rows], db)
        columns = resolve_columns(config)

        start, end = self._range(config)
        self._log_hidden_holidays(config, start, end, days, db)
        self._note_visible_days(day.strftime("%Y%m%d") for day in days)
        self._chart_days = days

        self._build_link_graph(config, rows, pages)
        page_one_drawing = self._drawing

        for page in pages:
            if not page.is_first:
                self._begin_continuation_page(config, coordinates, page.number)

            self._draw_page(config, coordinates, page, rows, columns, days, db)

            if not page.is_first:
                self._save_continuation_page(config, page.number)

        # The base class saves whatever is in _drawing as page 1.
        self._drawing = page_one_drawing
        self._page_number = 1

        return 0, []

    def _paginate(self, config: CalendarConfig, coordinates: CoordinateDict, events: list):
        """The visible days, the ordered rows and the page plan; None when no day is visible."""
        if coordinates.get("GanttArea") is None:
            return None
        start, end = self._range(config)
        days = visible_days(start, end, int(config.weekend_style))
        if not days:
            return None
        rows = build_rows(events, config)
        return days, rows, self._plan_pages(config, coordinates, rows, days)

    def _count_pages(self, config, coordinates, events, db) -> int:
        """Plan the pages before page 1's chrome is drawn, and keep the plan."""
        self._page_plan = self._paginate(config, coordinates, events)
        return len(self._page_plan[2]) if self._page_plan else 1

    def _plan_pages(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        rows: list,
        days: list[date],
    ) -> list:
        """Decide how the rows and days divide into pages."""
        _tx, _ty, _tw, table_h = coordinates["GanttTableBody"]
        _cx, _cy, chart_w, _ch = coordinates["GanttChartBody"]

        min_day_width = max(float(config.theme_v3.gantt.min_day_width), 0.0)
        days_per_page = int(chart_w // min_day_width) if min_day_width > 0 else len(days)

        days_per_page = max(1, min(days_per_page or 1, len(days)))

        # Break the days where no timescale segment that fits a page is cut:
        # pages come out a little shorter rather than splitting a month or week.
        theme = config.theme_v3
        ctx = ScaleContext(theme, config, None, [r.event for r in rows])
        segments = row_segments([*theme.timescale.primary, *theme.timescale.secondary], days, ctx)
        index = {day: i for i, day in enumerate(days)}
        day_ranges = [(index[page[0]], index[page[-1]] + 1) for page in paginate(days, days_per_page, segments)]

        return plan_pages(
            row_count=len(rows),
            day_count=len(days),
            rows_per_page=self._rows_that_fit(config, table_h),
            days_per_page=days_per_page,
            day_ranges=day_ranges,
        )

    def _draw_page(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        page,
        rows: list,
        columns: list[GanttColumn],
        days: list[date],
        db: CalendarDB,
    ) -> None:
        """Draw one page: its slice of rows over its slice of the axis."""
        page_days = days[page.day_start : page.day_end]
        page_rows = rows[page.row_start : page.row_end]
        for row in page_rows:
            note = self._details_note(row.event)
            if note is not None and note.page is None:
                note.page = page.number
        if not page_days:
            return

        chart_x, _cy, chart_w, _ch = coordinates["GanttChartBody"]
        axis = Span(page_days, chart_x, chart_x + chart_w)

        # Back to front: shading, bands and table first, then the today
        # line, then the marks that must sit above it.
        self._draw_frame(coordinates)
        self._draw_nonworking_shading(config, coordinates, page_days, db)
        self._draw_bands(config, coordinates, page_days, days, [r.event for r in rows], db)
        self._draw_column_headers(config, coordinates, columns)
        self._draw_rows(config, coordinates, page_rows, columns, page.row_start)
        self._draw_today_line(config, coordinates, axis)
        anchors = self._draw_marks(config, coordinates, page_rows, axis, page.row_start)
        # Every row, not just this page's: resolution has to tell "on another
        # page" apart from "no such task", and only the full list can.
        self._draw_dependencies(config, rows, anchors)

    @property
    def exceptions(self) -> list[DetailsException]:
        """What the last render could not show faithfully (see renderers/details_record.py)."""
        record = getattr(self, "details_record", None)
        return list(record.exceptions) if record is not None else []

    def _note(
        self,
        kind: str,
        task: str,
        datekey: str = "",
        detail: str = "",
    ) -> None:
        """Record one exception for the run's details document."""
        ref, detail_text = split_reference(detail)
        self._note_exception(kind, task, datekey, ref=ref, detail=detail_text)

    # ── Geometry helpers ──────────────────────────────────────────────────

    @staticmethod
    def _range(config: CalendarConfig) -> tuple[date, date]:
        """The chart's date range, taken from the calendar range like every view."""
        range_start = str(config.userstart or config.adjustedstart)
        range_end = str(config.userend or config.adjustedend)
        start = arrow.get(range_start, "YYYYMMDD").date()
        end = arrow.get(range_end, "YYYYMMDD").date()
        return (end, start) if end < start else (start, end)

    @staticmethod
    def _day_width(chart_w: float, days: list[date]) -> float:
        """Width of one visible-day column."""
        return chart_w / len(days) if days else 0.0

    def _rows_that_fit(self, config: CalendarConfig, body_h: float) -> int:
        """How many task rows the body can show.

        Rows past this are dropped for now; phase 6 turns the remainder
        into continuation pages rather than discarding it.
        """
        row_h = max(float(config.theme_v3.gantt.row_height), 1.0)
        return max(0, int(body_h // row_h))

    # ── Drawing ───────────────────────────────────────────────────────────

    def _draw_frame(self, coordinates: CoordinateDict) -> None:
        """Outer rule plus the divider between the table and the chart."""
        area_x, area_y, area_w, area_h = coordinates["GanttArea"]
        _tx, _ty, table_w, _th = coordinates["GanttTableArea"]

        color, width, opacity = self._grid_style()

        self._draw_rect(
            area_x,
            area_y,
            area_w,
            area_h,
            stroke=color,
            stroke_width=width,
            stroke_opacity=opacity,
            css_class="ec-grid-line",
        )

        divider_x = area_x + table_w
        self._draw_line(
            divider_x,
            area_y,
            divider_x,
            area_y + area_h,
            stroke=color,
            stroke_width=width,
            stroke_opacity=opacity,
            css_class="ec-separator",
        )

    def _draw_nonworking_shading(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        days: list[date],
        db: CalendarDB,
    ) -> None:
        """Shade non-working day columns behind everything else.

        The tint is the theme's ``holidays`` fill for the day's class (federal
        holiday, company nonworkday, weekend).  Weekend columns exist only when
        the weekend style keeps weekends on the axis; holidays are always
        columns and always shaded, so the axis does not silently change shape
        with ``--country`` (answer 14).
        """
        chart_x, chart_y, chart_w, chart_h = coordinates["GanttChartBody"]
        span = Span(days, chart_x, chart_x + chart_w)
        styles = resolve_day_styles(days, db, config, config.theme_v3.holidays)
        for index, day in enumerate(days):
            style = styles[day]
            if not style.is_nonworkday or style.fill is None:
                continue
            style_trace.emit(
                f"day {day:%Y%m%d} (gantt column)", "DRAWN", f"fill={style.fill} opacity={style.fill_opacity}"
            )
            self._draw_rect(
                span.left_of(index),
                chart_y,
                span.day_width,
                chart_h,
                fill=style.fill,
                fill_opacity=style.fill_opacity,
                css_class="ec-cell",
            )

    def _draw_bands(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        days: list[date],
        all_days: list[date],
        events: list,
        db: CalendarDB,
    ) -> None:
        """Draw the primary rows on top and the secondary rows on the bottom, for this page's *days*.

        Rows are planned over the whole range (*all_days*) and clipped to the
        page, so a sprint or month keeps its identity and its numbering across
        horizontal page breaks.  Each row's heading sits in the task table's
        column, level with its row.
        """
        theme = config.theme_v3
        chart_x, _cy, chart_w, _ch = coordinates["GanttChartBody"]
        span = Span(days, chart_x, chart_x + chart_w)
        frame = Frame(span)
        ctx = ScaleContext(theme, config, db, events)
        table = coordinates.get("GanttTableArea")
        for stack, rows in (
            ("GanttTopBands", theme.timescale.primary),
            ("GanttBottomBands", theme.timescale.secondary),
        ):
            region = coordinates.get(stack)
            if not region or region[3] <= 0 or not rows:
                continue
            _rx, region_y, _rw, region_h = region
            plan = plan_rows(rows, span, ctx, full_days=all_days, max_height=region_h)
            draw_cells(self, plan, frame, region_y)
            _bx, body_y, _bw, body_h = coordinates["GanttChartBody"]
            draw_vfills(self, plan, frame, body_y, body_y + body_h)
            draw_vlines(self, plan, frame, body_y, body_y + body_h)
            if table is not None:
                draw_headings(
                    self, plan, table[0], table[2], region_y, theme.timescale.heading_align, theme.boxes.header
                )

    def _draw_column_headers(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        columns: list[GanttColumn],
    ) -> None:
        """Draw the task-table header row."""
        header = coordinates.get("GanttColumnHeader")
        if not header or not columns:
            return

        head_x, head_y, head_w, head_h = header
        box = config.get_box_style("ec-heading-cell")
        token = self._tk("text:label")
        font = token.get("font") or config.get_text_style("ec-column-header").font
        font_size = min(float(token.get("size") or 8.0), max(head_h - 2.0, 4.0))
        color, width, opacity = self._grid_style()

        fill = box.fill or "none"
        if str(fill).strip().lower() not in {"", "none", "transparent"}:
            self._draw_rect(
                head_x,
                head_y,
                head_w,
                head_h,
                fill=fill,
                fill_opacity=float(box.fill_opacity if box.fill_opacity is not None else 1.0),
                css_class="ec-heading-cell",
            )

        for column, (col_x, col_w) in zip(columns, column_x_positions(columns, head_x, head_w), strict=False):
            usable = col_w - _CELL_PAD * 2
            # Truncate rather than let _draw_text squeeze the glyphs: a
            # narrow column should lose characters, not legibility.
            header_lines = fit_lines(
                column.header,
                usable,
                1,
                lambda text: self._measure(text, font, font_size),
            )
            if header_lines:
                self._draw_clipped_text(
                    header_lines[0],
                    col_x + _CELL_PAD,
                    head_y + head_h / 2 + font_size / 3,
                    usable,
                    font,
                    font_size,
                    token.get("color") or "black",
                    align=column.align,
                    css_class="ec-column-header",
                )
            self._draw_line(
                col_x,
                head_y,
                col_x,
                head_y + head_h,
                stroke=color,
                stroke_width=width,
                stroke_opacity=opacity,
                css_class="ec-grid-line",
            )

        self._draw_line(
            head_x,
            head_y + head_h,
            head_x + head_w,
            head_y + head_h,
            stroke=color,
            stroke_width=width,
            stroke_opacity=opacity,
            css_class="ec-separator",
        )

    def _draw_rows(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        rows: list,
        columns: list[GanttColumn],
        row_offset: int = 0,
    ) -> None:
        """Draw this page's task rows: banding, grid lines and cell content.

        *rows* is already the page's slice; *row_offset* is the index of
        its first row in the whole chart, so the page draws from its own
        top edge while row banding stays consistent across pages.
        """
        table = coordinates.get("GanttTableBody")
        chart = coordinates.get("GanttChartBody")
        if not table or not chart or not rows:
            return

        table_x, table_y, table_w, _table_h = table
        _chart_x, _cy, chart_w, _ch = chart
        row_h = max(float(config.theme_v3.gantt.row_height), 1.0)
        visible_rows = rows

        band = config.get_box_style("ec-row-band")
        band_fill = band.fill or "none"
        band_opacity = float(band.fill_opacity if band.fill_opacity is not None else 0.15)
        banded = str(band_fill).strip().lower() not in {"", "none", "transparent"}

        token = self._tk("text:body")
        font = token.get("font") or config.get_text_style("ec-task-cell").font
        font_size = float(token.get("size") or 8.0)
        text_color = token.get("color") or "black"
        color, width, opacity = self._grid_style()
        positions = column_x_positions(columns, table_x, table_w)

        for row in visible_rows:
            row_y = table_y + (row.index - row_offset) * row_h

            if banded and row.index % 2 == 1:
                self._draw_rect(
                    table_x,
                    row_y,
                    table_w + chart_w,
                    row_h,
                    fill=band_fill,
                    fill_opacity=band_opacity,
                    css_class="ec-row-band",
                )

            self._draw_line(
                table_x,
                row_y + row_h,
                table_x + table_w + chart_w,
                row_y + row_h,
                stroke=color,
                stroke_width=width,
                stroke_opacity=opacity,
                css_class="ec-grid-line",
            )

            self._draw_row_cells(
                config,
                row,
                columns,
                positions,
                row_y,
                row_h,
                font,
                font_size,
                text_color,
            )

    def _draw_row_cells(
        self,
        config: CalendarConfig,
        row,
        columns: list[GanttColumn],
        positions: list[tuple[float, float]],
        row_y: float,
        row_h: float,
        font: str,
        font_size: float,
        text_color: str,
    ) -> None:
        """Draw one row's cells across every column."""
        indent = float(config.theme_v3.gantt.indent_per_level) * row.depth

        for column, (col_x, col_w) in zip(columns, positions, strict=False):
            left = col_x + _CELL_PAD + (indent if column.indent else 0.0)
            usable = col_w - _CELL_PAD * 2 - (indent if column.indent else 0.0)
            if usable <= 0:
                continue

            if column.field == LINK_REF_FIELD:
                self._draw_reference_cell(
                    config,
                    row,
                    col_x,
                    col_w,
                    row_y,
                    row_h,
                    font_size,
                )
                continue

            if column.render == "icon":
                if cell_icon_visible(column, row.event):
                    icon_size = min(font_size, row_h - 1.0)
                    self._draw_icon_svg(
                        column.icon,
                        col_x + col_w / 2,
                        self._icon_baseline(row_y + row_h / 2, icon_size),
                        icon_size,
                        anchor="middle",
                        css_class="ec-event-icon",
                        details_role=column.field,
                    )
                continue

            lines = fit_lines(
                cell_value(column, row.event),
                usable,
                min(column.max_lines, max(1, int(row_h // max(font_size, 1.0)))),
                lambda text: self._measure(text, font, font_size),
                compress=column.compress,
            )
            if not lines:
                continue

            # Vertically center the block of lines within the row.
            block_h = len(lines) * font_size
            first_baseline = row_y + (row_h - block_h) / 2 + font_size * 0.8
            for line_index, line in enumerate(lines):
                self._draw_clipped_text(
                    line,
                    left,
                    first_baseline + line_index * font_size,
                    usable,
                    font,
                    font_size,
                    text_color,
                    align=column.align,
                    css_class="ec-task-cell",
                )

    # ── Marks: bars, progress, floats, brackets, icons ────────────────────

    def _draw_today_line(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        axis: Span,
    ) -> None:
        """The shared today mark across the chart body (see :mod:`renderers.today_line`)."""
        _bx, body_y, _bw, body_h = coordinates["GanttChartBody"]
        draw_today(self, config.theme_v3, Frame(axis), body_y, body_y + body_h)

    def _chart_axis(self, axis: Span) -> Span:
        """Every page's days at *axis*'s day width, so lengths compare across the two."""
        left = axis.left_of(0)
        return Span(self._chart_days, left, left + axis.day_width * len(self._chart_days))

    def _mark_column(self, axis: Span, day: date) -> int | None:
        """The column of this page that a mark dated *day* takes, if it is on this page.

        A hidden day moves to the next visible one, which is found among
        every page's days: it may open the page after the one *day* follows.
        """
        chart = self._chart_axis(axis)
        if day < chart.first or day > chart.last:
            return None
        index = chart.index_at_or_after(day)
        if index is None or not axis.is_visible(chart.days[index]):
            return None
        return axis.index_at_or_after(chart.days[index])

    def _draw_marks(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        rows: list,
        axis: Span,
        row_offset: int = 0,
    ) -> dict[int, RowAnchor]:
        """Draw this page's chart-side marks; return where each one landed.

        The anchors feed the dependency pass, which has to attach to the
        mark that was actually drawn -- bar, bracket or glyph.
        """
        anchors: dict[int, RowAnchor] = {}
        table = coordinates.get("GanttTableBody")
        if not table or not rows or not axis.days:
            return anchors

        _tx, table_y, _tw, _table_h = table
        row_h = max(float(config.theme_v3.gantt.row_height), 1.0)

        for row in rows:
            with self._event_scope(row.event):
                anchor = self._draw_row_marks(
                    config,
                    row,
                    axis,
                    table_y + (row.index - row_offset) * row_h,
                    row_h,
                )
            if anchor is not None:
                anchors[row.index] = anchor
        return anchors

    def _draw_row_marks(
        self,
        config: CalendarConfig,
        row,
        axis: Span,
        row_y: float,
        row_h: float,
    ) -> RowAnchor | None:
        """Draw one row: rollup bracket, milestone, or bar with its trimmings.

        Returns where the mark landed so dependency arrows can attach to
        it, or None when nothing was drawn.
        """
        event = row.event
        start, end = _to_date(event.start), _to_date(event.end)
        if start is None or end is None:
            return None

        engine = getattr(self, "_style_engine", None)
        style = engine.evaluate_event(event) if engine is not None else StyleResult()

        bar_h = max(min(float(config.theme_v3.gantt.bar_height), row_h - 2.0), 1.0)
        bar_y = row_y + (row_h - bar_h) / 2

        if event.rollup:
            # Brackets only: no progress line, no float bars (answer 19).
            anchor = self._draw_rollup_bracket(config, axis, start, end, bar_y, bar_h, style)
        elif event.milestone:
            anchor = self._draw_milestone(config, axis, event, end, row_y, row_h, style)
        else:
            anchor = self._draw_task_bar(
                config,
                event,
                axis,
                start,
                end,
                bar_y,
                bar_h,
                row_h,
                style,
            )
            if anchor is not None:
                self._draw_bar_reference_marks(config, row, anchor, bar_h)

        self._draw_deadline(config, axis, event, row_y, row_h)
        return anchor

    def _draw_bar_reference_marks(
        self,
        config: CalendarConfig,
        row,
        anchor: RowAnchor,
        bar_h: float,
    ) -> None:
        """Centre this row's cross-page reference icons inside its bar.

        The far end of a link drawn on another page shows the same number
        the source's stub ends in, so the two can be matched by eye.
        """
        icons = getattr(self, "_reference_marks", {}).get(row.index)
        if not icons:
            return

        icons = icons[: max(1, int(config.theme_v3.gantt.marks.link_ref_max_icons))]
        width = anchor.right - anchor.left
        size = bar_h
        step = min(size, width / len(icons)) if width > 0 else size
        first_x = (anchor.left + anchor.right) / 2 - step * (len(icons) - 1) / 2

        for position, icon in enumerate(icons):
            self._draw_icon_svg(
                icon,
                first_x + position * step,
                self._icon_baseline(anchor.y, size),
                size,
                anchor="middle",
                css_class="ec-event-icon",
                details_role="link_ref",
            )

    def _draw_task_bar(
        self,
        config: CalendarConfig,
        event,
        axis: Span,
        start: date,
        end: date,
        bar_y: float,
        bar_h: float,
        row_h: float,
        style: StyleResult,
    ) -> RowAnchor | None:
        """Duration bar (or single-day rectangle) plus float, progress and icons.

        The arrows mark where the bar leaves this page; the details document
        hears only what is true of the whole chart, and hears it once.
        """
        chart = self._chart_axis(axis)
        whole = bar_geometry(chart, start, end)
        on_first_page = axis.first == chart.first
        if not whole.visible:
            # Every horizontal page repeats the row; report it from one.
            if on_first_page:
                self._note(
                    KIND_UNDRAWN,
                    event.task_name,
                    event.start,
                    "every day of the span is hidden",
                )
            return None

        shown_start, shown_end = start, end
        if start == end and whole.snapped:
            # Placed by the day it moved to, which may open the next page.
            index = chart.index_at_or_after(start)
            if index is not None:
                shown_start = shown_end = chart.days[index]
        geometry = bar_geometry(axis, shown_start, shown_end)
        if not geometry.visible:
            return None

        fill = self._bar_fill(config, event, style)
        note = self._details_note(event)
        if note is not None:
            note.assigned_color = fill
            note.color_source = "style rule" if style.fill_color else ("event color" if event.color else "theme")
        if style.fill_color:
            self._note_color(fill, "Style rule", "style rule")
        elif not event.color:
            self._note_color(fill, "Duration bar", "theme")

        # Float windows sit under the bar at reduced opacity (answer 67).
        self._draw_float_bars(config, event, axis, bar_y, bar_h, fill)

        token = self._tk("box:duration")
        self._draw_rect(
            geometry.x,
            bar_y,
            geometry.width,
            bar_h,
            fill=fill,
            fill_opacity=float(
                style.fill_opacity if style.fill_opacity is not None else (token.get("fill_opacity") or 0.85)
            ),
            stroke=style.stroke_color or token.get("stroke") or "none",
            stroke_width=float(style.stroke_width or token.get("stroke_width") or 0),
            stroke_dasharray=style.stroke_dasharray,
            css_class="ec-duration-bar",
        )

        self._note_mark("bar", fill)
        first_shown = chart.index_at_or_after(max(shown_start, chart.first)) or 0
        first_here = chart.index_at_or_after(max(shown_start, axis.first)) or 0
        done = page_progress_width(whole, geometry, (first_here - first_shown) * axis.day_width, event.percent_complete)
        self._draw_progress(config, geometry.x, done, bar_y, bar_h, style)
        self._draw_continuations(config, geometry, bar_y, bar_h)
        if note is not None and (whole.clipped_start or whole.clipped_end):
            note.continues_before = whole.clipped_start
            note.continues_after = whole.clipped_end
            note.mark_drawn(DRAWN_PARTIAL)

        if whole.clipped_start and on_first_page:
            self._note(
                KIND_CLIPPED_START,
                event.task_name,
                event.start,
                f"starts {event.start}, before the range",
            )
        if whole.clipped_end and axis.last == chart.last:
            self._note(
                KIND_CLIPPED_END,
                event.task_name,
                event.end,
                f"ends {event.end}, after the range",
            )

        if start == end and whole.snapped:
            # A single-day event whose own day is not on the axis was
            # moved forward; mark it and report it (answer 22).
            self._draw_icon_svg(
                config.theme_v3.gantt.marks.snapped_event,
                geometry.x + geometry.width / 2,
                self._icon_baseline(bar_y + bar_h / 2, bar_h),
                bar_h,
                anchor="middle",
                css_class="ec-event-icon",
                details_role="snapped",
            )
            self._note(
                KIND_SNAPPED_EVENT,
                event.task_name,
                event.start,
                "drawn on the next working day",
            )

        return RowAnchor(
            left=geometry.x,
            right=geometry.x + geometry.width,
            y=bar_y + bar_h / 2,
        )

    def _draw_float_bars(
        self,
        config: CalendarConfig,
        event,
        axis: Span,
        bar_y: float,
        bar_h: float,
        fill: str,
    ) -> None:
        """Draw the earliest/latest windows around the task's own dates."""
        scale = float(config.theme_v3.gantt.float_opacity_scale)
        for _name, begin, finish in float_spans(event):
            begin_date, finish_date = _to_date(begin), _to_date(finish)
            if begin_date is None or finish_date is None:
                continue
            span = bar_geometry(axis, begin_date, finish_date)
            if not span.visible:
                continue
            self._draw_rect(
                span.x,
                bar_y,
                span.width,
                bar_h,
                fill=fill,
                fill_opacity=scale,
                css_class="ec-float-bar",
            )

    def _draw_progress(
        self,
        config: CalendarConfig,
        x: float,
        width: float,
        bar_y: float,
        bar_h: float,
        style: StyleResult,
    ) -> None:
        """Percent-complete line along the bar from *x*, measured in working days."""
        if width <= 0:
            return

        line_y = bar_y + bar_h / 2
        self._draw_line(
            x,
            line_y,
            x + width,
            line_y,
            stroke=config.theme_v3.lines.progress.color,
            stroke_width=float(config.theme_v3.lines.progress.width),
            stroke_dasharray=style.stroke_dasharray,
            css_class="ec-progress-line",
        )

    def _draw_continuations(
        self,
        config: CalendarConfig,
        geometry: BarGeometry,
        bar_y: float,
        bar_h: float,
    ) -> None:
        """Icons inside the bar edges where the span leaves the range."""
        if geometry.clipped_start:
            self._draw_icon_svg(
                "arrow-bar-left",
                geometry.x + bar_h / 2,
                self._icon_baseline(bar_y + bar_h / 2, bar_h),
                bar_h,
                anchor="middle",
                css_class="ec-continuation-icon",
                details_role="continuation_before",
            )
        if geometry.clipped_end:
            self._draw_icon_svg(
                resolve_continuation_icon(config.theme_v3.continuation.icon_after, "horizontal", "arrow-right"),
                geometry.x + geometry.width - bar_h / 2,
                self._icon_baseline(bar_y + bar_h / 2, bar_h),
                bar_h,
                anchor="middle",
                css_class="ec-continuation-icon",
                details_role="continuation_after",
            )

    def _draw_rollup_bracket(
        self,
        config: CalendarConfig,
        axis: Span,
        start: date,
        end: date,
        bar_y: float,
        bar_h: float,
        style: StyleResult,
    ) -> RowAnchor | None:
        """Downward-facing bracket spanning the rollup's own dates.

        Suppressed when either date is missing -- children are never
        consulted, so a rollup row with no dates simply has no bracket
        (answer 20).
        """
        geometry = bar_geometry(axis, start, end)
        if not geometry.visible:
            return None

        token = self._tk("line:axis")
        color = style.stroke_color or token.get("color") or config.get_line_style("ec-axis-line").color
        width = float(style.stroke_width or token.get("width") or 1.5)
        top = bar_y
        foot = bar_y + bar_h
        right = geometry.x + geometry.width

        self._draw_lines(
            [
                (geometry.x, foot, geometry.x, top),
                (geometry.x, top, right, top),
                (right, top, right, foot),
            ],
            stroke=color,
            stroke_width=width,
            stroke_dasharray=style.stroke_dasharray,
            css_class="ec-rollup-bracket",
        )
        self._note_mark("bracket", color, "rollup")

        return RowAnchor(left=geometry.x, right=right, y=(top + foot) / 2)

    def _draw_milestone(
        self,
        config: CalendarConfig,
        axis: Span,
        event,
        anchor_day: date,
        row_y: float,
        row_h: float,
        style: StyleResult,
    ) -> RowAnchor | None:
        """Milestone glyph, anchored on the end date (answer 23)."""
        index = self._mark_column(axis, anchor_day)
        if index is None:
            return None

        size = max(min(float(config.theme_v3.gantt.bar_height) * 1.3, row_h - 1.0), 1.0)
        self._draw_icon_svg(
            style.icon or config.theme_v3.gantt.marks.milestone,
            axis.center_of(index),
            self._icon_baseline(row_y + row_h / 2, size),
            size,
            anchor="middle",
            color=style.icon_color or self._tk("icon:milestone").get("color"),
            css_class="ec-milestone-marker",
        )

        center_x = axis.center_of(index)
        return RowAnchor(
            left=center_x - size / 2,
            right=center_x + size / 2,
            y=row_y + row_h / 2,
        )

    def _draw_deadline(
        self,
        config: CalendarConfig,
        axis: Span,
        event,
        row_y: float,
        row_h: float,
    ) -> None:
        """Deadline glyph on the chart, when the task carries one (answer 21)."""
        deadline = _to_date(event.deadline)
        if deadline is None or not axis.days:
            return
        index = self._mark_column(axis, deadline)
        if index is None:
            return

        size = max(min(float(config.theme_v3.gantt.bar_height), row_h - 2.0), 1.0)
        self._draw_icon_svg(
            config.theme_v3.gantt.marks.deadline,
            axis.center_of(index),
            self._icon_baseline(row_y + row_h / 2, size),
            size,
            anchor="middle",
            css_class="ec-event-icon",
            details_role="deadline",
        )

    def _bar_fill(self, config: CalendarConfig, event, style: StyleResult) -> str:
        """Bar color: a matching style_rule, then the event, then the theme."""
        if style.fill_color:
            return str(style.fill_color)
        if event.color:
            return str(event.color)
        group_color = getattr(self, "_bar_group_colors", {}).get((event.resource_group or "").strip())
        if group_color:
            return group_color
        return self._tk("box:duration").get("fill") or config.theme_v3.boxes.duration.fill

    def _log_hidden_holidays(
        self,
        config: CalendarConfig,
        start: date,
        end: date,
        days: list[date],
        db: CalendarDB,
    ) -> None:
        """Report holidays that fall on days the axis does not show.

        Under ``weekend_style == 0`` a holiday landing on a weekend has
        no column to shade, so it is reported rather than lost (answer 14).
        """
        from config.config import weekend_style_is_workweek

        if not weekend_style_is_workweek(int(config.weekend_style)):
            return

        visible = set(days)
        cursor = start
        while cursor <= end:
            if cursor not in visible:
                classes = classify_day(cursor, db, config)
                if classes & {"federal_holiday", "company_holiday"}:
                    self._note(
                        KIND_HIDDEN_HOLIDAY,
                        "",
                        cursor.strftime("%Y%m%d"),
                        "falls on a hidden weekend day",
                    )
            cursor += timedelta(days=1)

    # ── Dependencies ──────────────────────────────────────────────────────

    def _build_link_graph(self, config: CalendarConfig, rows: list, pages: list) -> None:
        """Resolve every link once and number the ones pagination breaks.

        Resolution runs against the whole chart, so "on another page" stays
        distinct from "no such task".  Numbering is chart-level for the
        same reason a page number is: ⑦ has to mean one thing in every
        file.
        """
        self._dependencies = []
        self._references = {}
        self._reference_marks = {}

        if not rows:
            return

        dependencies, exceptions = resolve_dependencies(rows, {row.index for row in rows})
        for exception in exceptions:
            self._note(exception.kind, exception.task, exception.datekey, exception.detail)
        self._dependencies = dependencies

        # Rows share a page when they fall in the same row block; horizontal
        # pages repeat every row, so the block is what decides it.
        block_of: dict[int, int] = {}
        for page in pages:
            for index in range(page.row_start, page.row_end):
                block_of.setdefault(index, page.row_start)

        def same_page(a: int, b: int) -> bool:
            return block_of.get(a) == block_of.get(b)

        references, _unnumbered = assign_cross_page_references(
            dependencies,
            same_page,
            list(config.theme_v3.gantt.marks.link_ref_icon_families),
            int(config.theme_v3.gantt.marks.link_ref_family_size),
            set(getattr(self, "_icon_svg_map", {}) or {}) or None,
        )
        self._references = references

        by_index = {row.index: row for row in rows}
        for reference in references.values():
            source = by_index.get(reference.source_index)
            self._reference_marks.setdefault(reference.target_index, []).append(reference.icon)
            target = by_index.get(reference.target_index)
            note = self._details_note(target.event) if target is not None else None
            if note is not None and reference.icon not in note.refs:
                note.refs.append(reference.icon)
            self._note(
                KIND_OFFCHART_DEPENDENCY,
                target.event.task_name if target else "",
                "",
                f"{reference.icon}: depends on {source.event.task_name if source else '?'}, drawn on another page",
            )

    def _draw_dependencies(
        self,
        config: CalendarConfig,
        rows: list,
        anchors: dict[int, RowAnchor],
    ) -> None:
        """Draw an arrow for every resolvable link between drawn rows.

        Arrows appear whenever the data supports them (answer 28); a
        predecessor that is not on the chart becomes a stub ending in the
        off-chart icon, and every unresolved or unparseable reference is
        reported for the details page (answer 27).
        """
        if not config.theme_v3.gantt.show_dependencies or not anchors:
            return

        dependencies = list(getattr(self, "_dependencies", []))
        by_index = {row.index: row for row in rows}

        # One stub per source event whose successors are elsewhere, ending
        # in one number per successor it could not reach.
        by_source: dict[int, list[CrossPageReference]] = {}
        for reference in getattr(self, "_references", {}).values():
            if reference.source_index in anchors:
                by_source.setdefault(reference.source_index, []).append(reference)
        for source_index, references in by_source.items():
            self._draw_reference_stub(config, source_index, references, anchors, by_index)

        if not dependencies:
            return
        engine = getattr(self, "_style_engine", None)

        for dependency in dependencies:
            successor = anchors.get(dependency.successor_index)
            if successor is None:
                continue

            style = StyleResult()
            row = by_index.get(dependency.successor_index)
            if engine is not None and row is not None:
                style = engine.evaluate_target(ARROW_STYLE_TARGET, row.event, link_type=dependency.link_type)

            if dependency.predecessor_index is None:
                # No far end anywhere: an unnumbered stub, as before.
                route = stub_route(successor, length=DEFAULT_STUB * 3)
                self._draw_arrow(config, route, style)
                tail_x, tail_y = route.points[0]
                with self._event_scope(row.event if row is not None else None):
                    self._draw_icon_svg(
                        config.theme_v3.gantt.marks.offchart_dependency,
                        tail_x,
                        self._icon_baseline(tail_y, DEFAULT_STUB * 2),
                        DEFAULT_STUB * 2,
                        anchor="middle",
                        css_class="ec-event-icon",
                        details_role="offchart",
                    )
                continue

            predecessor = anchors.get(dependency.predecessor_index)
            if predecessor is None:
                # The far end is on another page; its stub is drawn there
                # and this row carries the number in its reference column.
                continue

            lo, hi = sorted((dependency.predecessor_index, dependency.successor_index))
            obstacles = [a for index, a in anchors.items() if lo < index < hi]
            row_h = float(config.theme_v3.gantt.row_height)
            self._draw_arrow(
                config,
                route_arrow(
                    predecessor,
                    successor,
                    dependency.link_type,
                    obstacles=obstacles,
                    row_h=row_h,
                    entry_run=float(config.theme_v3.lines.dependency.marker_end_size) + 2.0,
                    bar_h=float(config.theme_v3.gantt.bar_height),
                ),
                style,
            )

    def _draw_reference_stub(
        self,
        config: CalendarConfig,
        source_index: int,
        references: list[CrossPageReference],
        anchors: dict[int, RowAnchor],
        by_index: dict,
    ) -> None:
        """Draw one forward stub from a source event to its numbered icons.

        One stub per event however many successors it could not reach
        (answer 3); each of those successors has its own number, so the
        stub ends in a run of icons, one per off-page task.
        """
        source = anchors[source_index]
        length = DEFAULT_STUB * 3

        style = StyleResult()
        engine = getattr(self, "_style_engine", None)
        row = by_index.get(source_index)
        if engine is not None and row is not None:
            style = engine.evaluate_target(ARROW_STYLE_TARGET, row.event)

        tail = (source.right, source.y)
        head = (source.right + length, source.y)
        route = ArrowRoute(
            path_d=f"M {tail[0]:.8f} {tail[1]:.8f} L {head[0]:.8f} {head[1]:.8f}",
            points=[tail, head],
            head_dir=+1,
        )
        self._draw_arrow(config, route, style)
        size = DEFAULT_STUB * 2
        with self._event_scope(row.event if row is not None else None):
            for position, reference in enumerate(sorted(references, key=lambda r: r.number)):
                self._draw_icon_svg(
                    reference.icon,
                    source.right + length + DEFAULT_STUB + position * size,
                    self._icon_baseline(source.y, size),
                    size,
                    anchor="middle",
                    css_class="ec-event-icon",
                    details_role="link_ref",
                )

    def _draw_arrow(
        self,
        config: CalendarConfig,
        route: ArrowRoute,
        style: StyleResult,
    ) -> None:
        """Stroke one orthogonal leader, capped with an oriented arrowhead.

        The head is an SVG ``<marker>`` rather than drawn segments, so it
        follows the final segment — the same mechanism PIT uses for its
        callout leaders.  A ``style_rule`` may override the stroke and the
        marker kind/size through the usual vocabulary.
        """
        dep = config.theme_v3.lines.dependency
        color = style.stroke_color or dep.color
        width = float(style.stroke_width or dep.width)
        opacity = float(style.stroke_opacity if style.stroke_opacity is not None else dep.opacity)

        override = style.leader_override or {}
        marker_kind = override.get("marker_end") or dep.marker_end or "arrow-head"
        marker_size = float(override.get("marker_end_size") or dep.marker_end_size)
        marker_id = (
            None
            if marker_kind == "none"
            else self._ensure_arrow_marker_def(
                marker_kind,
                override.get("arrow_color") or color,
                marker_size,
                prefix="gantt-marker",
                css_class="ec-dependency-arrow",
            )
        )

        self._draw_path(
            route.path_d,
            stroke=color,
            stroke_width=width,
            stroke_opacity=opacity,
            stroke_dasharray=style.stroke_dasharray or dep.dasharray,
            stroke_linecap=override.get("linecap") or dep.linecap,
            stroke_linejoin=override.get("linejoin") or dep.linejoin,
            marker_end=marker_id,
            css_class="ec-dependency-arrow",
        )

    def _draw_reference_cell(
        self,
        config: CalendarConfig,
        row,
        col_x: float,
        col_w: float,
        row_y: float,
        row_h: float,
        font_size: float,
    ) -> None:
        """Draw this row's cross-page reference icons, if it has any.

        A row can be the far end of links from several source events, so
        the cell may hold more than one icon.  The details page lists every
        reference, so capping the drawn count costs nothing but ink.
        """
        icons = getattr(self, "_reference_marks", {}).get(row.index)
        if not icons:
            return

        icons = icons[: max(1, int(config.theme_v3.gantt.marks.link_ref_max_icons))]
        size = min(font_size, row_h - 1.0)
        step = min(size, col_w / len(icons))
        # Centre the run of icons within the cell.
        first_x = col_x + col_w / 2 - step * (len(icons) - 1) / 2

        for position, icon in enumerate(icons):
            self._draw_icon_svg(
                icon,
                first_x + position * step,
                self._icon_baseline(row_y + row_h / 2, size),
                size,
                anchor="middle",
                css_class="ec-event-icon",
            )

    # ── Small shared helpers ──────────────────────────────────────────────

    def _grid_style(self) -> tuple[str, float, float]:
        """``(color, width, opacity)`` for grid and separator strokes."""
        token = self._tk("line:grid")
        return (
            token.get("color") or "grey",
            float(token.get("width") or 0.5),
            float(token.get("opacity") or 0.5),
        )

    def _draw_clipped_text(
        self,
        text: str,
        x: float,
        baseline_y: float,
        width: float,
        font: str,
        font_size: float,
        color: str,
        *,
        align: str = "left",
        css_class: str | None = None,
    ) -> None:
        """Draw one line inside *width*, honoring the column's alignment."""
        if not text or width <= 0 or font_size <= 0:
            return

        anchor = {"left": "start", "center": "middle", "right": "end"}.get(align, "start")
        if anchor == "middle":
            draw_x = x + width / 2
        elif anchor == "end":
            draw_x = x + width
        else:
            draw_x = x

        self._draw_text(
            draw_x,
            baseline_y,
            text,
            font,
            font_size,
            fill=color,
            anchor=anchor,
            max_width=width,
            css_class=css_class,
        )
