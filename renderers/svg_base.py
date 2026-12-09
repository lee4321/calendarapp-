"""
Base SVG renderer with shared functionality.

Provides common SVG rendering operations used across all visualization types.
Uses drawsvg library for SVG generation.
"""

from __future__ import annotations

import logging
import os
import re
from abc import ABC, abstractmethod
from collections.abc import Generator, Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

import arrow
import drawsvg

from renderers.details_record import (
    DRAWN_YES,
    DetailsRecord,
    EventNote,
    IconUse,
    mark,
    role_for_class,
)
from renderers.glyph_cache import text_to_svg_group
from renderers.icon_export import icon_color_style, icon_viewbox, minify_svg_markup, strip_svg_wrapper
from renderers.svg_patterns import (
    DEFAULT_PATTERN_TARGET_SIZE,
    pattern_def_id,
    pattern_def_xml,
)
from renderers.text_utils import shrinktext, string_width

if TYPE_CHECKING:
    from config.config import CalendarConfig
    from shared.db_access import CalendarDB
    from visualizers.base import CoordinateDict, VisualizationResult


class TokenStyle(Protocol):
    """A resolved theme token: the merged style bag for one ``kind:name``.

    Values come straight from theme YAML, so reads are typed ``Any`` and each
    renderer applies its own fallback.  At runtime it is a plain ``dict``.
    """

    def get(self, key: str, default: Any = None, /) -> Any: ...
    def __contains__(self, key: object, /) -> bool: ...
    def __getitem__(self, key: str, /) -> Any: ...
    def __iter__(self) -> Iterator[str]: ...
    def __len__(self) -> int: ...
    def keys(self) -> Iterable[str]: ...


logger = logging.getLogger(__name__)

_NONE_COLORS = {"", "none", "transparent"}

#: Tokens whose style_rules ``fill`` is the event's own color, not an
#: icon background (see _maybe_draw_icon_halo).
_EVENT_COLOR_TOKENS = frozenset({"box:event", "box:duration"})

#: Share of its slot's width a band-cell icon may take when the slot is
#: narrower than the icon's own size (see _draw_cell_icons).  The rest is
#: clearance, so neighbouring icons never touch.
_CELL_ICON_FILL = 0.9


def _is_none_color(color: str | None) -> bool:
    """Return True if the color string means 'no color' (transparent/invisible)."""
    return color is None or str(color).strip().lower() in _NONE_COLORS


def _r(v: float, n: int = 2) -> float:
    """Round a numeric value for cleaner SVG output."""
    return round(v, n)


class BaseSVGRenderer(ABC):
    """
    Base class for SVG rendering with shared functionality.

    Provides common operations like drawing setup, font embedding,
    watermarks, and header/footer rendering.
    """

    # Unified-theme tokens this renderer pre-resolves once per render (see
    # _populate_tokens). Subclasses that read tokens declare both of these;
    # the defaults make _tk() return {} everywhere for renderers that don't.
    TOKEN_VISUALIZER: str | None = None
    TOKENS: tuple[str, ...] = ()

    def __init__(self):
        """Initialize the renderer."""
        self._drawing: drawsvg.Drawing | None = None
        self._page_height: float = 0
        self._page_width: float = 0
        self._content_bbox_svg: tuple[float, float, float, float] | None = None
        self._icon_svg_map: dict[str, str] = {}
        # SVG pattern decoration state. Renderers that support DB patterns
        # load the cache from CalendarDB.get_all_patterns() and reset the
        # registered-id set at the start of each page render.
        self._pattern_svg_cache: dict[str, str] = {}
        self._registered_pattern_ids: set[str] = set()
        # Per-render unified-theme token cache, populated at the top of
        # _render_content.  Maps "<kind>:<name>" → merged style dict.
        self._tokens: dict[str, TokenStyle] = {}

    @property
    def drawing(self) -> drawsvg.Drawing:
        """The page being drawn.  Only valid during a render pass."""
        if self._drawing is None:
            raise RuntimeError(f"{type(self).__name__} has no drawing; render() creates it")
        return self._drawing

    # =========================================================================
    # Unified-theme token cache
    # =========================================================================

    def _populate_tokens(self, config: CalendarConfig) -> None:
        """Pre-resolve every token in ``self.TOKENS`` for this render from the theme's roles.

        Draw code then reads via :py:meth:`_tk` — dict lookups per cell.  Call at the top of ``_render_content``.
        """
        from config import role_styles

        self._adopt_theme_roles(config)
        self._tokens = {name: role_styles.token(config.theme_v3, name, config.papersize) for name in self.TOKENS}

    @staticmethod
    def _adopt_theme_roles(config: CalendarConfig) -> None:
        """Bind every element to the role the version-3.0 theme defines for it."""
        config._styles()

    def _tk(self, token: str) -> TokenStyle:
        """Return the cached token dict (``{}`` if unknown / unresolved)."""
        return self._tokens.get(token, {})

    def _tk_opacity(self, token: str, style: Any) -> float:
        """Opacity for *token*, falling back to *style*'s own value.

        A token may legitimately set ``0.0``, so the token value is tested
        against None rather than truthiness — ``or`` would swallow it and
        hand back the fallback.
        """
        value = self._tk(token).get("opacity")
        return float(value if value is not None else style.opacity)

    def _tk_opacity_default(self, token: str, default: float) -> float:
        """Opacity for *token*, falling back to a caller-supplied constant.

        For draws that historically hardcoded an opacity and have no text
        style of their own to inherit from: the constant stays the default so
        shipped themes render exactly as before, while a theme that sets the
        token now wins.
        """
        value = self._tk(token).get("opacity")
        return float(value if value is not None else default)

    def _measure(self, text: str, font: str, size: float) -> float:
        """Width of *text*, resolving the font name to its registered path.

        An unregistered font name costs the measurement its accuracy, not
        the render: the estimate keeps the caller laying text out.
        """
        from config.config import get_font_path

        try:
            path = get_font_path(font)
        except KeyError:
            return len(text) * size * 0.5
        return string_width(text, path, size)

    def _ensure_tokens(self, config: CalendarConfig) -> None:
        """Lazy-populate the per-render token cache when entering a draw
        method that bypasses ``_render_content`` (e.g. test fixtures that
        call draw methods directly).  No-op when already populated.
        """
        if not self._tokens:
            self._populate_tokens(config)

    # =========================================================================
    # SVG pattern decoration
    # =========================================================================

    def _ensure_svg_pattern_def(
        self,
        pattern_name: str | None,
        color: str | None,
        config: CalendarConfig | None = None,
    ) -> str | None:
        """
        Guarantee that a <pattern> element exists in the SVG <defs> for
        (pattern_name, color) and return the element id for use in
        fill="url(#...)".  Returns None if the pattern is unknown.

        Pattern elements are registered at most once per Drawing instance;
        call sites need not guard against duplicates.

        Tile size is auto-normalized from config.hash_pattern_target_size
        and config.hash_pattern_scale; callers that have no config in hand
        get the module defaults.
        """
        if not pattern_name:
            return None
        raw_svg = self._pattern_svg_cache.get(pattern_name)
        if not raw_svg:
            return None

        pat_id = pattern_def_id(pattern_name, color)
        if pat_id in self._registered_pattern_ids:
            return pat_id

        target_size = (
            config.theme_v3.weekly.day_box.hash_pattern_target_size
            if config is not None
            else DEFAULT_PATTERN_TARGET_SIZE
        )
        extra_scale = config.theme_v3.weekly.day_box.hash_pattern_scale if config is not None else 1.0
        self.drawing.append_def(drawsvg.Raw(pattern_def_xml(pat_id, raw_svg, color, target_size, extra_scale)))
        self._registered_pattern_ids.add(pat_id)
        return pat_id

    # =========================================================================
    # Drawing helper methods
    # =========================================================================

    def _draw_rect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        *,
        fill: str = "none",
        stroke: str | None = "none",
        fill_opacity: float = 1.0,
        stroke_opacity: float = 1.0,
        stroke_width: float = 1,
        rx: float = 0,
        stroke_dasharray: str | None = None,
        css_class: str | None = None,
    ):
        """
        Draw a rectangle in SVG coordinates.

        Args:
            x, y: Top-left corner in SVG coordinates (origin top-left, Y-down)
            w, h: Width and height
            fill: Fill color
            stroke: Stroke color
            fill_opacity: Fill opacity (0-1)
            stroke_opacity: Stroke opacity (0-1)
            stroke_width: Stroke width in points
            rx: Corner radius for rounded rectangles
            stroke_dasharray: SVG stroke-dasharray value (e.g. "5,3"); None disables dashing
            css_class: Optional CSS class name(s) for the element
        """
        if _is_none_color(fill) and _is_none_color(stroke):
            return
        extra = {}
        if stroke_dasharray:
            extra["stroke_dasharray"] = stroke_dasharray
        if css_class:
            extra["class_"] = css_class
            # Inline style beats CSS class rules (presentation attributes lose to CSS).
            # Emit fill/fill_opacity as inline style so per-call colors always win.
            style_parts = []
            if not _is_none_color(fill):
                style_parts.append(f"fill:{fill}")
            if fill_opacity != 1.0:
                style_parts.append(f"fill-opacity:{fill_opacity}")
            if style_parts:
                extra["style"] = ";".join(style_parts)
        rect = drawsvg.Rectangle(
            _r(x),
            _r(y),
            _r(w),
            _r(h),
            fill=fill,
            stroke=stroke,
            fill_opacity=fill_opacity,
            stroke_opacity=stroke_opacity,
            stroke_width=_r(stroke_width),
            rx=_r(rx),
            ry=_r(rx),
            **extra,
        )
        self.drawing.append(rect)

    def _draw_circle(
        self,
        cx: float,
        cy: float,
        radius: float,
        stroke: str = "black",
        fill: str = "none",
        stroke_width: float = 1.0,
        stroke_opacity: float | None = None,
        css_class: str | None = None,
    ) -> None:
        """
        Draw a circle in SVG coordinates.

        Args:
            cx: Center X in SVG coordinates
            cy: Center Y in SVG coordinates (origin top-left, Y-down)
            radius: Circle radius in points
            stroke: Stroke color
            fill: Fill color
            stroke_width: Stroke width
            stroke_opacity: Stroke opacity; None omits the SVG attribute
            css_class: Optional CSS class name(s) for the element
        """
        if _is_none_color(stroke) and _is_none_color(fill):
            return
        # Insertion order matters: drawsvg emits attributes in kwarg order,
        # so keep stroke-opacity ahead of class to match historical output.
        extra: dict = {}
        if stroke_opacity is not None:
            extra["stroke_opacity"] = stroke_opacity
        if css_class:
            extra["class_"] = css_class
        circle = drawsvg.Circle(
            cx,
            cy,
            radius,
            fill=fill,
            stroke=stroke,
            stroke_width=stroke_width,
            **extra,
        )
        self.drawing.append(circle)

    def _draw_text(
        self,
        x: float,
        y: float,
        text: str,
        font_name: str,
        font_size: float,
        *,
        fill: str = "black",
        fill_opacity: float = 1.0,
        anchor: str = "start",
        max_width: float | None = None,
        transform: str | None = None,
        css_class: str | None = None,
    ):
        """
        Draw text as SVG paths at a given baseline position.

        Each character is converted to glyph outlines using fonttools.
        No font embedding is needed.

        Args:
            x, y: Baseline position in SVG coordinates (origin top-left, Y-down)
            text: Text string to render
            font_name: Font family name (must be in FONT_REGISTRY)
            font_size: Font size in points
            fill: Text color
            fill_opacity: Text opacity (0-1)
            anchor: Text alignment - 'start', 'middle', or 'end'
            max_width: Optional width cap in points; if exceeded, text is
                horizontally scaled (X only) to fit.
            transform: Optional SVG transform attribute applied to the text group
            css_class: Optional CSS class name(s) for the text group element
        """
        if not text or _is_none_color(fill):
            return

        from config.config import get_font_path

        try:
            font_path = get_font_path(font_name)
        except KeyError:
            logger.warning("Font '%s' not in FONT_REGISTRY", font_name)
            return
        if not font_path:
            return

        if fill == "auto":
            # A style rule's bar-only colour reaching text that is on no bar.
            fill = "black"
        combined_transform = transform
        if max_width is not None and max_width > 0:
            measured = string_width(text, font_path, font_size)
            if measured > max_width and measured > 0:
                scale_x = max_width / measured
                fit_transform = f"translate({_r(x)} {_r(y)}) scale({scale_x:.6f} 1) translate({_r(-x)} {_r(-y)})"
                combined_transform = f"{transform} {fit_transform}".strip() if transform else fit_transform
        svg_markup = text_to_svg_group(
            text,
            font_path,
            font_size,
            x,
            y,
            fill=fill,
            fill_opacity=fill_opacity,
            anchor=anchor,
            css_class=css_class,
        )
        if svg_markup:
            if combined_transform:
                svg_markup = f'<g transform="{combined_transform}">{svg_markup}</g>'
            self.drawing.append(drawsvg.Raw(svg_markup))

    def _ensure_arrow_marker_def(
        self,
        kind: str,
        color: str,
        size: float,
        *,
        prefix: str = "marker",
        css_class: str = "",
    ) -> str | None:
        """Inject (once) and return the id of a built-in SVG marker.

        ``orient="auto"`` makes the glyph follow the path's tangent at its
        endpoint, which is what lets a curved leader carry an arrowhead
        that points the way the curve is actually travelling.  Defs are
        deduplicated per render on ``(kind, color, size)``.

        Args:
            kind: "arrow-head", or "none"/unknown for a no-op.
            color: Fill for the glyph.
            size: ``markerWidth`` / ``markerHeight`` in user units.
            prefix: Id prefix, so each visualizer keeps its own namespace.
            css_class: Optional class on the ``<marker>`` element.

        Returns:
            The fragment id (no leading ``#``) for ``marker-end="url(#…)"``,
            or None when nothing should be drawn.
        """
        if not kind or kind == "none" or size <= 0 or self._drawing is None:
            return None
        if kind != "arrow-head":
            return None

        cache = getattr(self, "_arrow_marker_ids", None)
        if cache is None:
            cache = {}
            self._arrow_marker_ids = cache

        key = (prefix, kind, color, round(float(size), 3))
        existing = cache.get(key)
        if existing:
            return existing

        slug = "".join(ch for ch in color if ch.isalnum()) or "c"
        size_slug = str(round(size, 2)).replace(".", "_")
        marker_id = f"{prefix}-{kind}-{slug}-{size_slug}"

        # A triangle whose tip sits at refX/refY, so the path's endpoint
        # coincides with the tip rather than the glyph's bounding box.
        s = float(size)
        class_attr = f' class="{css_class}"' if css_class else ""
        self.drawing.append_def(
            drawsvg.Raw(
                f'<marker id="{marker_id}" markerUnits="userSpaceOnUse" '
                f'viewBox="0 0 {s} {s}" '
                f'markerWidth="{s}" markerHeight="{s}" '
                f'refX="{s}" refY="{s / 2}" orient="auto"{class_attr}>'
                f'<path d="M 0 0 L {s} {s / 2} L 0 {s} Z" '
                f'fill="{color}" stroke="none"/>'
                f"</marker>"
            )
        )
        cache[key] = marker_id
        return marker_id

    def _draw_path(
        self,
        path_d: str,
        *,
        stroke: str = "black",
        stroke_width: float = 1.0,
        stroke_opacity: float = 1.0,
        stroke_dasharray: str | None = None,
        stroke_linecap: str = "round",
        stroke_linejoin: str = "round",
        marker_start: str | None = None,
        marker_end: str | None = None,
        css_class: str | None = None,
    ) -> None:
        """Stroke a raw SVG path, optionally capped with marker defs.

        Marker ids come from :py:meth:`_ensure_arrow_marker_def`.
        """
        if not path_d or self._drawing is None:
            return

        dash = f' stroke-dasharray="{stroke_dasharray}"' if stroke_dasharray else ""
        start = f' marker-start="url(#{marker_start})"' if marker_start else ""
        end = f' marker-end="url(#{marker_end})"' if marker_end else ""
        cls = f' class="{css_class}"' if css_class else ""

        self.drawing.append(
            drawsvg.Raw(
                f'<path d="{path_d}" fill="none" stroke="{stroke}" '
                f'stroke-width="{stroke_width:.3f}" '
                f'stroke-opacity="{stroke_opacity}" '
                f'stroke-linecap="{stroke_linecap}" '
                f'stroke-linejoin="{stroke_linejoin}"'
                f"{dash}{start}{end}{cls}/>"
            )
        )

    def _draw_line(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        stroke: str = "black",
        stroke_width: float = 1,
        stroke_opacity: float = 1.0,
        stroke_dasharray: str | None = None,
        css_class: str | None = None,
    ):
        """
        Draw a line in SVG coordinates.

        Args:
            x1, y1, x2, y2: Endpoints in SVG coordinates (origin top-left, Y-down)
            stroke: Line color
            stroke_width: Line width in points
            stroke_opacity: Line opacity (0-1)
            stroke_dasharray: SVG stroke-dasharray value (e.g. "5,3"); None disables dashing
            css_class: Optional CSS class name(s) for the element
        """
        if _is_none_color(stroke):
            return
        extra = {}
        if stroke_dasharray:
            extra["stroke_dasharray"] = stroke_dasharray
        if css_class:
            extra["class_"] = css_class
        line = drawsvg.Line(
            _r(x1),
            _r(y1),
            _r(x2),
            _r(y2),
            stroke=stroke,
            stroke_width=_r(stroke_width),
            stroke_opacity=stroke_opacity,
            **extra,
        )
        self.drawing.append(line)

    def _draw_lines(
        self,
        line_list: list[tuple[float, float, float, float]],
        *,
        stroke: str = "black",
        stroke_width: float = 0.5,
        stroke_opacity: float = 1.0,
        stroke_dasharray: str | None = None,
        css_class: str | None = None,
    ):
        """
        Draw multiple line segments in a group in SVG coordinates.

        Args:
            line_list: List of (x1, y1, x2, y2) tuples in SVG coordinates (Y-down)
            stroke: Line color
            stroke_width: Line width in points
            stroke_opacity: Line opacity (0-1)
            stroke_dasharray: SVG stroke-dasharray value (e.g. "5,3"); None disables dashing
            css_class: Optional CSS class name(s) for the group element
        """
        if not line_list or _is_none_color(stroke):
            return
        extra = {}
        if stroke_dasharray:
            extra["stroke_dasharray"] = stroke_dasharray
        if css_class:
            extra["class_"] = css_class
        group = drawsvg.Group(
            stroke=stroke,
            stroke_width=_r(stroke_width),
            stroke_opacity=stroke_opacity,
            fill="none",
            **extra,
        )
        for x1, y1, x2, y2 in line_list:
            group.append(drawsvg.Line(_r(x1), _r(y1), _r(x2), _r(y2)))
        self.drawing.append(group)

    def _draw_image(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        path: str,
        *,
        transform: str | None = None,
    ):
        """
        Draw an embedded image in SVG coordinates.

        Args:
            x, y: Top-left corner in SVG coordinates (origin top-left, Y-down)
            w, h: Width and height
            path: Path to the image file
            transform: Optional SVG transform attribute
        """
        extra = {}
        if transform:
            extra["transform"] = transform
        img = drawsvg.Image(
            _r(x),
            _r(y),
            _r(w),
            _r(h),
            path=path,
            embed=True,
            **extra,
        )
        self.drawing.append(img)

    # =========================================================================
    # Template method workflow
    # =========================================================================

    def render(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        events: list,
        db: CalendarDB,
    ) -> VisualizationResult:
        """
        Template method for SVG rendering workflow.

        Args:
            config: Calendar configuration
            coordinates: Layout coordinates
            events: Filtered event list
            db: Database access instance

        Returns:
            Result containing output path and statistics
        """
        from visualizers.base import VisualizationResult

        # Setup
        self._page_height = config.pageY
        self._page_width = config.pageX
        self._drawing = self._create_drawing(config)
        self._content_bbox_svg = None
        self._config = config
        self._adopt_theme_roles(config)

        # Add metadata
        self._add_desc(config)

        # Inject CSS <style> block (if theme provides unified styles)
        self._inject_css()

        if config.shrink_to_content:
            self._shrink_drawing_to_content(coordinates)

        # A paginating view knows its page total before page 1's chrome is
        # drawn, so "[page] of [pages]" reads right on every page.
        self._extra_page_count = 0
        self._page_number = 1
        self._page_total = max(1, int(self._count_pages(config, coordinates, events, db)))

        # Render watermarks (under content)
        if config.theme_v3.watermark.text:
            self._render_text_watermark(config)
        if config.theme_v3.watermark.image:
            self._render_image_watermark(config)

        # Render common elements (headers, footers)
        self._render_decorations(config, coordinates)

        # Render visualization-specific content, keeping a record of what
        # was drawn for the run's details document, CSV and icon files.
        self.details_record = DetailsRecord(self._details_visualizer(), events)
        self._icon_owners: list[EventNote | str] = []
        overflow_count, overflow_entries = self._render_content(config, coordinates, events, db)
        self._record_overflow(overflow_entries)

        # Embed event data if requested
        self._add_embedded_data(config, events)

        # Save main SVG
        self.drawing.save_svg(config.outputfile)

        # What the chart could not show goes into the run's details
        # document, beside everything else it drew.
        self.details_record.page_count = 1 + getattr(self, "_extra_page_count", 0)
        self._write_run_details(config, db)

        return VisualizationResult(
            output_path=config.outputfile,
            page_count=1 + getattr(self, "_extra_page_count", 0),
            event_count=len(events),
            overflow_count=overflow_count,
        )

    # =========================================================================
    # Continuation pages
    # =========================================================================

    def _count_pages(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        events: list,
        db: CalendarDB,
    ) -> int:
        """How many pages this run writes, decided before any page is drawn.

        One unless a view paginates.  A view that does overrides this, plans
        its pages here and keeps the plan for ``_render_content`` to reuse.
        """
        return 1

    @staticmethod
    def _page_output_path(output_path: str, page_number: int) -> str:
        """``chart.svg`` → ``chart_p2.svg``: where continuation page *page_number* is saved.

        Unpadded on purpose: ``visualizers/sheets.py`` zero-pads its own page
        numbers, but the Gantt was specified as ``_p2``/``_p3``.
        """
        if output_path.lower().endswith(".svg"):
            return f"{output_path[:-4]}_p{page_number}.svg"
        return f"{output_path}_p{page_number}.svg"

    def _begin_continuation_page(self, config: CalendarConfig, coordinates: CoordinateDict, page_number: int) -> None:
        """Start continuation page *page_number* as its own document with page 1's chrome.

        The caller keeps page 1's drawing and puts it back once every
        continuation page is saved: the base class saves page 1.
        """
        self._page_number = page_number
        self._drawing = self._create_drawing(config)
        self._content_bbox_svg = None
        self._add_desc(config)
        self._inject_css()
        if config.theme_v3.watermark.text:
            self._render_text_watermark(config)
        if config.theme_v3.watermark.image:
            self._render_image_watermark(config)
        self._render_decorations(config, coordinates)

    def _save_continuation_page(self, config: CalendarConfig, page_number: int) -> None:
        """Save the drawing as continuation page *page_number* and count it."""
        self.drawing.save_svg(self._page_output_path(config.outputfile, page_number))
        self._extra_page_count = getattr(self, "_extra_page_count", 0) + 1

    def _page_text(self, text: str) -> str:
        """*text* with ``[page]`` and ``[pages]`` filled in for the page being drawn.

        Config assembly leaves both untouched (the page total is unknown
        then); they are filled in here, as each page's chrome is drawn.
        """
        if not text or "[page" not in text:
            return text
        number = getattr(self, "_page_number", 1)
        total = max(number, getattr(self, "_page_total", 1))
        return text.replace("[pages]", str(total)).replace("[page]", str(number))

    # =========================================================================
    # Drawing creation and metadata
    # =========================================================================

    def _create_drawing(self, config: CalendarConfig) -> drawsvg.Drawing:
        """
        Create SVG drawing with page dimensions.

        Args:
            config: Calendar configuration

        Returns:
            Configured Drawing instance
        """
        drawing = drawsvg.Drawing(config.pageX, config.pageY)

        # Set title
        start_str = str(config.adjustedstart)
        end_str = str(config.adjustedend)
        title = f"{config.doc_title} for dates {start_str} to {end_str}"
        drawing.append_title(title)

        self._append_page_background(drawing, config)
        return drawing

    @staticmethod
    def _append_page_background(
        drawing: drawsvg.Drawing,
        config: CalendarConfig,
    ) -> None:
        """Lay the theme's page ground down before anything else.

        A dark theme paints light ink, which needs a dark page under it;
        an SVG with no background takes the viewer's, which is white
        everywhere it matters.  Done here rather than at each call site so
        every page a renderer opens gets it -- a chart, a continuation
        page, a companion details page alike.
        """
        style = config.get_box_style("ec-background")
        if _is_none_color(style.fill):
            return
        drawing.append(
            drawsvg.Rectangle(
                0,
                0,
                round(config.pageX, 2),
                round(config.pageY, 2),
                fill=style.fill,
                class_="ec-background",
            )
        )

    def _inject_css(self, css_content: str | None = None) -> None:
        """Inject a <style> block into the current SVG drawing.

        If *css_content* is not provided, falls back to the pre-generated CSS
        string stored on ``self._config.theme_styles.css`` (when available).
        Call once per SVG page, after ``_create_drawing()``.
        """
        if css_content is None:
            config = getattr(self, "_config", None)
            if config is not None:
                ts = getattr(config, "theme_styles", None)
                if ts is not None:
                    css_content = ts.css
        if css_content and self._drawing is not None:
            self.drawing.append_css(css_content)

    def _shrink_drawing_to_content(self, coordinates: CoordinateDict) -> None:
        """Adjust SVG width/height/viewBox to tightly fit the content bounding box.

        Iterates the coordinate dict (SVG space: origin top-left, Y-down) to
        find the exact extent of all rendered elements, then updates the drawing
        so the SVG displays only that region.
        """
        if not coordinates:
            return

        min_x = min_y = float("inf")
        max_x = max_y = float("-inf")

        for x, y, w, h in coordinates.values():
            min_x = min(min_x, x)
            min_y = min(min_y, y)
            max_x = max(max_x, x + w)
            max_y = max(max_y, y + h)

        if min_x == float("inf"):
            return

        self._content_bbox_svg = (min_x, min_y, max_x, max_y)
        content_w = _r(max_x - min_x)
        content_h = _r(max_y - min_y)
        # Coordinates are already SVG-native; min_y is the SVG viewBox top edge.
        self.drawing.view_box = (
            _r(min_x),
            _r(min_y),
            content_w,
            content_h,
        )
        self.drawing.width = content_w
        self.drawing.height = content_h

    def _add_desc(self, config: CalendarConfig):
        """
        Add a <desc> element with calendar metadata for provenance.

        Args:
            config: Calendar configuration
        """
        now = arrow.now()
        desc_lines = [
            f"Created: {now.format('YYYY-MM-DD HH:mm:ss')}",
            f"Author: {config.doc_author}",
            f"Date range: {config.adjustedstart} to {config.adjustedend}",
            f"Paper size: {config.papersize} ({config.orientation})",
            f"Page dimensions: {config.pageX} x {config.pageY} pts",
        ]
        if config.command_line:
            desc_lines.append(f"Command: {config.command_line}")

        desc_text = "\n".join(desc_lines)
        desc_elem = drawsvg.Raw(f"<desc>{desc_text}</desc>")
        self.drawing.append(desc_elem)

    def _add_embedded_data(self, config: CalendarConfig, events: list) -> None:
        """Embed compressed CSV event data in a ``<metadata>`` element.

        The CSV uses the same format as the ``exportdata`` subcommand.
        Data is deflate-compressed and base64-encoded to minimise SVG bloat.
        """
        if not config.embed_data or not events:
            return

        import base64
        import zlib

        from ecalendar import _events_to_csv_string

        csv_text = _events_to_csv_string(events)
        compressed = base64.b64encode(zlib.compress(csv_text.encode("utf-8"))).decode("ascii")
        row_count = len(events)
        metadata = (
            "<metadata>"
            '<ecal:data xmlns:ecal="https://eventcalendar.local/svg-data"'
            f' encoding="deflate+base64" format="csv" rows="{row_count}">'
            f"{compressed}"
            "</ecal:data>"
            "</metadata>"
        )
        self.drawing.append(drawsvg.Raw(metadata))

    # =========================================================================
    # Watermarks
    # =========================================================================

    def _watermark_bounds(self, config: CalendarConfig) -> tuple[float, float, float, float]:
        """Return (left, top, width, height) in SVG coordinates for watermark layout."""
        if config.shrink_to_content and self._content_bbox_svg is not None:
            min_x, min_y, max_x, max_y = self._content_bbox_svg
            return min_x, min_y, max_x - min_x, max_y - min_y
        return 0.0, 0.0, config.pageX, config.pageY

    def _render_text_watermark(self, config: CalendarConfig):
        """
        Render text watermark centered on page.

        Args:
            config: Calendar configuration with watermark settings
        """
        text = self._page_text(config.theme_v3.watermark.text)
        if not text:
            return

        from config.config import get_font_path

        font_path = get_font_path(config.theme_v3.watermark.font_family or config.theme_v3.fonts.family)

        from renderers.glyph_cache import get_font_metrics

        resize_mode = str(config.theme_v3.watermark.resize_mode or "fit").strip().lower()

        # Use paper-size-scaled setfontsizes value unless explicitly overridden.
        base_size = float(config.theme_v3.watermark.font_size or 256)
        base_size = max(1.0, base_size)
        left, top, span_w, span_h = self._watermark_bounds(config)
        waterX = left + (span_w / 2)
        center_y = top + (span_h / 2)
        center_x_svg = waterX
        center_y_svg = center_y

        transform_parts: list[str] = []

        if resize_mode == "stretch":
            text_width = string_width(text, font_path, base_size)
            upm, ascender, descender = get_font_metrics(font_path)
            text_height = max(1.0, (ascender - descender) * (base_size / upm))
            if text_width <= 0:
                return

            # Keep a tiny safety margin to avoid clipping on edge glyph extrema.
            max_w = span_w * 0.98
            max_h = span_h * 0.98
            stretch_x = max_w / text_width
            stretch_y = max_h / text_height

            # Center baseline so the unscaled text box is centered, then scale
            # around the page center.
            asc_pt = ascender * (base_size / upm)
            desc_pt = descender * (base_size / upm)
            waterY = center_y - ((asc_pt + desc_pt) / 2.0)
            transform_parts.append(
                f"translate({center_x_svg} {center_y_svg}) "
                f"scale({stretch_x:.6f} {stretch_y:.6f}) "
                f"translate({-center_x_svg} {-center_y_svg})"
            )
            font_size = base_size
        else:
            # fit mode: keep glyph proportions and fit width using base_size as
            # the ceiling (paper-size aware via setfontsizes/config).
            font_size = shrinktext(
                text,
                span_w * 0.98,
                font_path,
                base_size,
            )
            waterY = center_y - (font_size / 3)

        angle = float(config.theme_v3.watermark.rotation_angle or 0.0)
        if angle:
            transform_parts.insert(0, f"rotate({angle} {center_x_svg} {center_y_svg})")
        transform = " ".join(transform_parts) or None

        _wm_ts = config.get_text_style("ec-watermark")
        self._draw_text(
            waterX,
            waterY,
            text,
            _wm_ts.font,
            font_size,
            fill=_wm_ts.color,
            fill_opacity=config.theme_v3.watermark.opacity,
            anchor="middle",
            transform=transform,
            css_class="ec-watermark",
        )

    def _is_svg(self, filepath: str) -> bool:
        """Check if file is an SVG by extension."""
        return os.path.splitext(filepath)[1].lower() == ".svg"

    def _render_image_watermark(self, config: CalendarConfig):
        """
        Render image watermark centered on page.

        Supports raster images (PNG, JPEG, etc.) and SVG files.

        Args:
            config: Calendar configuration with watermark image settings
        """
        if not config.theme_v3.watermark.image:
            return

        # Calculate center position in SVG coordinates
        left, top, span_w, span_h = self._watermark_bounds(config)
        waterX = left + (span_w / 2) - (config.watermark_image_width / 2)
        waterY = top + (span_h / 2) - (config.watermark_image_height / 2)
        angle = float(config.theme_v3.watermark.image_rotation_angle or 0.0)
        center_x = waterX + (config.watermark_image_width / 2)
        center_y_svg = waterY + (config.watermark_image_height / 2)
        transform = f"rotate({angle} {center_x} {center_y_svg})" if angle else None

        if self._is_svg(config.theme_v3.watermark.image):
            self._draw_svg_watermark(
                config.theme_v3.watermark.image,
                waterX,
                waterY,
                config.watermark_image_width,
                config.watermark_image_height,
                transform=transform,
            )
        else:
            self._draw_image(
                waterX,
                waterY,
                config.watermark_image_width,
                config.watermark_image_height,
                config.theme_v3.watermark.image,
                transform=transform,
            )

    def _draw_svg_watermark(
        self,
        svg_path: str,
        x: float,
        y: float,
        target_width: float,
        target_height: float,
        *,
        transform: str | None = None,
    ):
        """
        Read an SVG file and embed it as a nested SVG element.

        Args:
            svg_path: Path to the SVG file
            x: X coordinate in SVG space (top-left corner)
            y: Y coordinate in SVG space (top-left corner)
            target_width: Target width in points
            target_height: Target height in points
            transform: Optional SVG transform attribute
        """
        path = Path(svg_path)
        if not path.exists():
            logger.warning("SVG watermark file not found: %s", svg_path)
            return

        svg_content = path.read_text(encoding="utf-8")

        # Wrap in a positioned SVG element
        nested_svg = (
            f'<svg x="{_r(x)}" y="{_r(y)}" width="{_r(target_width)}" '
            f'height="{_r(target_height)}" '
            f'preserveAspectRatio="xMidYMid meet">'
            f"{svg_content}</svg>"
        )
        if transform:
            nested_svg = f'<g transform="{transform}">{nested_svg}</g>'
        nested = drawsvg.Raw(nested_svg)
        self.drawing.append(nested)

    def _load_icon_svg_cache(self, db: CalendarDB) -> None:
        """Load icon SVG lookup from database (best-effort)."""
        try:
            self._icon_svg_map = db.get_icon_svg_map()
        except Exception:
            self._icon_svg_map = {}

    def _resolve_icon_svg(self, icon_name: str | None) -> str | None:
        """Resolve icon name to SVG markup from preloaded cache."""
        if not icon_name:
            return None
        key = str(icon_name).strip().lower()
        if not key:
            return None
        return self._icon_svg_map.get(key)

    _SVG_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)

    @staticmethod
    def _minify_svg_markup(markup: str) -> str:
        """Strip comments and collapse whitespace in SVG markup.

        Used for embedded icon/pattern fragments so all ``ecalendar.py`` SVG
        output stays as small as possible.  Whitespace between tags is removed
        and internal whitespace runs collapse to a single space — safe here
        because the fragments carry no significant text nodes.
        """
        return minify_svg_markup(markup)

    @staticmethod
    def _strip_svg_wrapper(svg_markup: str) -> str:
        """Return minified inner SVG content without XML/DOCTYPE/<svg> wrapper."""
        return strip_svg_wrapper(svg_markup)

    @staticmethod
    def _event_ctx(event) -> dict:
        """Build a selector context dict from an Event for box: halo lookups.

        Mirrors the predicate vocabulary the design's ``box:milestone``
        worked example uses: ``event_type``, ``milestone``, ``rollup``,
        ``priority``, ``percent_complete``, ``task_name``, ``notes``,
        ``resource_group``, ``resource_names``, ``wbs``.  Returns an empty
        dict for falsy inputs so the helper can be passed an Optional[Event]
        without per-call branching.
        """
        if event is None:
            return {}
        ctx: dict = {}
        for attr in (
            "milestone",
            "rollup",
            "priority",
            "percent_complete",
            "task_name",
            "notes",
            "resource_group",
            "resource_names",
            "wbs",
            "icon",
        ):
            v = getattr(event, attr, None)
            if v is not None:
                ctx[attr] = v
        # event_type is a derived field — milestone if event.milestone, else
        # "duration" if event.is_duration, else "event".
        is_dur = getattr(event, "is_duration", None)
        if getattr(event, "milestone", False):
            ctx["event_type"] = "milestone"
        elif is_dur:
            ctx["event_type"] = "duration"
        else:
            ctx["event_type"] = "event"
        return ctx

    @staticmethod
    def _is_drawable_color(value) -> bool:
        """True if ``value`` is a non-empty, non-transparent color string."""
        if value is None:
            return False
        s = str(value).strip().lower()
        return s not in {"", "none", "transparent"}

    def _maybe_draw_icon_halo(
        self,
        box_token: str | None,
        box_ctx: dict | None,
        draw_x: float,
        draw_y: float,
        size: float,
    ) -> None:
        """Paint an optional halo / background rect before an icon glyph.

        When ``box_token`` is set (e.g. ``"box:milestone"``), resolves
        ``theme.find_rules(box_token, ctx)`` against the merged context
        (``box_ctx`` plus ambient ``papersize``).  Each matching rule's
        ``style`` bag is layered in declaration order; the merged bag is
        painted as a rect at the icon's bounding box (inflated by ``padding``,
        default ``size * 0.1`` on every side for a 20% halo).

        Honours: ``fill``, ``fill_opacity``, ``stroke``, ``stroke_width``,
        ``stroke_opacity``, ``dasharray``, plus a token-level ``padding``
        override.  On ``box:event`` / ``box:duration`` a ``fill`` is the
        event's own color -- every view paints the event in it -- so only
        the stroke outlines the icon there.  Rules whose merged style has neither a drawable fill nor
        a drawable stroke are treated as no-ops (so the basic.yaml
        placeholder ``box:milestone fill: none, stroke: none`` doesn't
        produce a ghost rect).
        """
        if not box_token:
            return
        config = getattr(self, "_config", None)
        if config is None:
            return
        from config import role_styles
        from shared.select_match import select_matches

        ctx = dict(box_ctx or {})
        merged: dict = {
            k: v for k, v in role_styles.token(config.theme_v3, box_token, config.papersize).items() if v is not None
        }
        for rule in config.theme_v3.style_rules:
            targets = [rule.apply_to] if isinstance(rule.apply_to, str) else rule.apply_to
            if box_token in targets and select_matches(rule.select, ctx):
                merged.update(rule.style)
        if not merged:
            return
        fill = None if box_token in _EVENT_COLOR_TOKENS else merged.get("fill")
        stroke = merged.get("stroke")
        if not (self._is_drawable_color(fill) or self._is_drawable_color(stroke)):
            return
        try:
            pad = float(merged.get("padding", size * 0.1))
        except (TypeError, ValueError):
            pad = size * 0.1
        try:
            fill_op = float(merged.get("fill_opacity", 1.0))
        except (TypeError, ValueError):
            fill_op = 1.0
        try:
            stroke_w = float(merged.get("stroke_width", 0))
        except (TypeError, ValueError):
            stroke_w = 0.0
        try:
            stroke_op = float(merged.get("stroke_opacity", 1.0))
        except (TypeError, ValueError):
            stroke_op = 1.0
        dasharray = merged.get("dasharray")
        self._draw_rect(
            draw_x - pad,
            draw_y - pad,
            size + 2 * pad,
            size + 2 * pad,
            fill=str(fill) if self._is_drawable_color(fill) else "none",
            fill_opacity=fill_op,
            stroke=str(stroke) if self._is_drawable_color(stroke) else "none",
            stroke_width=stroke_w,
            stroke_opacity=stroke_op,
            stroke_dasharray=str(dasharray) if dasharray else None,
        )

    def _draw_icon_svg(
        self,
        icon_name: str | None,
        x: float,
        baseline_y: float,
        size: float,
        *,
        anchor: str = "start",
        color: str | None = None,
        fallback_name: str | None = None,
        fallback_color: str | None = None,
        fallback_size: float | None = None,
        transform: str | None = None,
        css_class: str | None = None,
        box_token: str | None = None,
        box_ctx: dict | None = None,
        opacity: float = 1.0,
        details_role: str | None = None,
    ) -> bool:
        """
        Draw an icon from the DB icon cache at text-like baseline coordinates.

        Every icon drawn is kept in the render record for the run details,
        under the event or holiday whose scope is open (see
        :meth:`_event_scope`).  Its role there comes from ``css_class``
        unless ``details_role`` names one.

        If icon_name is specified but not found in the cache and fallback_name is
        provided, the fallback icon is drawn with fallback_color instead — at
        ``fallback_size`` when the theme sets one, otherwise at ``size``, so a
        stand-in can be made deliberately larger or smaller than the glyph it
        replaces.

        When ``box_token`` is set (e.g. ``"box:milestone"``), the matching
        ``apply_to:`` rules are resolved against ``box_ctx`` and painted as a
        halo / background rect *before* the glyph.  See
        :py:meth:`_maybe_draw_icon_halo` for the style vocabulary and
        no-op semantics.

        Returns:
            True if an icon was drawn, else False.
        """
        svg_markup = self._resolve_icon_svg(icon_name)
        drawn_name = icon_name
        if svg_markup is None and icon_name and str(icon_name).strip() and fallback_name:
            svg_markup = self._resolve_icon_svg(fallback_name)
            drawn_name = fallback_name
            color = fallback_color
            if fallback_size is not None and fallback_size > 0:
                size = float(fallback_size)
        if not svg_markup or size <= 0 or self._drawing is None:
            return False

        draw_x = x
        if anchor == "middle":
            draw_x -= size / 2
        elif anchor == "end":
            draw_x -= size

        # Align icon with adjacent text that shares the same baseline_y.
        # A typical font's ascender reaches ~0.80 * size above the baseline, so
        # the icon top is placed there and its bottom lands near the descender
        # (~0.20 * size below baseline).  This keeps icon and text caps visually
        # centered on the same axis.
        draw_y = baseline_y - (size * 0.80)

        # Halo / background rect — drawn first so the glyph layers on top.
        self._maybe_draw_icon_halo(box_token, box_ctx, draw_x, draw_y, size)

        # A duration's own icon takes the shared badge colors: a background
        # rect behind the glyph and a stroke ink for its outline.  Marks that
        # carry a details role (continuation arrows) are not the badge.
        stroke_ink = None
        if css_class == "ec-duration-icon" and details_role is None:
            config = self._config
            background = config.theme_v3.durations.icon_background_color
            if self._is_drawable_color(background):
                pad = size * 0.1
                self._draw_rect(
                    draw_x - pad, draw_y - pad, size + 2 * pad, size + 2 * pad, fill=str(background), stroke="none"
                )
            stroke_ink = config.theme_v3.durations.icon_stroke_color

        # Extract the icon's original viewBox before stripping the wrapper so
        # the nested <svg> preserves the icon's own coordinate space.  width
        # and height are always set to `size` (the caller's display size), and
        # the SVG renderer scales the viewBox content to fit — correctly
        # handling icons whose coordinate system is 48×48 or any other value.
        viewbox = icon_viewbox(svg_markup)

        inner = self._strip_svg_wrapper(svg_markup)

        stroke_ink = stroke_ink if self._is_drawable_color(stroke_ink) else None
        vb = viewbox.split()
        outline = float(vb[2]) * 0.04 if stroke_ink and len(vb) == 4 else None  # 4% of the glyph's width
        style_attr = icon_color_style(color, stroke_ink, outline)
        class_attr = f' class="{css_class}"' if css_class else ""
        opacity_attr = f' opacity="{opacity:.3f}"' if opacity < 1.0 else ""
        nested_svg = (
            f'<svg x="{_r(draw_x)}" y="{_r(draw_y)}" width="{_r(size)}" height="{_r(size)}" '
            f'viewBox="{viewbox}" preserveAspectRatio="xMidYMid meet"{style_attr}{class_attr}{opacity_attr}>'
            f"{inner}</svg>"
        )
        if transform:
            nested_svg = f'<g transform="{transform}">{nested_svg}</g>'
        self.drawing.append(drawsvg.Raw(nested_svg))
        self._record_icon(drawn_name, color, css_class, details_role)
        return True

    # =========================================================================
    # Render record: what the chart drew, for the run details
    # =========================================================================

    #: The visualizer name the run details report.  None falls back to
    #: ``TOKEN_VISUALIZER``, then to the class name.
    DETAILS_VISUALIZER: ClassVar[str | None] = None

    def _details_visualizer(self) -> str:
        name = self.DETAILS_VISUALIZER or getattr(self, "TOKEN_VISUALIZER", None)
        return str(name or type(self).__name__.removesuffix("Renderer").lower())

    def _ensure_details_record(self, events: Iterable[Any]) -> DetailsRecord:
        """The render record, started here when a caller draws without :meth:`render`."""
        record = getattr(self, "details_record", None)
        if record is None:
            record = DetailsRecord(self._details_visualizer(), events)
            self.details_record = record
        return record

    @property
    def _details(self) -> DetailsRecord | None:
        """The render record, when one is being kept."""
        return getattr(self, "details_record", None)

    def _details_note(self, event: Any) -> EventNote | None:
        """*event*'s note in the render record, when one is being kept."""
        record = self._details
        return record.note_for(event) if record is not None and event is not None else None

    @contextmanager
    def _event_scope(self, event: Any) -> Generator[EventNote | None]:
        """Attribute every icon and mark drawn inside to *event*."""
        note = self._details_note(event)
        if note is None:
            yield None
            return
        owners = self.__dict__.setdefault("_icon_owners", [])
        owners.append(note)
        try:
            yield note
        finally:
            owners.pop()

    @contextmanager
    def _holiday_scope(self, name: str | None) -> Generator[None]:
        """Attribute every icon drawn inside to the holiday *name*."""
        if self._details is None or not name:
            yield None
            return
        owners = self.__dict__.setdefault("_icon_owners", [])
        owners.append(str(name))
        try:
            yield None
        finally:
            owners.pop()

    def _record_icon(
        self,
        icon_name: str | None,
        color: str | None,
        css_class: str | None,
        role: str | None = None,
    ) -> None:
        record = self._details
        if record is None or not icon_name or not str(icon_name).strip():
            return
        use = IconUse(str(icon_name).strip().lower(), color or None, role or role_for_class(css_class))
        self._record_use(record, use)

    def _record_use(self, record: DetailsRecord, use: IconUse) -> None:
        owners = getattr(self, "_icon_owners", None) or []
        owner = owners[-1] if owners else None
        record.record_icon(use, owner)
        if isinstance(owner, EventNote):
            owner.mark_drawn()

    def _note_mark(self, kind: str, color: str | None, role: str | None = None) -> None:
        """Record a mark drawn as geometry -- a bar, a flag -- for the open scope."""
        record = self._details
        if record is not None:
            self._record_use(record, mark(kind, str(color) if color else None, role))

    def _note_day_pattern(self, name: str, color: str | None, daykey: str, source: str) -> None:
        record = self._details
        if record is not None and daykey:
            record.add_day_pattern(name, color, daykey, source)

    def _note_drawn(self, event: Any, drawn: str = DRAWN_YES) -> None:
        """Record that *event* was drawn (or only partly, or not at all)."""
        note = self._details_note(event)
        if note is not None:
            note.mark_drawn(drawn)

    def _note_color(self, color: str | None, label: str, source: str) -> None:
        record = self._details
        if record is not None:
            record.add_color(color, label, source)

    def _note_visible_days(self, daykeys: Iterable[str]) -> None:
        record = self._details
        if record is not None:
            record.visible_daykeys = sorted({str(day) for day in daykeys})

    def _note_exception(self, kind: str, task: str = "", datekey: str = "", **fields: Any) -> None:
        record = self._details
        if record is not None:
            record.add_exception(kind, task, datekey, **fields)

    def _record_overflow(self, overflow_entries: list | None) -> None:
        """Report every item the render could not fit in its day."""
        from renderers.details_record import DRAWN_NO, DRAWN_PARTIAL, KIND_OVERFLOW

        record = self._details
        if record is None:
            return
        for entry in overflow_entries or []:
            start, end = str(entry.start or ""), str(entry.end or "")
            note = record.find(entry.task_name or "", start, end)
            if note is not None:
                note.mark_drawn(DRAWN_NO if start[:8] == end[:8] else DRAWN_PARTIAL)
            record.add_exception(
                KIND_OVERFLOW,
                entry.task_name or "",
                entry.datekey or "",
                start=start,
                end=end,
                event=note.event if note is not None else None,
            )

    def _write_run_details(self, config: CalendarConfig, db: CalendarDB | None) -> None:
        """Write the run's icon files, details document and event CSV."""
        run_paths = getattr(config, "run_paths", None)
        record = getattr(self, "details_record", None)
        if run_paths is None or record is None:
            return
        if not hasattr(self, "_icon_svg_map") and db is not None:
            self._load_icon_svg_cache(db)
        if not hasattr(self, "_icon_svg_map"):
            self._icon_svg_map = {}

        from renderers.run_details import write_run_details

        write_run_details(
            record,
            config,
            db,
            run_paths,
            resolve_markup=self._resolve_icon_svg,
            resolve_pattern=self._pattern_svg_cache.get,
        )

    @staticmethod
    def _icon_baseline(center_y: float, size: float) -> float:
        """Baseline that puts an icon's centre on ``center_y``.

        :py:meth:`_draw_icon_svg` takes a text-style baseline and hangs the
        glyph from it — top at ``baseline - 0.80 * size``, bottom at
        ``baseline + 0.20 * size`` — so the glyph's middle sits 0.3 * size
        *above* the baseline it is given.  Callers that want an icon centred
        in a row or a bar have to add that back, and every one that worked it
        out for itself got a slightly different answer.
        """
        return center_y + (size * 0.30)

    def _draw_icon_band_row(
        self,
        day_cells: Sequence[tuple[float, float, Sequence[tuple[str, str | None]]]],
        row_y: float,
        row_h: float,
        icon_h: float,
        fill_color: str = "none",
        css_class: str | None = None,
        fill_opacity: float = 1.0,
    ) -> None:
        """
        Render one icon-band row.

        Parameters
        ----------
        day_cells:
            Sequence of ``(cell_x, cell_w, [(icon_name, color), ...])`` — one
            entry per visible day.  Days with no icons have an empty icon list.
            A ``None`` color leaves the icon's own colors alone, which is what
            a multi-colored glyph such as a country flag needs.
        row_y:
            Top Y coordinate of the band row.
        row_h:
            Height of the band row in points.
        icon_h:
            Display height of each icon in points.
        fill_color:
            Background fill for every day cell (``"none"`` = transparent).
        fill_opacity:
            Opacity of that fill.  Callers pass their band cell's own
            ``BoxStyle.fill_opacity`` so a theme can shade the row.
        css_class:
            CSS class for the per-cell background rect (``None`` = unclassed).
            The icons themselves are never given this class — it is a
            ``kind: box`` class in ``element_catalog.yaml``.
        """
        draw_fill = str(fill_color or "none").strip().lower()
        has_fill = draw_fill not in ("none", "transparent", "")

        for cell_x, cell_w, icons in day_cells:
            if has_fill and cell_w > 0:
                self._draw_rect(
                    cell_x,
                    row_y,
                    cell_w,
                    row_h,
                    fill=draw_fill,
                    fill_opacity=fill_opacity,
                    css_class=css_class,
                )
            self._draw_cell_icons(icons, cell_x, cell_w, row_y, row_h, icon_h)

    def _draw_cell_icons(
        self,
        icons: Sequence[tuple[str, str | None]],
        cell_x: float,
        cell_w: float,
        row_y: float,
        row_h: float,
        icon_h: float,
        *,
        css_class: str | None = None,
    ) -> None:
        """Draw ``[(icon_name, color), ...]`` side by side in one band cell.

        The cell width is split into one equal slot per icon and each icon is
        centred in its slot, so a single icon sits in the middle of the cell
        and a day that is a holiday in three countries shows three flags.

        ``icon_h`` is the size an icon gets when its slot is wide enough.  A
        narrower slot — a long date range on small paper — shrinks the icon
        to fit it, with a sliver of clearance, so icons never spill into the
        next icon or the next day's cell.
        """
        n = len(icons)
        if n == 0 or cell_w <= 0:
            return
        slot_w = cell_w / n
        size = min(icon_h, slot_w * _CELL_ICON_FILL)
        # Vertical centring formula (mirrors milestone / continuation icons):
        #   icon top     = baseline_y - 0.8 * size
        #   icon centre  = baseline_y - 0.3 * size  =  row_y + row_h * 0.5
        #   → baseline_y = row_y + row_h * 0.5 + 0.3 * size
        icon_baseline_y = self._icon_baseline(row_y + row_h * 0.5, size)
        for i, (icon_name, color) in enumerate(icons):
            self._draw_icon_svg(
                icon_name,
                cell_x + slot_w * (i + 0.5),
                icon_baseline_y,
                size,
                anchor="middle",
                color=color,
                css_class=css_class,
            )

    # =========================================================================
    # Decorations (headers, footers, day labels)
    # =========================================================================

    # Mapping: coordinate key -> (x_offset_fn, anchor, config_prefix)
    # x_offset_fn(X, width) -> text x position
    _HEADER_FOOTER_SLOTS: tuple[tuple, ...] = (
        ("HeaderLeft", lambda X, W: X, "start", "header_left"),
        ("HeaderCenter", lambda X, W: X + W / 2, "middle", "header_center"),
        ("HeaderRight", lambda X, W: X + W, "end", "header_right"),
        ("FooterLeft", lambda X, W: X, "start", "footer_left"),
        ("FooterCenter", lambda X, W: X + W / 2, "middle", "footer_center"),
        ("FooterRight", lambda X, W: X + W, "end", "footer_right"),
    )
    _HEADER_FOOTER_MAP: ClassVar[dict] = {slot[0]: slot for slot in _HEADER_FOOTER_SLOTS}

    _DAY_NAME_KEYS: frozenset = frozenset(
        {"Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"}
    )

    def _render_decorations(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        *,
        day_names: bool = True,
    ):
        """
        Render headers, footers, and day labels.

        Args:
            config: Calendar configuration
            coordinates: Layout coordinates
            day_names: Draw the weekday label row. A companion page
                borrows these coordinates for its header and footer but
                is not a calendar grid, so it asks for the chrome alone.
        """
        _hdr_ts = config.get_text_style("ec-header-text")
        _ftr_ts = config.get_text_style("ec-footer-text")
        _lbl_ts = config.get_text_style("ec-label")

        for key in sorted(coordinates):
            X, Y, width, height = coordinates[key]

            if key in self._HEADER_FOOTER_MAP:
                _, x_fn, anchor, prefix = self._HEADER_FOOTER_MAP[key]
                is_header = prefix.startswith("header")
                css = "ec-header-text" if is_header else "ec-footer-text"
                _ts = _hdr_ts if is_header else _ftr_ts
                self._draw_text(
                    x_fn(X, width),
                    Y + (height * 0.8),
                    self._page_text(getattr(config, f"{prefix}_text")),
                    _ts.font,
                    getattr(config, f"{prefix}_font_size"),
                    fill=_ts.color,
                    fill_opacity=_ts.opacity,
                    anchor=anchor,
                    css_class=css,
                )

            elif day_names and key in self._DAY_NAME_KEYS:
                self._draw_text(
                    X + width / 2,
                    Y + (height * 0.7),
                    key,
                    _lbl_ts.font,
                    _lbl_ts.size,
                    fill=_lbl_ts.color,
                    fill_opacity=_lbl_ts.opacity,
                    anchor="middle",
                    max_width=width,
                    css_class="ec-label",
                )

    # =========================================================================
    # Abstract method for subclasses
    # =========================================================================

    @abstractmethod
    def _render_content(
        self,
        config: CalendarConfig,
        coordinates: CoordinateDict,
        events: list,
        db: CalendarDB,
    ) -> tuple[int, list]:
        """
        Render visualization-specific content.

        Args:
            config: Calendar configuration
            coordinates: Layout coordinates
            events: Event list
            db: Database access instance

        Returns:
            Tuple of (overflow_count, list of OverflowEntry objects)
        """
        pass
