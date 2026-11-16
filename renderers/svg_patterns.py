"""
SVG pattern decoration helpers.

The `patterns` DB table stores SVG tiles (350 named patterns) that
renderers tile across day boxes / cells via `<pattern>` defs. This module
owns the string surgery those defs need:

* `parse_svg_tile_size`   — tile dimensions from viewBox or width/height,
* `normalize_tile_scale`  — shrink-only auto-normalization factor,
* `colorize_pattern_svg`  — repaint the tile's ink in a rule's color,
* `extract_pattern_inner` — strip prolog/wrapper/Inkscape metadata,
* `scope_pattern_ids`     — prefix a tile's own ids so two cannot collide,
* `pattern_def_id`        — stable `pat-{name}-{color}` def id,
* `root_paint_attrs`     — root fill/stroke carried onto the tile wrapper,
* `pattern_def_xml`       — the complete `<pattern>` element.

Native tile sizes in the table span 16 pt to 1920 pt, so tiling every
pattern at its own size makes the large ones show one arbitrary crop of
the artwork rather than a repeating texture.  `normalize_tile_scale`
brings oversized tiles down to a common target; see its docstring for
the exact rule.

Every tile in the table is monochrome ink on transparent, but the ink is
declared in whatever form the tile's authoring tool emitted — a `fill`
attribute, an Inkscape `style="fill:…"`, a Serif `rgb(35,31,32)`, or
`currentColor` (which resolves against the `<pattern>` def, not the
element being filled, so it never picked up a rule's color).
`colorize_pattern_svg` normalizes all of those; see its docstring.

`BaseSVGRenderer._ensure_svg_pattern_def()` is the normal entry point for
renderers; the sheet generators in `ecalendar.py` call these functions
directly.
"""

from __future__ import annotations

import re

# DEFAULT_PATTERN_TARGET_SIZE lives in config.config so CalendarConfig can use
# it as a field default without importing this package (renderers/__init__
# imports svg_base, which imports config.config — the reverse edge is a cycle).
# Re-exported here because this module owns tile geometry.
from config.config import DEFAULT_PATTERN_TARGET_SIZE

__all__ = [
    "DEFAULT_PATTERN_TARGET_SIZE",
    "colorize_pattern_svg",
    "extract_pattern_inner",
    "normalize_tile_scale",
    "parse_svg_tile_size",
    "pattern_def_id",
    "pattern_def_xml",
    "pattern_is_recolorable",
    "root_paint_attrs",
    "scope_pattern_ids",
]


def parse_svg_tile_size(svg: str) -> tuple[float, float]:
    """
    Extract tile width and height from an SVG string.

    Tries viewBox first (most reliable), then falls back to width/height
    attributes.  Returns (20, 20) if nothing can be parsed.
    """
    m = re.search(r'viewBox=["\'][\d.]+ [\d.]+ ([\d.]+) ([\d.]+)["\']', svg)
    if m:
        return float(m.group(1)), float(m.group(2))
    mw = re.search(r'<svg[^>]+width=["\']([\d.]+)(?:px|pt)?["\']', svg)
    mh = re.search(r'<svg[^>]+height=["\']([\d.]+)(?:px|pt)?["\']', svg)
    if mw and mh:
        return float(mw.group(1)), float(mh.group(1))
    return 20.0, 20.0


def normalize_tile_scale(
    tile_w: float,
    tile_h: float,
    target_size: float | None = DEFAULT_PATTERN_TARGET_SIZE,
    extra_scale: float = 1.0,
) -> float:
    """
    Return the factor that normalizes a tile to *target_size*.

    Auto-normalization is **shrink-only**: a tile whose largest dimension
    exceeds *target_size* is scaled down to it, and a tile already at or
    below the target is left alone.  Upscaling is deliberately not done —
    the goal is to stop oversized tiles from swamping a cell, not to
    inflate the small ones that already read correctly.

    *extra_scale* is a manual multiplier applied on top of the normalized
    factor, so a theme can nudge the whole library finer or coarser
    without restating the target.

    A *target_size* of None or <= 0 disables normalization, leaving only
    *extra_scale*.
    """
    scale = 1.0
    largest = max(tile_w, tile_h)
    if target_size and target_size > 0 and largest > 0:
        scale = min(1.0, target_size / largest)
    if extra_scale and extra_scale > 0:
        scale *= extra_scale
    return scale


def extract_pattern_inner(svg: str) -> str:
    """
    Return the inner content of a pattern SVG, ready to embed inside a
    ``<pattern>`` element.

    Peels off the XML prolog, doctype, and outer ``<svg>`` wrapper, then
    removes Inkscape-specific metadata (``<sodipodi:namedview>``,
    ``<metadata>``, and any leftover ``inkscape:`` / ``sodipodi:``
    attributes).  Those declarations live on the source ``<svg>`` element,
    so once that element is gone the prefixed content is no longer in
    scope and would make the embedding document invalid XML.
    """
    inner = re.sub(r"<\?xml[^>]*\?>", "", svg)
    inner = re.sub(r"<!DOCTYPE[^>]*>", "", inner)
    inner = re.sub(r"<svg[^>]*>", "", inner, count=1)
    inner = inner.rsplit("</svg>", 1)[0]
    inner = re.sub(r"<sodipodi:namedview\b[^>]*/>", "", inner)
    inner = re.sub(
        r"<sodipodi:namedview\b[^>]*>.*?</sodipodi:namedview>",
        "",
        inner,
        flags=re.DOTALL,
    )
    inner = re.sub(r"<metadata\b[^>]*>.*?</metadata>", "", inner, flags=re.DOTALL)
    inner = re.sub(r"<metadata\b[^>]*/>", "", inner)
    inner = re.sub(r'\s+(?:inkscape|sodipodi):[a-zA-Z][\w-]*="[^"]*"', "", inner)
    inner = re.sub(r"\s+(?:inkscape|sodipodi):[a-zA-Z][\w-]*='[^']*'", "", inner)
    return inner.strip()


#: An ``id="…"`` declaration.  Empty values are skipped: they are already
#: invalid, and prefixing one would invent an id that nothing refers to.
_ID_DECL_RE = re.compile(r'\bid="([^"]+)"')

#: A same-document reference: ``url(#name)``, ``href="#name"`` or
#: ``xlink:href="#name"``.
_ID_REF_RE = re.compile(r'url\(\s*#([^)\s]+)\s*\)|(?:xlink:)?href="#([^"]+)"')


def scope_pattern_ids(inner: str, scope: str) -> str:
    """
    Prefix every id a tile declares with *scope*, and repoint the
    references that resolve to it.

    A tile's ids are authored as if it were its own document, but
    :func:`extract_pattern_inner` inlines its content into a shared
    ``<defs>``, so two tiles that use the same id collide.  The 112
    EMF-derived ``stars*`` tiles all carry ``defs2``, ``layer1``,
    ``base``, ``grid8``, ``metadata5`` and the empty hatch-base pattern
    ``EMFhbasepattern``, so a sheet showing 24 of them emits 24 copies of
    each.

    Today that is only invalid markup and not a wrong render, because no
    tile in the table references its own ids -- the colliding ones are
    inert leftovers.  The moment one does, though, a second copy would
    silently resolve to the first tile's element and paint the wrong
    thing with nothing to diagnose.  Scoping closes that off up front
    rather than after someone debugs it.

    Only references whose target is declared in this same tile are
    rewritten, so a reference out to the containing document (none ship
    today) still resolves.
    """
    local = set(_ID_DECL_RE.findall(inner))
    if not local:
        return inner

    def _declaration(m: re.Match[str]) -> str:
        return f'id="{scope}-{m.group(1)}"'

    def _reference(m: re.Match[str]) -> str:
        name = m.group(1) if m.group(1) is not None else m.group(2)
        if name not in local:
            return m.group(0)
        if m.group(1) is not None:
            return f"url(#{scope}-{name})"
        # Keep whichever spelling the source used (href / xlink:href).
        return m.group(0).replace(f"#{name}", f"#{scope}-{name}", 1)

    return _ID_DECL_RE.sub(_declaration, _ID_REF_RE.sub(_reference, inner))


#: A ``fill=`` / ``stroke=`` presentation attribute and its value.
_PAINT_ATTR_RE = re.compile(r'\b(fill|stroke)="([^"]*)"', re.IGNORECASE)

#: A ``fill:`` / ``stroke:`` declaration inside a ``style="…"`` attribute.
#: The lookbehind keeps the hyphenated properties out — ``fill-rule``,
#: ``fill-opacity``, ``stroke-width``, ``stroke-linejoin`` and friends have a
#: ``-`` rather than a ``:`` after the name, so they can never match anyway,
#: but the guard also stops a match starting mid-identifier.
_PAINT_STYLE_RE = re.compile(r'(?<![\w-])(fill|stroke)\s*:\s*([^;"}\s]+)', re.IGNORECASE)

#: Paint values that mean "draw nothing here", which must survive untouched:
#: repainting them would fill in shapes the artwork deliberately leaves
#: hollow.  ``inherit`` is left alone so it keeps resolving up the tree.
_UNPAINTED = frozenset({"none", "inherit", "transparent"})


def colorize_pattern_svg(svg: str, color: str | None) -> str:
    """
    Repaint a pattern tile's ink in *color*.

    Every tile in the ``patterns`` table is monochrome ink on transparent
    — a survey of all 350 finds exactly three ink values in use
    (``#000000``, ``#000`` and Serif's near-black ``rgb(35,31,32)``), and
    no tile mixes two.  So rather than matching a list of literals, this
    rewrites *every* paint declaration that draws something, in both the
    attribute form (``fill="…"``) and the ``style="fill:…"`` form that
    Inkscape and Serif exports use.

    ``currentColor`` is rewritten too.  Inside a ``<pattern>`` def it
    resolves against the def's own context rather than the element
    carrying ``fill="url(#pat-id)"``, so tiles declaring it used to
    render at the UA default regardless of the color a rule asked for.

    Values in :data:`_UNPAINTED` are left alone, so ``fill="none"`` keeps
    a shape hollow.  A tile that declares no paint at all inherits from
    the wrapper :func:`pattern_def_xml` emits.

    Note this flattens a tile to a single color by design.  Were a
    genuinely multi-color tile ever added to the table, it would need to
    opt out rather than be recolored.

    No-ops when *color* is None.
    """
    if not color:
        return svg

    def _attr(m: re.Match[str]) -> str:
        prop, value = m.group(1), m.group(2)
        if value.strip().lower() in _UNPAINTED:
            return m.group(0)
        return f'{prop}="{color}"'

    def _style(m: re.Match[str]) -> str:
        prop, value = m.group(1), m.group(2)
        if value.strip().lower() in _UNPAINTED:
            return m.group(0)
        return f"{prop}:{color}"

    result = _PAINT_ATTR_RE.sub(_attr, svg)
    return _PAINT_STYLE_RE.sub(_style, result)


#: A raster payload: an ``<image>`` element or an inline data URI.
_RASTER_RE = re.compile(r"<image\b|data:image/", re.IGNORECASE)


def pattern_is_recolorable(svg: str) -> bool:
    """
    Whether :func:`colorize_pattern_svg` can actually repaint this tile.

    False for a tile whose artwork is a raster image rather than vector
    geometry — the pixels carry their own color and no amount of ``fill``
    rewriting reaches them.  ``stars65`` is the only such tile in the
    shipped table (an embedded base64 PNG, which is also why it is by far
    the largest row at ~950 KB); it always renders in its baked-in black.

    Callers use this to tell a user why a pattern ignored their color,
    not to reject it: a raster tile still tiles correctly.
    """
    return not _RASTER_RE.search(svg)


def pattern_def_id(pattern_name: str, color: str | None) -> str:
    """Stable def id for a (pattern, color) pair: ``pat-{name}-{color}``."""
    safe_color = (color or "black").replace("#", "").replace(" ", "_")
    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", pattern_name)
    return f"pat-{safe_name}-{safe_color}"


#: The opening ``<svg …>`` tag of a tile.
_ROOT_TAG_RE = re.compile(r"<svg\b[^>]*>", re.IGNORECASE)

#: Root stroke geometry that outline art relies on and that is lost with the root.
_ROOT_STROKE_ATTRS = ("stroke-width", "stroke-linecap", "stroke-linejoin")


def _root_attr(root: str, name: str) -> str | None:
    m = re.search(rf'(?<![\w-]){re.escape(name)}="([^"]*)"', root)
    return m.group(1).strip() if m else None


def root_paint_attrs(raw_svg: str, color: str | None) -> list[str]:
    """
    Paint attributes to carry from a tile's root ``<svg>`` onto its wrapper.

    :func:`extract_pattern_inner` drops the root element, and with it the
    inheritable paint children rely on.  Stroke-art icons (the ``icon``
    table) declare ``fill="none"`` and ``stroke="currentColor"`` once on
    the root, so without this they would be filled solid.

    * root ``fill="none"`` -> ``fill="none"``; otherwise ``fill`` is the color;
    * a root ``stroke`` that paints (``currentColor`` included) ->
      ``stroke`` is the color (the root's own value when no color is
      requested), with the root's stroke width / cap / join.
    """
    m = _ROOT_TAG_RE.search(raw_svg)
    root = m.group(0) if m else ""
    attrs: list[str] = []
    fill = _root_attr(root, "fill")
    if fill is not None and fill.lower() == "none":
        attrs.append('fill="none"')
    elif color:
        attrs.append(f'fill="{color}"')
    stroke = _root_attr(root, "stroke")
    if stroke is not None and stroke.lower() not in _UNPAINTED:
        attrs.append(f'stroke="{color or stroke}"')
        for name in _ROOT_STROKE_ATTRS:
            value = _root_attr(root, name)
            if value is not None:
                attrs.append(f'{name}="{value}"')
    return attrs


def pattern_def_xml(
    pat_id: str,
    raw_svg: str,
    color: str | None,
    target_size: float | None = DEFAULT_PATTERN_TARGET_SIZE,
    extra_scale: float = 1.0,
    *,
    pad: float = 0.0,
    stagger: bool = False,
) -> str:
    """Build the complete ``<pattern>`` element for an SVG ``<defs>`` block.

    Tiles with ``patternUnits="userSpaceOnUse"`` so tile sizes are in
    document coordinates.  The tile is auto-normalized per
    :func:`normalize_tile_scale`: the artwork is wrapped in a scaling
    ``<g>`` and the pattern's reported width/height shrink by the same
    factor, so it keeps tiling seamlessly at the smaller size.

    The def id does not encode the scale, because *target_size* and
    *extra_scale* come from the config and are therefore constant across
    a single document — one pattern name resolves to one scale per
    drawing.  Pass distinct ids if that ever stops holding.

    The artwork is wrapped in a ``<g>`` carrying the paint that
    ``extract_pattern_inner`` strips with the root ``<svg>``; see
    :func:`root_paint_attrs` (``fill="none"`` and a root stroke are kept
    so outline icons are not filled solid).

    *pad* adds that much empty margin on every side of the artwork, so
    tiles that are drawn edge to edge do not touch.  *stagger* doubles
    the tile height and offsets the second row by half a tile width
    (brick layout); the artwork is defined once and ``<use>``d, so its
    ids stay unique.

    The tile's own ids are scoped to *pat_id* first, so two tiles that
    were authored with the same id do not collide once both are inlined
    into one ``<defs>``.
    """
    tile_w, tile_h = parse_svg_tile_size(raw_svg)
    inner = extract_pattern_inner(colorize_pattern_svg(raw_svg, color))
    # The def id is unique per (pattern, color), so it is the natural scope
    # for the tile's own ids once they land in a shared <defs>.
    inner = scope_pattern_ids(inner, pat_id)

    attrs = root_paint_attrs(raw_svg, color)
    cell_w = tile_w + 2 * pad
    cell_h = tile_h + 2 * pad
    if stagger:
        art_id = f"{pat_id}-art"
        art_attrs = [f'id="{art_id}"', f'transform="translate({pad:.6g} {pad:.6g})"', *attrs]
        half = cell_w / 2
        inner = (
            f"<g {' '.join(art_attrs)}>{inner}</g>"
            f'<use href="#{art_id}" x="{-half:.6g}" y="{cell_h:.6g}"/>'
            f'<use href="#{art_id}" x="{half:.6g}" y="{cell_h:.6g}"/>'
        )
        tile_w, tile_h = cell_w, 2 * cell_h
        attrs = []
    elif pad:
        attrs = [f'transform="translate({pad:.6g} {pad:.6g})"', *attrs]
        tile_w, tile_h = cell_w, cell_h

    scale = normalize_tile_scale(tile_w, tile_h, target_size, extra_scale)
    if scale != 1.0:
        # Merge into the single wrapper unless it already carries a transform.
        if any(a.startswith("transform=") for a in attrs) or stagger:
            inner = f'<g transform="scale({scale:.6g})">{inner}</g>'
        else:
            attrs.insert(0, f'transform="scale({scale:.6g})"')
        tile_w *= scale
        tile_h *= scale
    if attrs:
        inner = f"<g {' '.join(attrs)}>{inner}</g>"

    return (
        f'<pattern id="{pat_id}" x="0" y="0" '
        f'width="{tile_w:.6g}" height="{tile_h:.6g}" '
        f'patternUnits="userSpaceOnUse">'
        f"{inner}"
        f"</pattern>"
    )
