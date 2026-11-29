"""Drawing the standard duration bar (docs/DURATION_BAR_SPEC.md).

:mod:`shared.duration_bar` decides what a bar shows and where.  This module
connects that to the theme and to an SVG renderer: the sizes and inks a
theme gives a bar, the drawing of a fitted plan in either orientation, and
what the run's details document is told the bar could not show.

A view draws a bar in four steps::

    appearance = bar_appearance(config, style_result, fill)
    content = bar_content(config, event, continues_before=..., continues_after=...)
    plan = plan_bar(config, content, appearance, length, rows, orientation=orientation)
    draw_duration_bar(renderer, config, plan, appearance, x, y, w, h, event=event)

Rows come from :func:`bar_rows` (what the theme asks for) and
:func:`shared.duration_bar.rows_for_height` (what the view has room for).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import arrow

from config.config import get_font_path, resolve_continuation_icon
from config.role_styles import role_text
from config.theme_schema import AUTO_COLOR
from renderers.details_record import (
    KIND_BAR_NO_FIT,
    KIND_CONTENT_DROPPED,
    KIND_DATE_OMITTED,
    KIND_ICON_OVERHANG,
    KIND_NAME_TRUNCATED,
    KIND_NOTES_TRUNCATED,
    KIND_NUMBER_REPEATED,
    KIND_NUMBER_SUBSTITUTED,
    KIND_ROW_FALLBACK,
)
from renderers.text_utils import string_width, text_center_baseline
from shared.color_utils import color_to_rgb, contrast_ratio
from shared.date_utils import format_arrow_date
from shared.duration_bar import (
    BarContent,
    BarPlan,
    BarStyle,
    Measure,
    Zone,
    ZonePlacement,
    ZoneWidths,
    compact_date_format,
    fit_bar,
    row_sizes,
)
from shared.rule_engine import StyleResult

if TYPE_CHECKING:
    from config.config import CalendarConfig
    from renderers.svg_base import BaseSVGRenderer
    from shared.data_models import Event
    from shared.orientation import Orientation

_ARROWS = (Zone.ARROW_BEFORE, Zone.ARROW_AFTER)

#: Least contrast an arrow or icon keeps against its bar before its colour is swapped (WCAG's floor for graphics).
_MIN_MARK_CONTRAST = 3.0

#: For each text zone: the theme text role, the style-rule key and the CSS class.
_TEXT_ZONES: dict[Zone, tuple[str, str, str]] = {
    Zone.NAME: ("event_name", "duration_name", "ec-event-name"),
    Zone.NOTES: ("event_notes", "duration_notes", "ec-event-notes"),
    Zone.START_DATE: ("duration_date", "duration_start_date", "ec-duration-date"),
    Zone.END_DATE: ("duration_date", "duration_end_date", "ec-duration-date"),
    Zone.WBS: ("duration_wbs", "duration_wbs", "ec-duration-wbs"),
}

#: How a dropped zone is named in the details document.
_ZONE_NAMES: dict[Zone, str] = {
    Zone.NAME: "name",
    Zone.NOTES: "notes",
    Zone.WBS: "WBS",
    Zone.ICON: "icon",
    Zone.START_DATE: "start date",
    Zone.END_DATE: "end date",
    Zone.ARROW_BEFORE: "began-earlier arrow",
    Zone.ARROW_AFTER: "continues arrow",
}


# ── What the theme says ───────────────────────────────────────────────────


@dataclass(frozen=True)
class Ink:
    font: str
    size: float
    color: str
    opacity: float
    css_class: str


@dataclass(frozen=True)
class BarAppearance:
    """How one bar looks: its box, the ink of each text zone and its marks."""

    #: Keyword arguments for the bar's rectangle.
    box: Mapping[str, Any]
    inks: Mapping[Zone, Ink]
    icon_color: str
    arrow_color: str
    style: BarStyle
    #: Opacity of the arrows and icon; the box and inks carry their own.
    mark_opacity: float = 1.0


def dimmed(appearance: BarAppearance, factor: float) -> BarAppearance:
    """*appearance* with the whole bar faded by *factor*, as for an activity that is not active."""
    if factor >= 1.0:
        return appearance
    box = dict(appearance.box)
    for key in ("fill_opacity", "stroke_opacity"):
        box[key] = box[key] * factor
    return dataclasses.replace(
        appearance,
        box=box,
        inks={zone: dataclasses.replace(ink, opacity=ink.opacity * factor) for zone, ink in appearance.inks.items()},
        mark_opacity=appearance.mark_opacity * factor,
    )


def bar_rows(config: CalendarConfig, view: str) -> int:
    """Rows the theme asks of *view* (a view block's name): its own ``bar_rows``, else the shared one."""
    own = getattr(config.theme_v3, view).bar_rows
    return int(own if own is not None else config.theme_v3.durations.bar_rows)


def shows_event_notes(config: CalendarConfig, view: str) -> bool:
    """Whether *view* shows notes with its single-day events: it does with two rows."""
    return bar_rows(config, view) == 2


def zone_widths(config: CalendarConfig) -> ZoneWidths:
    return ZoneWidths(**dataclasses.asdict(config.theme_v3.durations.zone_widths))


def _on_white(fill: str, opacity: float) -> str:
    """The colour a translucent *fill* shows as on a white page; *fill* itself when unknown."""
    rgb = color_to_rgb(fill)
    if rgb is None:
        return fill
    return "#" + "".join(f"{round(channel * opacity + 255 * (1.0 - opacity)):02x}" for channel in rgb)


def _readable_on(surface: str) -> str:
    """Black or white, whichever contrasts more with *surface*; black when it is unknown."""
    black, white = contrast_ratio("black", surface), contrast_ratio("white", surface)
    return "white" if black is not None and white is not None and white > black else "black"


def _visible_mark(color: str, surface: str) -> str:
    """*color*, or black or white when it would be hard to see on *surface*."""
    ratio = contrast_ratio(color, surface)
    return color if ratio is None or ratio >= _MIN_MARK_CONTRAST else _readable_on(surface)


def bar_appearance(config: CalendarConfig, rule: StyleResult | None, fill: str) -> BarAppearance:
    """The look of one bar.

    Args:
        config: The run's configuration.
        rule: What the theme's style rules say about this event.
        fill: The bar's colour when no style rule gives one (the view's own
            fallback: group, WBS or palette colour).

    Each text zone takes its font, size, colour and opacity from its text
    role.  ``durations.name_color`` and ``durations.dates.color`` override the
    role's colour for the name and the dates, and a style rule overrides both.
    Wherever the colour comes from, ``auto`` is black or white, whichever
    reads better on this bar.
    """
    rule = rule or StyleResult()
    theme = config.theme_v3
    role = theme.boxes.duration
    box = rule.rect_overrides(
        fill=fill,
        fill_opacity=role.fill_opacity,
        stroke=role.stroke,
        stroke_width=role.stroke_width,
        stroke_opacity=role.stroke_opacity,
        stroke_dasharray=role.stroke_dasharray or theme.durations.stroke_dasharray,
    )
    box["rx"] = role.corner_radius
    surface = _on_white(box["fill"], box["fill_opacity"])

    durations = theme.durations
    over_role = {
        Zone.NAME: durations.name_color,
        Zone.START_DATE: durations.dates.color,
        Zone.END_DATE: durations.dates.color,
    }
    inks = {}
    for zone, (role_name, rule_key, css_class) in _TEXT_ZONES.items():
        text = role_text(config, role_name)
        size = text.size
        if zone in (Zone.START_DATE, Zone.END_DATE) and durations.dates.font_size is not None:
            size = durations.dates.font_size
        font, size, color, opacity = rule.text_override(
            rule_key,
            font=text.font,
            font_size=size,
            # The role's own colour, still ``auto`` if that is what it says.
            color=over_role.get(zone) or getattr(theme.text, role_name).color,
            opacity=text.opacity,
        )
        if color == AUTO_COLOR:
            color = _readable_on(surface)
        inks[zone] = Ink(str(font), float(size or text.size), str(color), float(opacity or 0.0), css_class)

    icon_size = theme.icons.duration.size
    style = BarStyle(
        name_size=inks[Zone.NAME].size,
        notes_size=inks[Zone.NOTES].size,
        date_size=max(inks[Zone.START_DATE].size, inks[Zone.END_DATE].size),
        wbs_size=inks[Zone.WBS].size,
        arrow_size=float(theme.continuation.icon_height),
        icon_size=float(icon_size if icon_size is not None else durations.icon_size),
    )
    return BarAppearance(
        box=box,
        inks=inks,
        # A style rule's icon colour is taken as given; a theme default must stay visible.
        icon_color=rule.icon_color or _visible_mark(theme.icons.duration.color, surface),
        arrow_color=_visible_mark(theme.continuation.icon_color or inks[Zone.NAME].color, surface),
        style=style,
    )


def bar_content(
    config: CalendarConfig,
    event: Event,
    *,
    continues_before: bool = False,
    continues_after: bool = False,
    icon: str | None = None,
    number_icon: str = "",
) -> BarContent:
    """What *event*'s bar has to show, with the theme's zone switches applied.

    Args:
        icon: The icon zone 3 shows; defaults to the event's own.
        number_icon: The duration's number icon, used where the bar has no
            room for its name.  It applies even with ``show_icons`` off.
        continues_before: The activity starts before this bar does and no
            earlier bar shows it (``continues_after`` likewise).
    """
    theme = config.theme_v3
    fmt = theme.durations.dates.format

    def dates(value: str, show: bool) -> tuple[str, str]:
        if not show or not value:
            return "", ""
        day = arrow.get(str(value)[:8], "YYYYMMDD")
        return format_arrow_date(day, fmt), format_arrow_date(day, compact_date_format(fmt))

    start, start_compact = dates(event.start, theme.durations.dates.show_start)
    end, end_compact = dates(event.end, theme.durations.dates.show_end)
    chosen = (event.icon if icon is None else icon) or ""
    arrows = theme.continuation.show
    return BarContent(
        name=event.task_name or "",
        notes=str(event.notes or ""),
        wbs=str(event.wbs or ""),
        start_date=start,
        end_date=end,
        start_date_compact=start_compact,
        end_date_compact=end_compact,
        icon=chosen if theme.durations.show_icons else "",
        number_icon=number_icon,
        continues_before=arrows and continues_before,
        continues_after=arrows and continues_after,
    )


# ── Fitting ───────────────────────────────────────────────────────────────


def _font_path(font: str) -> str:
    try:
        return get_font_path(font)
    except KeyError:
        return ""


def bar_measure(appearance: BarAppearance) -> Measure:
    """Natural text widths in each zone's own font and size."""

    def measure(text: str, zone: Zone) -> float:
        ink = appearance.inks[zone]
        path = _font_path(ink.font)
        # An unregistered font costs the measurement its accuracy, not the run.
        return string_width(text, path, ink.size) if path else len(text) * ink.size * 0.5

    return measure


def plan_bar(
    config: CalendarConfig,
    content: BarContent,
    appearance: BarAppearance,
    length: float,
    rows: int,
    *,
    orientation: Orientation | str = "horizontal",
) -> BarPlan:
    """Fit *content* to a bar *length* long; the plan keeps the orientation it was made for."""
    return fit_bar(
        content,
        length,
        rows,
        appearance.style,
        bar_measure(appearance),
        zone_widths(config),
        vertical=str(orientation).lower() == "vertical",
    )


# ── Drawing ───────────────────────────────────────────────────────────────


def _bands(rows: int, across: float, style: BarStyle) -> dict[str, tuple[float, float]]:
    """(offset, size) across the bar of each row name a placement may carry."""
    bands = {"both": (0.0, across)}
    if rows == 2:
        top_size, bottom_size = row_sizes(2, style)
        top = across * top_size / (top_size + bottom_size)
        bands["top"] = (0.0, top)
        bands["bottom"] = (top, across - top)
    return bands


def _ink_centre(placement: ZonePlacement, squeeze: float) -> float:
    """Where along the bar the middle of a zone's contents falls, given its alignment."""
    ink = placement.natural_width * squeeze
    lead = {"start": 0.0, "middle": (placement.width - ink) / 2.0, "end": placement.width - ink}[placement.align]
    return placement.offset + lead + ink / 2.0


def _transform(cx: float, cy: float, squeeze: float, *, turn: bool, vertical: bool) -> str | None:
    """Condense along the bar about ``(cx, cy)``, first turning the item to read bottom-to-top."""
    parts = []
    if turn:
        parts.append(f"rotate(-90 {cx:.4f} {cy:.4f})")
    if squeeze < 1.0:
        # A turned item's own x runs along a vertical bar; an unturned one is condensed along the page's y.
        sx, sy = (squeeze, 1.0) if turn or not vertical else (1.0, squeeze)
        parts.append(f"translate({cx:.4f} {cy:.4f}) scale({sx:.6f} {sy:.6f}) translate({-cx:.4f} {-cy:.4f})")
    return " ".join(parts) or None


def draw_duration_bar(
    renderer: BaseSVGRenderer,
    config: CalendarConfig,
    plan: BarPlan,
    appearance: BarAppearance,
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    event: Event | None = None,
) -> None:
    """Draw a bar's box and everything its plan places on it.

    The rectangle is in SVG coordinates, and the plan says which way the bar
    runs.  A horizontal bar starts at its left; its plan's length is *w*.  A
    vertical bar starts at its top, its length is *h*, its text reads
    bottom-to-top and its top row is on the left.
    """
    vertical = plan.vertical
    across = w if vertical else h
    renderer._draw_rect(x, y, w, h, css_class="ec-duration-bar", **appearance.box)
    bands = _bands(plan.rows, across, appearance.style)

    with renderer._event_scope(event):
        for placement in plan.zones:
            offset, size = bands[placement.row]
            along = _ink_centre(placement, plan.squeeze)
            middle = offset + size / 2.0
            cx, cy = (x + middle, y + along) if vertical else (x + along, y + middle)
            if placement.zone in _ARROWS:
                _draw_arrow(renderer, config, placement.zone, appearance, cx, cy, size, plan.squeeze, vertical)
            elif placement.zone is Zone.ICON:
                icon_size = min(appearance.style.icon_size, across)
                renderer._draw_icon_svg(
                    placement.value,
                    cx,
                    renderer._icon_baseline(cy, icon_size),
                    icon_size,
                    anchor="middle",
                    color=appearance.icon_color,
                    fallback_name=config.theme_v3.icons.missing.name,
                    fallback_color=appearance.icon_color,
                    transform=_transform(cx, cy, plan.squeeze, turn=vertical, vertical=vertical),
                    # No box:duration halo: the bar is that box, and a halo
                    # would spill past the width the plan gave the icon.
                    css_class="ec-duration-icon",
                    opacity=appearance.mark_opacity,
                )
            else:
                ink = appearance.inks[placement.zone]
                path = _font_path(ink.font)
                if not path:
                    continue
                renderer._draw_text(
                    cx,
                    text_center_baseline(cy, path, ink.size),
                    placement.value,
                    ink.font,
                    ink.size,
                    fill=ink.color,
                    fill_opacity=ink.opacity,
                    anchor="middle",
                    transform=_transform(cx, cy, plan.squeeze, turn=vertical, vertical=vertical),
                    css_class=ink.css_class,
                )


def _draw_arrow(
    renderer: BaseSVGRenderer,
    config: CalendarConfig,
    zone: Zone,
    appearance: BarAppearance,
    cx: float,
    cy: float,
    band: float,
    squeeze: float,
    vertical: bool,
) -> None:
    """A continuation arrow.  Its icon name already points the right way, so it is never turned."""
    continuation = config.theme_v3.continuation
    before = zone is Zone.ARROW_BEFORE
    configured = continuation.icon_before if before else continuation.icon_after
    fallback = ("arrow-up" if before else "arrow-down") if vertical else ("arrow-left" if before else "arrow-right")
    size = min(appearance.style.arrow_size, band)
    renderer._draw_icon_svg(
        resolve_continuation_icon(configured, "vertical" if vertical else "horizontal", fallback),
        cx,
        renderer._icon_baseline(cy, size),
        size,
        anchor="middle",
        color=appearance.arrow_color,
        transform=_transform(cx, cy, squeeze, turn=False, vertical=vertical),
        css_class="ec-duration-icon",
        details_role="continuation_before" if before else "continuation_after",
        opacity=appearance.mark_opacity,
    )


# ── What the details document is told ─────────────────────────────────────


def bar_exceptions(plan: BarPlan, content: BarContent, requested_rows: int) -> list[tuple[str, str]]:
    """``(kind, detail)`` for everything this bar could not show.

    Squeezing and unpadded dates are not reported.
    """

    def names(zones: set[Zone] | frozenset[Zone]) -> str:
        return ", ".join(_ZONE_NAMES[z] for z in Zone if z in zones)

    if not plan.zones and plan.dropped:
        return [(KIND_BAR_NO_FIT, f"nothing fits a bar {plan.length:.1f}pt long")]

    notices: list[tuple[str, str]] = []
    if requested_rows == 2 and plan.rows == 1 and content.notes.strip():
        notices.append((KIND_ROW_FALLBACK, "no height for two rows; notes left off"))
    if Zone.NAME in plan.truncated:
        notices.append((KIND_NAME_TRUNCATED, "shortened to fit its bar"))
    if Zone.NOTES in plan.truncated:
        notices.append((KIND_NOTES_TRUNCATED, "shortened to fit its bar"))
    dates = plan.dropped & {Zone.START_DATE, Zone.END_DATE}
    if dates:
        notices.append((KIND_DATE_OMITTED, f"{names(dates)} left off its bar"))
    others = plan.dropped - dates
    if plan.notes_yielded:
        notices.append((KIND_CONTENT_DROPPED, "notes left off to keep the name"))
        others -= {Zone.NOTES}
    if others:
        notices.append((KIND_CONTENT_DROPPED, f"{names(others)} left off its bar"))
    if plan.number_substituted:
        number = plan.zone(Zone.ICON)
        notices.append((KIND_NUMBER_SUBSTITUTED, f"{number.value if number else ''}: no room for the name"))
    if plan.overhang > 0:
        notices.append((KIND_ICON_OVERHANG, f"icon reaches {plan.overhang:.1f}pt past each end of its bar"))
    return notices


def record_bar_notices(renderer: BaseSVGRenderer, event: Event, notices: list[tuple[str, str]]) -> None:
    """Report what *event*'s bar could not show to the run details."""
    record = renderer._details
    if record is None:
        return
    for kind, detail in notices:
        record.add_exception(kind, event.task_name or "", str(event.start)[:8], detail=detail, event=event)


def repeated_number(plan: BarPlan, content: BarContent, numbers: Mapping[str, int]) -> tuple[str, str] | None:
    """A notice when *plan* identifies its bar only by a number several durations carry.

    *numbers* counts the durations carrying each number icon.
    """
    icon = plan.zone(Zone.ICON)
    if icon is None or icon.value != content.number_icon or Zone.NAME not in plan.dropped:
        return None
    count = numbers.get(content.number_icon, 0)
    if count < 2:
        return None
    return KIND_NUMBER_REPEATED, f"{content.number_icon} is also on {count - 1} other duration(s)"
