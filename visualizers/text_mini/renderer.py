"""
Text-based mini calendar renderer.

Produces a UTF-8 text file with compact monthly calendars and
an optional event list.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import arrow

from config.config import weekend_style_is_workweek, weekend_style_starts_sunday
from renderers.details_record import DetailsRecord, IconUse
from renderers.timescale import grid_period_labels
from shared.data_models import Event
from shared.date_utils import (
    get_months_in_range,
    get_week_number,
    visible_days,
)
from shared.date_utils import (
    index_events_by_day as _index_events_by_day,
)
from shared.glyphs import TextMiniGlyphSets, text_mini_glyph_sets
from shared.holiday_labels import format_holiday_label
from shared.item_order import sort_key_for_stable

if TYPE_CHECKING:
    from config.config import CalendarConfig
    from shared.db_access import CalendarDB


@dataclass
class DetailEntry:
    symbol: str
    date_text: str
    text: str
    category: str


#: Detail sections, in the order they appear under the calendars.  The key is
#: the DetailEntry.category tag; a section with no entries is skipped, so a
#: calendar with only holidays prints one subheading rather than five.
DETAIL_SECTIONS: tuple[tuple[str, str], ...] = (
    ("event", "Events"),
    ("milestone", "Milestones"),
    ("duration", "Durations"),
    ("holiday", "Holidays"),
    ("nonworkday", "Non-Working Days"),
)

DETAIL_HEADING = "Calendar Details"


class TextMiniCalendarRenderer:
    """Render the text-mini view to a UTF-8 text file."""

    #: The theme's glyph groups, loaded from the database at the start of a render.
    _glyphs: TextMiniGlyphSets

    def render(
        self,
        config: CalendarConfig,
        events: list[dict],
        db: CalendarDB,
    ) -> Path:
        # What the grid marks, for the run's details document and CSV: each
        # symbol is recorded as a text icon on the event or day it marks.
        self.details_record = DetailsRecord("text-mini", events)
        self.details_record.visible_daykeys = list(self._iter_daykeys(config))
        content = self._build_text(config, events, db)
        out_path = Path(config.outputfile)
        out_path.write_text(content, encoding="utf-8")
        return out_path

    # ---------------------------------------------------------------------
    # Text generation
    # ---------------------------------------------------------------------

    def _build_text(
        self,
        config: CalendarConfig,
        events: list[dict],
        db: CalendarDB,
    ) -> str:
        week_start_sunday = config.mini_week_start == 0 or (
            config.mini_week_start == -1 and weekend_style_starts_sunday(config.weekend_style)
        )
        cal = calendar.Calendar(firstweekday=6 if week_start_sunday else 0)

        months = get_months_in_range(config.adjustedstart, config.adjustedend)
        cols = config.mini_columns
        rows = config.mini_rows if config.mini_rows > 0 else (len(months) + cols - 1) // cols

        effective_events = events if config.includeevents else []
        events_by_day = self._index_events_by_day(effective_events)
        symbol_map, detail_entries = self._build_symbol_map(config, effective_events, events_by_day, db)

        lines: list[str] = []
        for row_idx in range(rows):
            row_months = months[row_idx * cols : (row_idx + 1) * cols]
            if not row_months:
                break
            lines.extend(
                self._render_month_row(
                    config,
                    cal,
                    row_months,
                    events_by_day,
                    symbol_map,
                    week_start_sunday,
                )
            )
            lines.append("")

        if detail_entries:
            lines.extend(self._render_details(detail_entries))

        return "\n".join(lines).rstrip() + "\n"

    def _render_month_row(
        self,
        config: CalendarConfig,
        cal: calendar.Calendar,
        months: list[tuple[int, int]],
        events_by_day: dict[str, list[dict]],
        symbol_map: dict[str, str],
        week_start_sunday: bool,
    ) -> list[str]:
        gap = " " * max(1, config.theme_v3.text_mini.month_gap)

        month_blocks: list[list[str]] = []
        max_rows = 0
        for year, month in months:
            block = self._render_single_month(config, cal, year, month, events_by_day, symbol_map, week_start_sunday)
            max_rows = max(max_rows, len(block))
            month_blocks.append(block)

        for block in month_blocks:
            while len(block) < max_rows:
                block.append(" " * len(block[0]))

        merged: list[str] = []
        for r in range(max_rows):
            merged.append(gap.join(block[r] for block in month_blocks))
        return merged

    def _render_single_month(
        self,
        config: CalendarConfig,
        cal: calendar.Calendar,
        year: int,
        month: int,
        events_by_day: dict[str, list[dict]],
        symbol_map: dict[str, str],
        week_start_sunday: bool,
    ) -> list[str]:
        cell_w = max(1, config.theme_v3.text_mini.cell_width)
        sep = " "

        month_name = arrow.Arrow(year, month, 1).format("MMMM")
        month_title = self._center_text(month_name, self._month_line_width(config))

        day_labels = (
            ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"]
            if week_start_sunday
            else ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
        )
        is_workweek = weekend_style_is_workweek(config.weekend_style)
        if is_workweek:
            day_labels = [label for label in day_labels if label not in ("Sa", "Su")]
        header = sep.join(label.rjust(cell_w) for label in day_labels)
        if config.mini_show_week_numbers:
            week_w = len(self._format_week_number(1, config))
            header = (" " * week_w) + " " + header

        lines = [month_title, header]

        month_dates = cal.monthdatescalendar(year, month)
        for week in month_dates:
            days = [d for d in week if d.weekday() < 5] if is_workweek else week
            if not any(d.month == month for d in days):
                continue  # only a hidden weekend of this month falls in the week
            row_cells = []
            for d in days:
                key = d.strftime("%Y%m%d")
                if d.month != month and not config.theme_v3.mini_calendar.show_adjacent:
                    row_cells.append(" " * cell_w)
                    continue
                symbol = symbol_map.get(key)
                if symbol:
                    row_cells.append(symbol.rjust(cell_w))
                else:
                    row_cells.append(self._format_day_number(d.day, config, cell_w))

            line = sep.join(row_cells)
            if config.mini_show_week_numbers:
                wn_value = get_week_number(
                    d=week[0],
                    mode=config.mini_week_number_mode,
                    anchor=self._week_anchor(config),
                )
                line = self._format_week_number(wn_value, config) + " " + line
            lines.append(line)

        return lines

    # ------------------------------------------------------------------
    # Symbols and details
    # ------------------------------------------------------------------

    def _build_symbol_map(
        self,
        config: CalendarConfig,
        events: list[dict],
        events_by_day: dict[str, list[dict]],
        db: CalendarDB,
    ) -> tuple[dict[str, str], list[DetailEntry]]:
        symbol_map: dict[str, str] = {}
        details: list[DetailEntry] = []

        # The theme's glyph groups, from the database.
        self._glyphs = text_mini_glyph_sets(config, db)

        # Assign symbols to events
        glyphs = self._glyphs
        milestone_symbols = self._cycle(glyphs.milestone)
        event_symbols = self._cycle(glyphs.event)
        duration_symbols = self._cycle(glyphs.duration)

        event_symbol_map: dict[int, str] = {}
        duration_entries: list[tuple[str, str, str]] = []

        # Symbols come off their cycles in item_placement_order, so the reader
        # meets the first symbol of each list on the highest-placed item it
        # applies to and the details list below reads in that same order.
        # Without this the cycles follow whatever order the query returned
        # rows in, which scatters the symbols across the grid.  (The holiday
        # and nonworkday cycles further down already walk _iter_daykeys(),
        # which is ascending by construction.)  Events arrive as raw dicts,
        # so each is paired with a normalized Event only to compute its sort
        # key; the original dicts are what the rest of this loop (and
        # event_symbol_map's id()-keying) needs to keep working with.
        paired = [(Event.from_dict(ev), ev) for ev in events]
        paired.sort(key=lambda pair: sort_key_for_stable(pair[0], config.theme_v3.events.item_placement_order))
        for _, event in paired:
            start = (event.get("Start") or "")[:8]
            end = (event.get("End") or event.get("Finish") or "")[:8]
            if not start:
                continue
            is_duration = end and end != start
            if event.get("Milestone"):
                symbol = next(milestone_symbols)
            elif is_duration:
                symbol = next(duration_symbols)
            else:
                symbol = next(event_symbols)
            event_symbol_map[id(event)] = symbol
            first = arrow.get(start, "YYYYMMDD").date()
            last = arrow.get(end, "YYYYMMDD").date() if is_duration else first
            self._note_symbol(
                event,
                symbol,
                "milestone" if event.get("Milestone") else "duration" if is_duration else "event",
                drawn=bool(visible_days(first, last, config.weekend_style)),
            )

            if is_duration:
                duration_entries.append((symbol, start, end))
            else:
                date_text = self._format_short_date(start)
                details.append(
                    DetailEntry(
                        symbol,
                        date_text,
                        event.get("Task_Name") or "",
                        "milestone" if event.get("Milestone") else "event",
                    )
                )

        # Apply event symbols to days
        for daykey, day_events in events_by_day.items():
            for event in day_events:
                symbol = event_symbol_map.get(id(event))
                if not symbol:
                    continue
                event_end = event.get("End") or event.get("Finish")
                if event.get("Milestone"):
                    self._set_symbol(symbol_map, daykey, symbol, 80)
                elif event_end and event_end[:8] != event.get("Start"):
                    # duration will be handled separately
                    pass
                else:
                    self._set_symbol(symbol_map, daykey, symbol, 50)

        # Duration markers and details
        for symbol, start, end in duration_entries:
            if start:
                self._set_symbol(symbol_map, start, symbol, 70)
            if end and end != start:
                self._set_symbol(symbol_map, end, symbol, 70)
            if start and end and end != start:
                s = arrow.get(start, "YYYYMMDD")
                e = arrow.get(end, "YYYYMMDD")
                for dt in arrow.Arrow.range("day", s.shift(days=1), e.shift(days=-1)):
                    self._set_symbol(
                        symbol_map,
                        dt.format("YYYYMMDD"),
                        glyphs.duration_fill,
                        60,
                    )
            details.append(
                DetailEntry(
                    symbol,
                    f"{self._format_short_date(start)} - {self._format_short_date(end)}",
                    self._duration_name_for(events, start, end),
                    "duration",
                )
            )

        # Holidays and special days
        holiday_symbols = self._cycle(glyphs.holiday)
        nonwork_symbols = self._cycle(glyphs.nonworkday)

        for daykey in self._iter_daykeys(config):
            holidays = db.get_holidays_for_date(daykey, config.country)
            if holidays:
                holiday = holidays[0]
                symbol = next(holiday_symbols)
                self._set_symbol(symbol_map, daykey, symbol, 100)
                self._note_day_symbol(holiday.get("displayname"), symbol, "holiday")
                details.append(
                    DetailEntry(
                        symbol,
                        self._format_short_date(daykey),
                        format_holiday_label(
                            holiday.get("displayname", "Holiday"),
                            holiday.get("country"),
                        ),
                        "holiday",
                    )
                )

            special_days = db.get_special_days_for_date(daykey)
            for sd in special_days:
                if sd.get("nonworkday"):
                    symbol = next(nonwork_symbols)
                    self._set_symbol(symbol_map, daykey, symbol, 90)
                    self._note_day_symbol(sd.get("name"), symbol, "nonworkday")
                    details.append(
                        DetailEntry(
                            symbol,
                            self._format_short_date(daykey),
                            sd.get("name", "Nonworkday"),
                            "nonworkday",
                        )
                    )

        # Fiscal period start indicators (lower priority than events/holidays)
        labels = grid_period_labels(config)
        if labels is not None:
            for day, label in labels.start.items():
                self._set_symbol(symbol_map, day.strftime("%Y%m%d"), label, 20)

        return symbol_map, details

    def _note_symbol(self, event: dict, symbol: str, role: str, drawn: bool) -> None:
        """Record *symbol* as the text icon marking *event*.

        ``drawn`` is False for an event wholly on a hidden weekend: it is
        listed under the calendars but has no cell in the grid.
        """
        record = getattr(self, "details_record", None)
        if record is None:
            return
        note = record.note_for(event)
        note.add_icon(IconUse(symbol, None, role))
        if drawn:
            note.mark_drawn()

    def _note_day_symbol(self, name: str | None, symbol: str, role: str) -> None:
        """Record *symbol* as the text icon marking the holiday *name*."""
        record = getattr(self, "details_record", None)
        if record is not None and name:
            record.record_icon(IconUse(symbol, None, role), str(name))

    def _duration_name_for(self, events: list[dict], start: str, end: str) -> str:
        for event in events:
            s = (event.get("Start") or "")[:8]
            e = (event.get("End") or event.get("Finish") or "")[:8]
            if s == start and e == end:
                return event.get("Task_Name") or ""
        return ""

    def _set_symbol(self, symbol_map: dict[str, str], daykey: str, symbol: str, priority: int):
        existing = symbol_map.get(daykey)
        if not existing:
            symbol_map[daykey] = symbol
            symbol_map[f"_prio_{daykey}"] = priority  # type: ignore
            return
        prev = int(symbol_map.get(f"_prio_{daykey}", 0))
        if priority >= prev:
            symbol_map[daykey] = symbol
            symbol_map[f"_prio_{daykey}"] = priority  # type: ignore

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _index_events_by_day(self, events: list[dict]) -> dict[str, list[dict]]:
        return _index_events_by_day(events)

    def _format_day_number(self, day: int, config: CalendarConfig, width: int) -> str:
        digits = self._glyphs.day_number_digits
        text = "".join(digits[int(d)] for d in str(day)) if digits else str(day)
        return text.rjust(width)

    def _format_week_number(self, wn: int, config: CalendarConfig) -> str:
        digits = self._glyphs.week_number_digits
        text = "".join(digits[int(d)] for d in str(max(0, wn))) if digits else str(max(0, wn))
        return text.rjust(2)

    def _format_short_date(self, yyyymmdd: str) -> str:
        """Format a daykey as zero-padded MM/DD so the detail dates align."""
        if not yyyymmdd or len(yyyymmdd) < 8:
            return ""
        m = int(yyyymmdd[4:6])
        d = int(yyyymmdd[6:8])
        return f"{m:02d}/{d:02d}"

    def _center_text(self, text: str, width: int) -> str:
        if len(text) >= width:
            return text
        pad = width - len(text)
        left = pad // 2
        right = pad - left
        return (" " * left) + text + (" " * right)

    def _month_line_width(self, config: CalendarConfig) -> int:
        cell_w = max(1, config.theme_v3.text_mini.cell_width)
        columns = 5 if weekend_style_is_workweek(config.weekend_style) else 7
        base = (cell_w * columns) + columns - 1
        if config.mini_show_week_numbers:
            base += 3
        return base

    def _render_details(self, details: list[DetailEntry]) -> list[str]:
        """Render the legend under the calendars, grouped by entry type.

        One "Calendar Details" heading, then a subheading per type in
        DETAIL_SECTIONS order.  Entries keep the order _build_symbol_map put
        them in, which is ascending by date within each section.
        """
        by_category: dict[str, list[DetailEntry]] = {}
        for entry in details:
            by_category.setdefault(entry.category, []).append(entry)

        lines = [DETAIL_HEADING, ""]
        for category, subheading in DETAIL_SECTIONS:
            entries = by_category.get(category)
            if not entries:
                continue
            lines.append(f"  {subheading}")
            for entry in entries:
                lines.append(f"    {entry.symbol} {entry.date_text} {entry.text}".rstrip())
            lines.append("")
        return lines

    def _iter_daykeys(self, config: CalendarConfig):
        if not config.adjustedstart or not config.adjustedend:
            return []
        s = arrow.get(config.adjustedstart, "YYYYMMDD")
        e = arrow.get(config.adjustedend, "YYYYMMDD")
        return [dt.format("YYYYMMDD") for dt in arrow.Arrow.range("day", s, e)]

    def _week_anchor(self, config: CalendarConfig):
        if config.mini_week_number_mode != "custom" or not config.mini_week1_start:
            return None
        try:
            return arrow.get(config.mini_week1_start, "YYYYMMDD").date()
        except Exception:
            return None

    def _cycle(self, items: list[str]):
        idx = 0
        while True:
            if not items:
                yield ""
            else:
                yield items[idx % len(items)]
                idx += 1
