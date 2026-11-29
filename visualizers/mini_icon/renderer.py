"""
SVG renderer for mini-icon calendar visualization.

Like MiniCalendarRenderer but replaces day-number text with icons drawn
from one of the six pre-defined icon sets (squares, darksquare, darkcircles,
circles, squircles, darksquircles).  Icons are loaded from the database icon
cache and scaled to fill each day cell.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from config import role_styles
from config.config import ICON_SETS
from config.styles import LineStyle
from renderers.svg_base import _is_none_color
from visualizers.mini.day_styles import DayStyle
from visualizers.mini.renderer import MiniCalendarRenderer, _first_set

if TYPE_CHECKING:
    from config.config import CalendarConfig


class MiniIconRenderer(MiniCalendarRenderer):
    """
    Mini calendar renderer that uses database icons for day numbers.

    Each day cell shows the icon for that day-of-month (1–31) instead of the
    numeric day number.  The icon is scaled to ~80 % of the cell height so it
    fills the cell visually.

    All other mini features (backgrounds, patterns, grid lines, milestone
    circles, duration bars, details page, etc.) are inherited unchanged.
    """

    DETAILS_VISUALIZER = "mini-icon"

    def _get_day_icon_name(self, day_num: int, config: CalendarConfig) -> str | None:
        """Return the icon name for *day_num* from the configured icon set."""
        icon_set_name = config.theme_v3.mini_calendar.icon_set
        icon_list = ICON_SETS.get(icon_set_name, ICON_SETS["squares"])
        if 1 <= day_num <= 31 and len(icon_list) >= 31:
            return icon_list[day_num - 1]
        return None

    def _draw_day_cell_background(
        self,
        config: CalendarConfig,
        x: float,
        y: float,
        w: float,
        h: float,
        style: DayStyle,
    ) -> None:
        """Draw the layers that belong *under* duration bars.

        Order (back to front): shade → SVG patterns → legacy hash → grid line.
        """

        style.trace_drawn(self._details_visualizer())

        # 1. Background shade
        if style.shade_color and not _is_none_color(style.shade_color):
            self._draw_rect(
                x,
                y,
                w,
                h,
                fill=style.shade_color,
                fill_opacity=style.shade_opacity,
            )

        # 2. SVG pattern decorations
        for dec in style.hash_decorations:
            self._draw_mini_svg_pattern(
                config,
                x,
                y,
                w,
                h,
                dec.pattern,
                dec.color,
                dec.opacity,
                daykey=style.daykey,
                source=dec.source,
            )

        # 3. Legacy hash pattern
        if style.hash_pattern > 0:
            self._draw_mini_hash_lines(config, x, y, w, h)

        # 4. Grid lines
        if config.theme_v3.mini_calendar.grid_lines:
            grid = self._grid_line_style(config)
            inset = grid.width / 2
            self._draw_rect(
                x + inset,
                y + inset,
                max(0.0, w - grid.width),
                max(0.0, h - grid.width),
                fill="none",
                stroke=grid.color,
                stroke_width=grid.width,
                stroke_opacity=grid.opacity,
                stroke_dasharray=grid.dasharray,
            )

    def _draw_day_cell_foreground(
        self,
        config: CalendarConfig,
        x: float,
        y: float,
        w: float,
        h: float,
        day_num: int,
        style: DayStyle,
    ) -> None:
        """Draw the layers that belong *over* duration bars.

        Order: milestone circle → day-number icon (with text fallback) →
        corner icons for the day's events, holidays and special days.
        """
        day_text = role_styles.token(config.theme_v3, "text:day_number", config.papersize)
        milestone_icon = role_styles.token(config.theme_v3, "icon:milestone", config.papersize)

        default_color = self._resolve_day_number_color(config, day_text)

        text_color = style.text_color or default_color
        cx = x + w / 2
        cy = y + h / 2

        # 5. Circle (milestone)
        if style.circled:
            radius = min(w, h) * 0.38
            self._draw_circle(
                cx,
                cy,
                radius,
                stroke=style.circle_color or LineStyle().color,
                fill=style.circle_fill or "none",
                stroke_width=float(_first_set(milestone_icon.get("stroke_width"), 1.0)),
                stroke_opacity=float(_first_set(milestone_icon.get("stroke_opacity"), 1.0)),
            )

        # 6. The day glyph. It is always drawn — an event's icon used to
        #    stand in for it, which left the cell saying nothing about which
        #    day it was; event icons now ring it in the corners (step 8).
        icon_name = self._get_day_icon_name(day_num, config)

        # Scale icon to fill most of the cell height.
        icon_size = min(w, h) * 0.80
        # baseline_y such that the icon is vertically centred in the cell.
        # _draw_icon_svg places the icon top at  baseline_y - size * 0.80,
        # so: top = cy - icon_size/2  →  baseline_y = cy + icon_size*0.5 - icon_size*0.80
        #                                             = cy - icon_size * 0.30
        # But the parent uses baseline_y = cy + icon_size * 0.30 which centres
        # fine in practice (accounts for descender space below visual cap).
        icon_baseline_y = cy + (icon_size * 0.30)

        drawn = self._draw_icon_svg(
            icon_name,
            cx,
            icon_baseline_y,
            icon_size,
            anchor="middle",
            color=text_color,
            fallback_name=config.theme_v3.icons.missing.name,
            fallback_size=config.theme_v3.icons.missing.size,
            fallback_color=text_color,
            details_role="day_number",
        )

        # Fallback: if the icon was not found in the DB, render the day number
        # as plain text so the calendar is still usable.
        if not drawn:
            display_text = self._format_day_number(day_num, config)
            font = (
                role_styles.role_text(config, "label_bold").font
                if style.bold
                else (day_text.get("font") or config.get_text_style("ec-day-number").font)
            )
            token_size = day_text.get("size")
            if token_size is None:
                token_size = config.theme_v3.text.day_number.size
            font_size = float(token_size)
            text_y = cy + (font_size / 3)
            self._draw_text(
                cx,
                text_y,
                display_text,
                font,
                font_size,
                fill=text_color,
                fill_opacity=style.text_opacity,
                anchor="middle",
            )

        # 8. Event / holiday / special-day icons in the cell's corners, over
        #    the day glyph. Inherited from MiniCalendarRenderer so both mini
        #    views ring a day the same way.
        self._draw_corner_icons(config, x, y, w, h, style, text_color)
