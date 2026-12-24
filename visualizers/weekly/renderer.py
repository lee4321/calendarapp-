"""
Weekly calendar SVG renderer.

Renders weekly calendar visualization using drawsvg for SVG generation.
"""

from __future__ import annotations

import logging
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import arrow

from config import role_styles
from config.config import (
    get_font_path,
    resolve_page_margins,
    weekend_style_is_workweek,
    weekend_style_starts_sunday,
)
from renderers.details_record import DRAWN_PARTIAL, KIND_ROW_FALLBACK
from renderers.duration_bar import (
    BarAppearance,
    bar_appearance,
    bar_content,
    bar_exceptions,
    bar_rows,
    dimmed,
    draw_duration_bar,
    plan_bar,
    record_bar_notices,
    repeated_number,
    shows_event_notes,
)
from renderers.svg_base import BaseSVGRenderer
from renderers.text_utils import shrinktext, string_width
from renderers.timescale import PeriodLabels, grid_period_labels
from shared import style_trace
from shared.data_models import Event
from shared.date_utils import get_week_number
from shared.day_classifier import classify_day
from shared.duration_bar import BarStyle, bar_height, row_sizes
from shared.fiscal_renderer import get_fiscal_period_color
from shared.item_order import sort_events
from shared.palettes import bar_group_colors, resolve_theme_palettes
from shared.rule_engine import DayContext, StyleEngine, StyleResult

if TYPE_CHECKING:
    from config.config import CalendarConfig
    from shared.db_access import CalendarDB
    from visualizers.base import CoordinateDict


logger = logging.getLogger(__name__)


# Visual treatment for non-active event statuses. Active events render at
# full opacity. Other statuses (when surfaced via --status) are dimmed so
# they are visually distinguishable without changing layout.
_STATUS_OPACITY: dict[str, float] = {
    "active": 1.0,
    "draft": 0.55,
    "on-hold": 0.50,
    "cancelled": 0.35,
    "archived": 0.25,
}


#: Line spacing of holiday names sharing a day box, as a multiple of font size.
_HOLIDAY_LINE_HEIGHT = 1.15


def _status_opacity(status: str | None) -> float:
    """Return the opacity multiplier for an event status. Unknown → 1.0."""
    if not status:
        return 1.0
    return _STATUS_OPACITY.get(str(status).strip().lower(), 1.0)


def _weekly_style_rules(config: CalendarConfig) -> list:
    """The theme's conditional style rules, for the StyleEngine."""
    return role_styles.style_rules(config.theme_v3)


@dataclass(frozen=True)
class OverflowEntry:
    """Record of an event or duration that could not fit on the calendar."""

    start: str  # YYYYMMDD
    end: str  # YYYYMMDD
    task_name: str
    datekey: str | None  # The daykey where overflow was detected


def _event_icon_size(config: CalendarConfig) -> float:
    """Default event and duration icon size: the height of the event name text."""
    return role_styles.role_text(config, "event_name").size


class WeeklyCalendarRenderer(BaseSVGRenderer):
    """
    Renderer for weekly calendar visualization.

    Produces an SVG with a grid of day boxes, events placed on days,
    and multi-day durations spanning across boxes.
    """

    # Tokens pre-resolved once per render; see BaseSVGRenderer._populate_tokens.
    TOKEN_VISUALIZER = "weekly"
    TOKENS = (
        "text:day_number",
        "text:event_name",
        "text:event_notes",
        "text:fiscal_label",
        "text:week_number",
        "text:holiday_title",
        "box:cell",
        "icon:event",
        "icon:overflow",
    )

    def _build_day_boxes(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        db: CalendarDB,
        adjustedstart: arrow.Arrow,
        adjustedend: arrow.Arrow,
        events_by_day: dict[str, list[Event]],
    ) -> tuple[list[str], dict]:
        """
        First pass: draw all day boxes and return visible day keys and row coords.

        Args:
            config: Calendar configuration
            coordinates: Layout coordinates
            db: Database access instance
            adjustedstart: Calendar start as arrow object
            adjustedend: Calendar end as arrow object
            events_by_day: Events keyed by YYYYMMDD for style rule evaluation

        Returns:
            Tuple of (days_to_print list, rows_on_days dict)
        """
        rows_on_days = defaultdict(dict)
        days_to_print = []
        style_engine = StyleEngine(_weekly_style_rules(config))

        for oneday in arrow.Arrow.range("day", adjustedstart, adjustedend):
            daykey = oneday.format("YYYYMMDD")

            # Not all days may be on calendar (weekends may be hidden)
            if daykey not in coordinates:
                continue

            X, Y, W, H = coordinates[daykey]
            days_to_print.append(daykey)

            dbc = self._day_box_coords(config, X, Y, W, H)
            rows_on_days[daykey] = dbc["Row_Coords"]

            shadespecialday = self._get_special_markings(daykey, db, config.country)
            daytitle, dayicon = self._get_special_day_title(daykey, db, config.country)

            day_classes = classify_day(oneday.date(), db, config)
            ctx = DayContext(
                date=daykey,
                federal_holiday="federal_holiday" in day_classes,
                company_holiday="company_holiday" in day_classes,
                nonworkday=bool(day_classes),
                workday=not bool(day_classes),
                weekend="weekend" in day_classes,
            )
            style_result = style_engine.evaluate_day(ctx, events_by_day.get(daykey, []))

            self._draw_day_box(
                config,
                oneday,
                X,
                Y,
                W,
                H,
                daytitle,
                dayicon,
                shadespecialday,
                style_result=style_result,
            )

        return days_to_print, rows_on_days

    def _place_all_events(
        self,
        config: CalendarConfig,
        event_objects: list[Event],
        days_to_print: list[str],
        rows_on_days: dict,
    ) -> tuple[dict, int, list[OverflowEntry]]:
        """
        Second pass: place events and durations onto the calendar.

        Args:
            config: Calendar configuration
            event_objects: Normalized Event objects
            days_to_print: List of visible day keys
            rows_on_days: Row availability dict (mutated in place)

        Returns:
            Tuple of (rows_on_days, overflow_count, overflow_entries)
        """
        overflow_count = 0
        overflow_entries: list[OverflowEntry] = []

        event_objects = sort_events(event_objects, config.theme_v3.events.item_placement_order)

        for t in event_objects:
            daystart = arrow.get(arrow.get(t.start).date())
            dayend = arrow.get(arrow.get(t.end).date())

            if t.notes and t.notes in ("HOLIDAY", "USFederal", "CanFED"):
                continue

            placed = False
            had_overflow = False
            # Everything drawn for t -- its icons, its bar -- belongs to t
            # in the render record.
            with self._event_scope(t):
                if config.milestones and t.milestone:  # noqa: SIM114 - configured apart from events
                    if t.datekey in days_to_print:
                        rows_on_days, had_overflow = self._place_event_and_notes(config, rows_on_days, t, t.datekey)
                        placed = True

                elif (daystart == dayend) and config.includeevents and (t.task_name and t.task_name.strip()):
                    if t.datekey in days_to_print:
                        rows_on_days, had_overflow = self._place_event_and_notes(config, rows_on_days, t, t.datekey)
                        placed = True

                elif (daystart != dayend) and config.includedurations:
                    rows_on_days, had_overflow = self._place_duration(config, days_to_print, rows_on_days, t, t.datekey)
                    placed = True

            if placed and had_overflow:
                overflow_count += 1
                overflow_entries.append(
                    OverflowEntry(
                        start=t.start,
                        end=t.end,
                        task_name=t.task_name or "",
                        datekey=t.datekey,
                    )
                )
            elif placed:
                self._note_drawn(t)

        return rows_on_days, overflow_count, overflow_entries

    def _render_content(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        events: list,
        db: CalendarDB,
    ) -> tuple[int, list[OverflowEntry]]:
        """
        Render weekly calendar content.

        Args:
            config: Calendar configuration
            coordinates: Layout coordinates
            events: Event list
            db: Database access instance

        Returns:
            Tuple of (overflow_count, list of OverflowEntry records)
        """
        adjustedstart = arrow.get(config.adjustedstart, "YYYYMMDD")
        adjustedend = arrow.get(config.adjustedend, "YYYYMMDD")
        event_objects = [Event.from_dict(e) for e in events]

        # Preload all SVG patterns and reset per-page def registry.
        self._pattern_svg_cache = db.get_all_patterns()
        self._registered_pattern_ids = set()
        self._load_icon_svg_cache(db)
        resolve_theme_palettes(config, db)
        self._bar_group_colors = bar_group_colors(config, [e for e in event_objects if e.is_duration], db)
        self._populate_tokens(config)
        if hasattr(self, "_period_label_cache"):
            del self._period_label_cache

        # Reset per-page overflow tracker. _process_overflow appends to this
        # set; _draw_day_top_row_extras consults it to lay out the day-number
        # row (week-number, overflow icon, holiday icons, optional name).
        self._overflow_daykeys = set()

        events_by_day = self._build_events_by_day(
            config,
            event_objects,
            adjustedstart,
            adjustedend,
        )

        days_to_print, rows_on_days = self._build_day_boxes(
            config, coordinates, db, adjustedstart, adjustedend, events_by_day
        )
        self._note_visible_days(days_to_print)
        self._number_counts = Counter(e.number_icon for e in event_objects if e.number_icon)

        rows_on_days, overflow_count, overflow_entries = self._place_all_events(
            config, event_objects, days_to_print, rows_on_days
        )

        # Day-number row contents now know which days overflowed.
        tk_dn = self._tk("text:day_number")
        dn_font = tk_dn.get("font") or config.get_text_style("ec-day-number").font
        dn_size = tk_dn.get("size")
        dn_font_path = get_font_path(dn_font)
        for daykey in days_to_print:
            oneday = arrow.get(daykey, "YYYYMMDD")
            X, Y, W, H = coordinates[daykey]
            day_num_label = self._build_day_number_label(config, oneday, daykey)
            day_num_width = string_width(day_num_label, dn_font_path, dn_size)
            holidays = self._get_all_special_day_titles(daykey, db, config.country)
            self._draw_day_top_row_extras(
                config,
                oneday,
                daykey,
                X,
                Y,
                W,
                H,
                has_overflow=daykey in self._overflow_daykeys,
                holidays=holidays,
                day_num_width=day_num_width,
            )

        overflow_entries.sort(key=lambda e: (e.start, e.end, e.task_name))
        return overflow_count, overflow_entries

    def _day_box_coords(
        self,
        config: CalendarConfig,
        x: float,
        y: float,
        width: float,
        height: float,
    ) -> dict:
        """
        Calculate positions of individual elements within a single day box.

        Args:
            config: Calendar configuration
            x: X coordinate of day box
            y: Y coordinate of day box
            width: Width of day box
            height: Height of day box

        Returns:
            Dict with coordinates for Number, Event positions, Row_Coords, etc.
        """
        name_size = self._tk("text:event_name").get("size")
        day_num_size = self._tk("text:day_number").get("size")
        textrowheight = round(name_size * 1.3, 2)

        # All Y coordinates are in SVG space: y is the TOP edge of the day box,
        # y + height is the BOTTOM edge, and Y increases downward.
        # Baseline sits within the reserved top_clearance band (1.2× font_size,
        # see _draw_svg_pattern) so the digits clear the day-box stroke.
        numX = round((x + width) - (day_num_size * 0.25), 2)
        numY = round(y + (day_num_size * 1.1), 2)

        eventIconX = round(x + (width * 0.01), 2)
        eventIconY = round(numY + (textrowheight * 1.1), 2)

        eventTextX = round(eventIconX + (textrowheight * 1.1), 2)
        eventTextY = eventIconY

        overflowindicatorX = eventIconX
        overflowindicatorY = round(numY - (textrowheight / 2), 2)

        dayIconX = overflowindicatorX
        dayIconY = overflowindicatorY
        dayNameX = round(dayIconX + (textrowheight * 1.1), 2)
        dayNameY = dayIconY

        # Calculate virtual rows for events and durations.
        # Row 0 starts at eventTextY (below the day-number baseline plus a
        # textrowheight*1.1 gap), so available height = box bottom - row 0 top.
        MaxRows = max(0, int(((y + height) - eventTextY) / textrowheight))
        config.maxrows = MaxRows

        Row_Coords = {}
        Y = eventTextY
        H = textrowheight
        iconx = eventIconX
        textx = eventTextX
        # In SVG space, text baseline sits ~80% from the top of the row
        # (equivalent to 20% from the bottom in the original PDF convention).
        texty = Y + (textrowheight * 0.8)
        icony = texty

        for r in range(MaxRows):
            coord_tuple = (x, Y, width, H, textx, texty, iconx, icony, False)
            Row_Coords[r] = coord_tuple
            Y = round(Y + textrowheight, 2)
            texty = Y + (textrowheight * 0.8)
            icony = texty

        return {
            "Number": (numX, numY),
            "Day_Icon": (dayIconX, dayIconY),
            "Event_Icon": (eventIconX, eventIconY),
            "Event_Text": (eventTextX, eventTextY),
            "Day_Name": (dayNameX, dayNameY),
            "Overflow": (overflowindicatorX, overflowindicatorY),
            "MaxRows": MaxRows,
            "Row_Coords": Row_Coords,
        }

    def _get_special_markings(
        self,
        daykey: str,
        db: CalendarDB,
        country: str | None = None,
    ) -> str:
        """
        Get special markings for a day that affect shading.

        Args:
            daykey: Date in YYYYMMDD format
            db: CalendarDB instance
            country: Country code filter for government holiday lookup

        Returns:
            shadespecialday is "government", "company", or "" (no shade)
        """
        shadespecialday = ""

        # Government holidays take priority
        if db.is_government_nonworkday(daykey, country):
            shadespecialday = "government"

        # Company special days (only if not already a government nonworkday)
        markings = db.get_special_markings_for_date(daykey)
        if not shadespecialday and markings.get("nonworkday", False):
            shadespecialday = "company"

        return shadespecialday

    def _get_special_day_title(
        self,
        daykey: str,
        db: CalendarDB,
        country: str | None = None,
    ) -> tuple[str | bool, str]:
        """
        Determine if this day is a special day (holiday) and get its title.

        Args:
            daykey: Date in YYYYMMDD format
            db: CalendarDB instance
            country: Country code filter; None selects all countries.

        Returns:
            Tuple of (daytitle: str|False, dayicon: str)
        """
        daytitle = False
        dayicon = ""

        title, icon = db.get_holiday_title_for_date(daykey, country)
        if title:
            daytitle = title
            dayicon = icon or ""

        return daytitle, dayicon

    def _get_all_special_day_titles(
        self,
        daykey: str,
        db: CalendarDB,
        country: str | None = None,
    ) -> list[tuple[str, str]]:
        """
        Return every special-day marking for ``daykey`` (federal holidays
        first, then company special days), as a list of ``(name, icon)``
        tuples.  Numeric icon IDs are resolved through ``fonticon``.

        Used when multiple markings need to be rendered side-by-side on the
        day-number row (see ``_draw_day_top_row_extras``).
        """
        results: list[tuple[str, str]] = []

        for h in db.get_holidays_for_date(daykey, country):
            name = h.get("displayname")
            if not name:
                continue
            raw_icon = h.get("icon") or h.get("displayiconid") or h.get("displayicon") or ""
            icon = str(raw_icon).strip()
            if icon.isdigit():
                resolved = db.get_icon_by_id(int(icon))
                if resolved:
                    icon = resolved
            results.append((str(name), icon))

        for day in db.get_special_days_for_date(daykey):
            name = day.get("name")
            if name:
                results.append((str(name), str(day.get("icon") or "")))

        return results

    def _build_events_by_day(
        self,
        config: CalendarConfig,
        event_objects: list[Event],
        adjustedstart: arrow.Arrow,
        adjustedend: arrow.Arrow,
    ) -> dict[str, list[Event]]:
        """Build a mapping from YYYYMMDD datekey to Event objects present on that day."""
        result: dict[str, list[Event]] = defaultdict(list)

        for t in event_objects:
            daystart = arrow.get(arrow.get(t.start).date())
            dayend = arrow.get(arrow.get(t.end).date())

            span_start = max(daystart, adjustedstart)
            span_end = min(dayend, adjustedend)
            if span_end < span_start:
                continue

            if t.milestone and config.milestones:  # noqa: SIM114 - configured apart from events
                day_key = t.datekey or daystart.format("YYYYMMDD")
                result[day_key].append(t)
            elif daystart == dayend and config.includeevents:
                day_key = t.datekey or daystart.format("YYYYMMDD")
                result[day_key].append(t)
            elif daystart != dayend and config.includedurations:
                for oneday in arrow.Arrow.range("day", span_start, span_end):
                    result[oneday.format("YYYYMMDD")].append(t)

        return dict(result)

    def _resolve_day_box_fill(
        self,
        config: CalendarConfig,
        oneday_str: str,
        month: str,
        shadespecialday: str | bool,
    ) -> tuple[str, float]:
        """Return (fill_color, fill_opacity) for a day box."""
        theme = config.theme_v3
        month_colors = theme.palettes.month_colors

        if shadespecialday == "government":
            fill_color = theme.holidays.federal.color or "red"
            fill_opacity = theme.holidays.federal.opacity
        elif shadespecialday:
            fill_color = theme.holidays.company.color or "green"
            fill_opacity = theme.holidays.company.opacity
        elif theme.fiscal.use_period_colors and config.fiscal_lookup:
            fiscal_info = config.fiscal_lookup.get(oneday_str)
            fill_color = get_fiscal_period_color(fiscal_info, config) if fiscal_info else month_colors[month]
            fill_opacity = theme.shading.month_opacity
        else:
            fill_color = month_colors[month]
            fill_opacity = theme.shading.month_opacity

        # Highlight the current day if the theme asks (applied last, overrides above)
        highlight = theme.today.highlight
        if highlight.show and arrow.now().format("YYYYMMDD") == oneday_str:
            fill_color, fill_opacity = highlight.color, highlight.opacity

        return fill_color, fill_opacity

    def _build_day_number_label(
        self,
        config: CalendarConfig,
        oneday: arrow.Arrow,
        oneday_str: str,
    ) -> str:
        """Build the day number string with optional month indicator prefix."""
        boxdate = oneday.format("D")
        monthname = oneday.format("MMM")
        dayoftheweek = oneday.format("ddd")

        month_indicator = ""
        if config.include_month_name:
            month_indicator = monthname + " "

        # The month name leads the 1st, the first day shown, and -- in a
        # work-week view -- a Monday 2nd or 3rd whose 1st fell on a weekend.
        if (
            boxdate == "1"
            or oneday_str == config.adjustedstart
            or (weekend_style_is_workweek(config.weekend_style) and boxdate in ("2", "3") and dayoftheweek == "Mon")
        ):
            boxdate = month_indicator + boxdate

        return boxdate

    def _period_labels(self, config: CalendarConfig) -> PeriodLabels | None:
        """The fiscal period labels of the page, from the timescale's ``fiscal_period`` row (cached per render)."""
        if not hasattr(self, "_period_label_cache"):
            self._period_label_cache = grid_period_labels(config)
        return self._period_label_cache

    def _draw_fiscal_label(
        self,
        config: CalendarConfig,
        oneday: arrow.Arrow,
        oneday_str: str,
        dbc: dict,
        label_x: float,
    ) -> float:
        """Draw the fiscal period label on the left side of the day number row.

        The label is the one the theme's ``fiscal_period`` timescale row gives
        the day: the period's start label, the end label, or both.  Returns the
        width of the drawn label (0.0 if nothing drawn).
        """
        labels = self._period_labels(config)
        if labels is None:
            return 0.0
        day = oneday.date()
        fiscal_label = " ".join(p for p in (labels.start.get(day), labels.end.get(day)) if p).strip()
        if not fiscal_label:
            return 0.0

        style = labels.text
        font_path = get_font_path(style.font)
        label_width = string_width(fiscal_label, font_path, style.size) if font_path else 0.0
        self._draw_text(
            label_x,
            dbc["Number"][1],
            fiscal_label,
            style.font,
            style.size,
            fill=style.color,
            fill_opacity=style.opacity,
            css_class="ec-fiscal-label",
        )
        return label_width

    def _draw_week_number_label(
        self,
        config: CalendarConfig,
        oneday: arrow.Arrow,
        y1: float,
        box_left: float,
        label_x: float,
        label_width: float,
    ) -> float:
        """Draw week number on week-start days, vertically centered with the day number.

        The label baseline is shifted up by 0.3 * (day_num_size - wn_size) so
        its visual center aligns with the day number's center (same convention
        used for holiday markings — see _draw_day_top_row_extras).

        Returns the rightmost x-coordinate occupied by the in-box week-number
        label, so callers can shift downstream content to avoid overlap.
        Returns 0.0 when nothing was drawn inside the box (skipped, or drawn
        in the left page margin).
        """
        if not (config.include_week_numbers):
            return 0.0

        week_start_sunday = weekend_style_starts_sunday(config.weekend_style)
        is_week_start = oneday.isoweekday() == 7 if week_start_sunday else oneday.isoweekday() == 1
        if not is_week_start:
            return 0.0

        anchor = None
        if config.week_number_mode == "custom" and config.week1_start:
            try:
                anchor = arrow.get(config.week1_start, "YYYYMMDD")
            except Exception:
                anchor = None
        week_num = get_week_number(
            oneday,
            mode=config.week_number_mode,
            anchor=anchor,
        )
        if week_num <= 0:
            return 0.0

        try:
            week_text = config.theme_v3.week_numbers.label_format.format(num=week_num)
        except (KeyError, ValueError):
            week_text = f"W{week_num:02d}"
        tk_wn = self._tk("text:week_number")
        wn_size = tk_wn.get("size")
        day_num_size = self._tk("text:day_number").get("size")
        margins = resolve_page_margins(config)
        drew_inside = False
        if margins["left"] > 0:
            wn_x = box_left - 2.0
            anchor = "end"
        else:
            gap = day_num_size * 0.3
            wn_x = label_x + (label_width + gap if label_width else 0.0)
            anchor = "start"
            drew_inside = True
        _ts_wn = config.get_text_style("ec-week-number")
        wn_font = tk_wn.get("font") or _ts_wn.font
        wn_color = tk_wn.get("color") or _ts_wn.color
        # Center the week-number label vertically with the day number by
        # shifting its baseline up by 0.3 * (day_num_size - wn_size).
        wn_baseline_y = y1 - 0.3 * (day_num_size - wn_size)
        self._draw_text(
            wn_x,
            wn_baseline_y,
            week_text,
            wn_font,
            wn_size,
            fill=wn_color,
            fill_opacity=self._tk_opacity("text:week_number", _ts_wn),
            anchor=anchor,
            css_class="ec-week-number",
        )

        if not drew_inside:
            return 0.0
        font_path = get_font_path(wn_font)
        text_w = string_width(week_text, font_path, wn_size) if font_path else 0.0
        return wn_x + text_w

    @staticmethod
    def _holiday_names(holidays: list[tuple[str, str]]) -> list[str]:
        """The distinct names in *holidays*, in order.

        Countries share holiday names, so two markings can be one name.
        """
        return list(dict.fromkeys(name for name, _icon in holidays if name))

    @staticmethod
    def _fit_holiday_names(
        names: list[str],
        width: float,
        height: float,
        font_path: str,
        max_size: float,
        min_size: float = 4.0,
    ) -> tuple[list[str], float]:
        """Arrange *names* in a *width* x *height* area.

        Names are kept whole and packed onto lines, separated by commas, at
        the largest size that fits.  When even *min_size* does not, the last
        line takes every name left; the caller squeezes it to *width*.

        Returns:
            Tuple of (lines, font size)
        """

        def pack(size: float) -> list[str]:
            lines = [names[0]]
            for name in names[1:]:
                joined = f"{lines[-1]}, {name}"
                if string_width(joined, font_path, size) <= width:
                    lines[-1] = joined
                else:
                    lines.append(name)
            return lines

        size = max_size
        while size > min_size:
            lines = pack(size)
            if len(lines) * size * _HOLIDAY_LINE_HEIGHT <= height and all(
                string_width(line, font_path, size) <= width for line in lines
            ):
                return lines, size
            size -= 0.5

        size = min(min_size, max_size)
        lines = pack(size)
        room = max(1, int(height / (size * _HOLIDAY_LINE_HEIGHT)))
        if len(lines) > room:
            lines = [*lines[: room - 1], ", ".join(lines[room - 1 :])]
        return lines, size

    def _draw_day_top_row_extras(
        self,
        config: CalendarConfig,
        oneday: arrow.Arrow,
        daykey: str,
        X: float,
        Y: float,
        W: float,
        H: float,
        has_overflow: bool,
        holidays: list[tuple[str, str]],
        day_num_width: float,
    ) -> None:
        """Draw fiscal label, week-number, overflow icon, and holiday
        markings on the day-number row.

        Layout (left → right):
            [fiscal label] [week-number] [overflow icon] [holiday icons]
            [holiday names]                                  ... [day number]

        Every holiday and special-day name is drawn in the space left after
        the icons. One name shrinks to fit it; several share it, wrapping
        within the band above the first event row (see
        ``_fit_holiday_names``), so they never take room from events.

        All elements are vertically centered with the day number using
        baseline shifts of ``0.3 * (day_num_size - element_size)``.
        """
        self._ensure_tokens(config)
        dbc = self._day_box_coords(config, X, Y, W, H)
        oneday_str = daykey
        x1, y1 = dbc["Number"]

        tk_dn = self._tk("text:day_number")
        day_num_size = tk_dn.get("size")

        # 1. Fiscal label and week-number (unchanged from prior behavior).
        label_x = X + (W * 0.02)
        label_width = self._draw_fiscal_label(config, oneday, oneday_str, dbc, label_x)
        wn_right_x = self._draw_week_number_label(config, oneday, y1, X, label_x, label_width)

        # Available horizontal budget runs from the left edge (past any
        # week-number label, etc.) to just before the day number.
        gap = day_num_size * 0.15
        available_right = x1 - day_num_width - gap

        # Starting x for the icon strip: past the leftmost label.
        x1_icon_default, _ = dbc["Day_Icon"]
        base_shift = max(0.0, wn_right_x + (day_num_size * 0.3) - x1_icon_default)
        next_x = x1_icon_default + base_shift

        icon_gap = day_num_size * 0.15

        # 2. Overflow icon (only if this day overflowed). The themable
        # ``box:overflow`` token gives themes a way to paint a halo behind
        # the icon — see _maybe_draw_icon_halo.
        if has_overflow:
            _is_oi = config.get_icon_style("ec-overflow-icon")
            tk_overflow = self._tk("icon:overflow")
            of_color = tk_overflow.get("color") or _is_oi.color
            of_size = day_num_size
            of_baseline_y = y1 - 0.3 * (day_num_size - of_size)
            self._draw_icon_svg(
                config.theme_v3.overflow.icon,
                next_x,
                of_baseline_y,
                of_size,
                color=of_color,
                fallback_name=config.theme_v3.icons.missing.name,
                fallback_size=config.theme_v3.icons.missing.size,
                fallback_color=config.theme_v3.icons.missing.color,
                css_class="ec-overflow-icon",
                box_token="box:overflow",
                box_ctx={"date": daykey},
            )
            next_x += of_size + icon_gap

        if not holidays:
            return

        # 3. Holiday / special-day icons. Sized at the unshrunk holiday
        # title size so fidelity matches the rest of the row.
        _ts_ht = config.get_text_style("ec-holiday-title")
        _is_ei = config.get_icon_style("ec-event-icon")
        tk_ht = self._tk("text:holiday_title")
        tk_en = self._tk("text:event_name")
        tk_icon_ev = self._tk("icon:event")
        ht_font = tk_ht.get("font") or _ts_ht.font
        ht_color = tk_ht.get("color") or _ts_ht.color
        icon_color = tk_icon_ev.get("color") or _is_ei.color
        ht_max_size = tk_ht.get("size") or tk_en.get("size")
        icon_size = ht_max_size
        icon_baseline_y = y1 - 0.3 * (day_num_size - icon_size)

        # One icon per country: a day carrying two holidays from the same
        # country draws its flag once, beside every other country's.
        drawn_icons: set[str] = set()
        for _name, icon_name in holidays:
            if icon_name and icon_name in drawn_icons:
                continue
            drawn_icons.add(icon_name)
            if next_x + icon_size > available_right:
                break  # ran out of room
            with self._holiday_scope(_name):
                self._draw_icon_svg(
                    icon_name,
                    next_x,
                    icon_baseline_y,
                    icon_size,
                    color=icon_color,
                    css_class="ec-event-icon",
                    details_role="holiday",
                )
            next_x += icon_size + icon_gap

        # 4. Holiday names.
        names = self._holiday_names(holidays)
        if not names:
            return

        font_path = get_font_path(ht_font)
        title_width_budget = max(available_right - next_x, 0.0)
        band_top = Y + day_num_size * 0.1
        band_bottom = dbc["Event_Text"][1]  # top of the first event row
        if len(names) == 1:
            lines = names
            fontsize = shrinktext(names[0], title_width_budget, font_path, ht_max_size)
        else:
            lines, fontsize = self._fit_holiday_names(
                names, title_width_budget, band_bottom - band_top, font_path, ht_max_size
            )

        # Centered on the day number, moved down if that would leave the box.
        line_height = fontsize * _HOLIDAY_LINE_HEIGHT
        first_baseline = y1 - 0.3 * (day_num_size - fontsize) - line_height * (len(lines) - 1) / 2
        if len(lines) > 1:
            first_baseline = max(first_baseline, band_top + fontsize * 0.9)
        for index, line in enumerate(lines):
            self._draw_text(
                next_x,
                first_baseline + index * line_height,
                line,
                ht_font,
                fontsize,
                fill=ht_color,
                fill_opacity=self._tk_opacity("text:holiday_title", _ts_ht),
                anchor="start",
                max_width=title_width_budget or None,
                css_class="ec-holiday-title",
            )

    def _draw_day_box(
        self,
        config: CalendarConfig,
        oneday: arrow.Arrow,
        X: float,
        Y: float,
        W: float,
        H: float,
        daytitle: str | bool,
        dayicon: str,
        shadespecialday: str | bool,
        style_result: StyleResult | None = None,
    ):
        """
        Create day box rectangle and place day number, fiscal labels,
        week numbers, and special day titles.

        Args:
            config: Calendar configuration
            oneday: Date as arrow object
            X, Y, W, H: Box coordinates
            daytitle: Holiday title or False
            dayicon: Holiday icon
            shadespecialday: Whether to shade as special day
            style_result: Accumulated style overrides from matched style_rules
        """
        self._ensure_tokens(config)
        dbc = self._day_box_coords(config, X, Y, W, H)
        oneday_str = oneday.format("YYYYMMDD")
        month = oneday.format("MM")
        x1, y1 = dbc["Number"]

        # Background fill (style_result overrides holiday/fiscal defaults)
        fill_color, fill_opacity = self._resolve_day_box_fill(config, oneday_str, month, shadespecialday)
        if style_trace.enabled():
            _why = (
                "federal holiday color"
                if shadespecialday == "government"
                else "company holiday color"
                if shadespecialday
                else "fiscal period color"
                if config.theme_v3.fiscal.use_period_colors and config.fiscal_lookup
                else f"month {month} color"
            )
            style_trace.emit(
                f"day {oneday_str}", "BASE", f"fill={fill_color} opacity={fill_opacity} (theme default: {_why})"
            )
        if style_result is not None and style_result.fill_color is not None:
            fill_color = style_result.fill_color
        if style_result is not None and style_result.fill_opacity is not None:
            fill_opacity = style_result.fill_opacity
        if style_trace.enabled():
            style_trace.emit(f"day {oneday_str}", "DRAWN", f"fill={fill_color} opacity={fill_opacity}")
        tk_cell = self._tk("box:cell")
        _cell_style = config.get_box_style("ec-cell")
        self._draw_rect(
            X,
            Y,
            W,
            H,
            fill=fill_color,
            stroke=tk_cell.get("stroke") or _cell_style.stroke,
            fill_opacity=fill_opacity,
            stroke_opacity=(
                tk_cell.get("stroke_opacity")
                if tk_cell.get("stroke_opacity") is not None
                else _cell_style.stroke_opacity
            ),
            stroke_width=(
                tk_cell.get("stroke_width") if tk_cell.get("stroke_width") is not None else _cell_style.stroke_width
            ),
            rx=5,
            stroke_dasharray=(tk_cell.get("dasharray") or _cell_style.stroke_dasharray or None),
            css_class="ec-cell",
        )

        # SVG pattern decoration from style_rules
        hash_color_default = config.theme_v3.palettes.hash_lines
        if style_trace.enabled():
            if style_result is not None and style_result.pattern:
                _traced = f"{style_result.pattern!r} from style rule"
            elif config.theme_v3.weekly.day_box.hash_pattern:
                _traced = f"{config.theme_v3.weekly.day_box.hash_pattern!r} from theme day_box.hash_pattern"
            else:
                _traced = "none (no style rule or theme pattern)"
            style_trace.emit(f"day {oneday_str}", "PATTERN", _traced)
        if style_result is not None and style_result.pattern:
            _color = style_result.pattern_color or hash_color_default
            if self._draw_svg_pattern(config, X, Y, W, H, style_result.pattern, _color, style_result.pattern_opacity):
                self._note_day_pattern(
                    style_result.pattern, _color, oneday_str, style_result.pattern_source or "style rule"
                )
        elif config.theme_v3.weekly.day_box.hash_pattern:
            _name = config.theme_v3.weekly.day_box.hash_pattern
            if self._draw_svg_pattern(config, X, Y, W, H, _name, hash_color_default, None):
                self._note_day_pattern(_name, hash_color_default, oneday_str, "theme day-box pattern")

        # Day number with optional month indicator
        _ts_dn = config.get_text_style("ec-day-number")
        tk_dn = self._tk("text:day_number")
        dn_font = tk_dn.get("font") or _ts_dn.font
        dn_size = tk_dn.get("size")
        dn_color = tk_dn.get("color") or _ts_dn.color
        boxdate = self._build_day_number_label(config, oneday, oneday_str)
        self._draw_text(
            x1,
            y1,
            boxdate,
            dn_font,
            dn_size,
            fill=dn_color,
            fill_opacity=self._tk_opacity("text:day_number", _ts_dn),
            anchor="end",
            css_class="ec-day-number",
        )

        # Fiscal period label, week number, overflow icon, and holiday
        # markings are all drawn later by ``_draw_day_top_row_extras`` once
        # event placement has determined which days overflowed.

    # =========================================================================
    # SVG pattern decoration
    # =========================================================================
    # Pattern string helpers and _ensure_svg_pattern_def() live in
    # renderers/svg_patterns.py and BaseSVGRenderer respectively.

    def _draw_svg_pattern(
        self,
        config: CalendarConfig,
        x: float,
        y: float,
        w: float,
        h: float,
        pattern_name: str,
        color: str | None,
        opacity: float | None = None,
    ) -> bool:
        """
        Draw an SVG pattern tile over the body of the day box, leaving the
        top row (day number + holiday name area) clear for readability.

        The pattern is tiled using patternUnits="userSpaceOnUse" so tile
        sizes are in document coordinates.  Opacity defaults to
        config.hash_pattern_opacity but can be overridden per-decoration.
        Returns whether anything was drawn.
        """
        pat_id = self._ensure_svg_pattern_def(pattern_name, color, config)
        if not pat_id:
            logger.warning("SVG pattern '%s' not found in database", pattern_name)
            return False

        # Reserve the top row (day number + holiday name) from pattern coverage.
        # In SVG coordinates Y increases downward and y is the top edge of the
        # day box, so we shift the pattern rect down by top_clearance and
        # shrink its height to match.
        top_clearance = (self._tk("text:day_number").get("size")) * 1.2
        pattern_h = max(0.0, h - top_clearance)

        if pattern_h <= 0:
            return False

        effective_opacity = opacity if opacity is not None else config.theme_v3.weekly.day_box.hash_pattern_opacity
        self._draw_rect(
            x,
            y + top_clearance,
            w,
            pattern_h,
            fill=f"url(#{pat_id})",
            fill_opacity=effective_opacity,
            stroke="none",
            rx=5,
            css_class="ec-pattern-fill",
        )
        return True

    def _place_event_text(
        self,
        config: CalendarConfig,
        myText: str,
        X: float,
        Y: float,
        Width: float,
        Height: float,
        iconx: float,
        icony: float,
        t: Event,
    ):
        """
        Draw event text in specific group color or default color.

        Args:
            config: Calendar configuration
            myText: Text to display
            X, Y, Width, Height: Text area coordinates
            iconx, icony: Icon position
            t: Event object
        """
        _ts_en = config.get_text_style("ec-event-name")
        _is_ei = config.get_icon_style("ec-event-icon")
        tk_en = self._tk("text:event_name")
        tk_icon_ev = self._tk("icon:event")
        en_font = tk_en.get("font") or _ts_en.font
        en_size_default = tk_en.get("size")
        textcolor = tk_en.get("color") or _ts_en.color
        iconcolor = tk_icon_ev.get("color") or _is_ei.color

        # A style rule's fill is the event's color here as in every other
        # view: the name and icon take it.  A text/icon override in the
        # same rules is more specific and still wins below.
        ev_style = StyleEngine(_weekly_style_rules(config)).evaluate_event(t)
        if ev_style.fill_color:
            textcolor = ev_style.fill_color
            iconcolor = textcolor
            note = self._details_note(t)
            if note is not None:
                note.assigned_color = textcolor
                note.color_source = "style rule"
            self._note_color(textcolor, ev_style.fill_source or "style rule", "style rule")

        name_font, name_size, name_color, _ = ev_style.text_override(
            "event_name",
            font=en_font,
            font_size=en_size_default,
            color=textcolor,
        )
        icon_to_draw = ev_style.icon if ev_style.icon is not None else t.icon
        icon_color = ev_style.icon_color or iconcolor

        status_opacity = _status_opacity(getattr(t, "status", None))

        if not icon_to_draw:
            self._draw_text(
                iconx,
                icony,
                str(myText),
                name_font,
                name_size,
                fill=name_color,
                fill_opacity=status_opacity,
                max_width=Width,
                css_class="ec-event-name",
            )
        else:
            self._draw_text(
                X,
                icony,
                str(myText),
                name_font,
                name_size,
                fill=name_color,
                fill_opacity=status_opacity,
                max_width=(Width - (en_size_default * 1.5)),
                css_class="ec-event-name",
            )

            ev_icon_size = _is_ei.size if _is_ei.size is not None else _event_icon_size(config)
            self._draw_icon_svg(
                icon_to_draw,
                iconx,
                icony,
                ev_icon_size,
                color=icon_color,
                fallback_name=config.theme_v3.icons.missing.name,
                fallback_size=config.theme_v3.icons.missing.size,
                fallback_color=config.theme_v3.icons.missing.color,
                css_class="ec-event-icon",
                box_token=("box:milestone" if getattr(t, "milestone", False) else "box:event"),
                box_ctx=self._event_ctx(t),
                opacity=status_opacity,
            )

    def _process_overflow(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        t: Event,
        daykey: str,
    ):
        """
        Record a day that needs an overflow indicator.

        The actual icon is drawn later by ``_draw_day_top_row_extras`` so it
        can be laid out alongside the week-number label and any holiday
        markings without overwriting them.

        ``coordinates`` and ``t`` are retained in the signature for
        compatibility with existing call sites and tests.
        """
        self._overflow_daykeys.add(daykey)

    def _place_event_and_notes(
        self,
        config: CalendarConfig,
        row_coords: dict,
        t: Event,
        daykey: str,
    ) -> tuple[dict, bool]:
        """
        Place event text and notes on calendar.

        Notes take the row under the name.  Without two free rows together
        the event falls back to the first free row and leaves them off.

        Args:
            config: Calendar configuration
            row_coords: Row coordinate tracking dict
            t: Event object
            daykey: Date key

        Returns:
            Tuple of (updated row_coords, had_overflow)
        """
        has_notes = bool(t.notes and str(t.notes).strip())
        wants_notes = has_notes and shows_event_notes(config, "weekly")
        slot_ids = self._free_slots([daykey], row_coords, 2) if wants_notes else None
        if slot_ids is None:
            slot_ids = self._free_slots([daykey], row_coords, 1)
        if slot_ids is None:
            self._process_overflow(config, config.CalendarCoord, t, daykey)
            return row_coords, True

        (_X, _Y, Width, Height, textx, texty, iconx, icony, _used) = row_coords[daykey][slot_ids[0]]
        self._place_event_text(config, t.task_name, textx, texty, Width, Height, iconx, icony, t)

        if len(slot_ids) == 2:
            self._place_event_notes(config, row_coords[daykey][slot_ids[1]], t)
        elif wants_notes:
            record_bar_notices(self, t, [(KIND_ROW_FALLBACK, "no height for two rows; notes left off")])

        return self._mark_rows_used([daykey], row_coords, slot_ids), False

    def _place_event_notes(self, config: CalendarConfig, row: tuple, t: Event) -> None:
        """Draw *t*'s notes in the day box *row* under its name."""
        (_X, _Y, nWidth, _Height, ntextx, _ntexty, niconx, nicony, _used) = row
        # Start at the same X as the event name: after the icon column when an
        # icon is shown, or at the icon-column left edge when there is none.
        notes_x = ntextx if t.icon else niconx
        notes_max_w = nWidth - (ntextx - niconx) if t.icon else nWidth
        _ts_notes = config.get_text_style("ec-event-notes")
        tk_notes = self._tk("text:event_notes")
        _ev_style = StyleEngine(_weekly_style_rules(config)).evaluate_event(t)
        n_font, n_size, n_color, n_opacity = _ev_style.text_override(
            "event_notes",
            font=tk_notes.get("font") or _ts_notes.font,
            font_size=tk_notes.get("size") or _ts_notes.size,
            color=tk_notes.get("color") or _ts_notes.color,
            opacity=self._tk_opacity("text:event_notes", _ts_notes),
        )
        self._draw_text(
            notes_x,
            nicony,
            str(t.notes),
            n_font,
            n_size,
            fill=n_color,
            fill_opacity=n_opacity,
            max_width=notes_max_w,
            css_class="ec-event-notes",
        )

    def _mark_rows_used(
        self,
        days_to_print: list,
        rowcoords: dict,
        rowids: list,
    ) -> dict:
        """
        Update rowcoords showing the rows have been used.

        Args:
            days_to_print: List of date keys
            rowcoords: Row coordinate tracking dict
            rowids: List of row IDs to mark

        Returns:
            Updated rowcoords
        """
        for daykey in days_to_print:
            for rownumber in rowids:
                X, Y, Width, Height, textx, texty, iconx, icony, _boolean = rowcoords[daykey][rownumber]
                rowcoords[daykey][rownumber] = (
                    X,
                    Y,
                    Width,
                    Height,
                    textx,
                    texty,
                    iconx,
                    icony,
                    True,
                )
        return rowcoords

    def _place_duration_rect(
        self,
        config: CalendarConfig,
        t: Event,
        days: list,
        rowcoords: dict,
        slot_ids: list,
        *,
        rows: int,
        calendar_days: list,
        rule: StyleResult,
        appearance: BarAppearance,
    ) -> None:
        """Draw *t* as a standard duration bar in each week it reaches.

        Args:
            config: Calendar configuration
            t: Event object
            days: The visible days the activity covers
            rowcoords: Row coordinate tracking dict
            slot_ids: The day box rows the bar occupies, top first
            rows: Rows of text on the bar
            calendar_days: Every day the calendar shows; an activity gets a
                continuation arrow only for running past these
            rule: What the style rules say about the activity
            appearance: The bar's look
        """
        days = sorted(days)
        top_slot, slots = min(slot_ids), len(slot_ids)

        # One piece per week: the day boxes sharing a top edge, joined up.
        pieces: list[list[float]] = []
        for day in days:
            x, y, width = rowcoords[day][top_slot][:3]
            if pieces and pieces[-1][1] == y:
                pieces[-1][2] += width
            else:
                pieces.append([x, y, width])

        slot_h = rowcoords[days[0]][top_slot][3]
        height = min(bar_height(rows, appearance.style), slots * slot_h)

        continues_before = str(t.start)[:8] < min(calendar_days)
        continues_after = str(t.end)[:8] > max(calendar_days)

        fill = str(appearance.box["fill"])
        note = self._details_note(t)
        if note is not None:
            note.assigned_color = fill
            note.color_source = "style rule" if rule.fill_color else "theme"
            note.continues_before = note.continues_before or continues_before
            note.continues_after = note.continues_after or continues_after
        self._note_color(
            fill,
            "Style rule" if rule.fill_color else "Duration bar",
            (note.color_source if note else None) or "theme",
        )
        self._note_mark("bar", fill)
        if continues_before or continues_after:
            self._note_drawn(t, DRAWN_PARTIAL)

        requested = bar_rows(config, "weekly")
        notices: dict[tuple[str, str], int] = {}
        for index, (x, y, width) in enumerate(pieces):
            # Every piece is offered the same content; each fits what it can.
            content = bar_content(
                config,
                t,
                continues_before=continues_before and index == 0,
                continues_after=continues_after and index == len(pieces) - 1,
                icon=rule.icon if rule.icon is not None else t.icon,
                number_icon=t.number_icon,
            )
            plan = plan_bar(config, content, appearance, width, rows)
            top = y + (slots * slot_h - height) / 2.0
            draw_duration_bar(self, config, plan, appearance, x, top, width, height, event=t)

            found = bar_exceptions(plan, content, requested)
            repeated = repeated_number(plan, content, getattr(self, "_number_counts", {}))
            for notice in [*found, repeated] if repeated else found:
                notices[notice] = notices.get(notice, 0) + 1

        # One entry per shortfall, saying how many of the weekly pieces have it.
        record_bar_notices(
            self,
            t,
            [
                (kind, detail if len(pieces) == 1 else f"{detail} ({count} of {len(pieces)} weekly pieces)")
                for (kind, detail), count in notices.items()
            ],
        )

    @staticmethod
    def _slots_for(rows: int, style: BarStyle, slot_h: float) -> int:
        """Day box rows a bar of *rows* text rows takes.

        One each, for as long as the bar's text fits in them; a style rule
        that enlarges the text past that takes as many as it needs.
        """
        text_h = sum(row_sizes(rows, style))
        return max(rows, math.ceil(text_h / slot_h - 1e-6))

    @staticmethod
    def _free_slots(days: list, rowcoords: dict, slots: int) -> list[int] | None:
        """The highest run of *slots* day box rows free on every one of *days*."""
        if not days:
            return None
        count = min(len(rowcoords[day]) for day in days)
        for first in range(count - slots + 1):
            wanted = range(first, first + slots)
            if not any(rowcoords[day][row][-1] for day in days for row in wanted):
                return list(wanted)
        return None

    def _duration_fill(self, config: CalendarConfig, event: Event) -> str:
        """The bar's colour when no style rule gives one."""
        groups: dict[str, str] = getattr(self, "_bar_group_colors", {})
        if not groups:
            return config.theme_v3.boxes.duration.fill
        return event.color or groups.get((event.resource_group or "").strip(), config.theme_v3.boxes.duration.fill)

    def _place_duration(
        self,
        config: CalendarConfig,
        days_to_print: list,
        rowcoords: dict,
        t: Event,
        daykey: str | None,
    ) -> tuple[dict, bool]:
        """
        Place multi-day duration on calendar.

        The activity takes the theme's rows when that many day box rows are
        free together on all its days, and one row otherwise; the choice
        holds for all its weeks.

        Args:
            config: Calendar configuration
            days_to_print: List of all calendar days
            rowcoords: Row coordinate tracking dict
            t: Event object
            daykey: Starting date key

        Returns:
            Tuple of (updated rowcoords, had_overflow)
        """
        start, end = str(t.start)[:8], str(t.end)[:8]
        duration_dates = sorted(day for day in days_to_print if start <= day <= end)
        if not duration_dates:
            return rowcoords, False

        rule = StyleEngine(_weekly_style_rules(config)).evaluate_event(t)
        appearance = dimmed(
            bar_appearance(config, rule, self._duration_fill(config, t)),
            _status_opacity(getattr(t, "status", None)),
        )
        radius = config.theme_v3.weekly.bar_corner_radius
        if radius is not None:
            appearance = replace(appearance, box={**appearance.box, "rx": radius})

        requested = bar_rows(config, "weekly")
        for rows in (2, 1) if requested == 2 else (1,):
            first_day = rowcoords[duration_dates[0]]
            if not first_day:
                break
            slots = self._slots_for(rows, appearance.style, first_day[0][3])
            slot_ids = self._free_slots(duration_dates, rowcoords, slots)
            if slot_ids is None:
                continue
            self._place_duration_rect(
                config,
                t,
                duration_dates,
                rowcoords,
                slot_ids,
                rows=rows,
                calendar_days=days_to_print,
                rule=rule,
                appearance=appearance,
            )
            return self._mark_rows_used(duration_dates, rowcoords, slot_ids), False

        logger.debug(f"Row not found for duration: {t.task_name}")
        # Use first visible calendar date, not t.datekey which may be a
        # hidden weekend when weekend_style == 0.
        self._process_overflow(config, config.CalendarCoord, t, duration_dates[0])
        return rowcoords, True
