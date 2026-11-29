"""CSS colour arithmetic: parsing, contrast, and keeping an icon visible on a bar."""

from __future__ import annotations

from PIL import ImageColor


def color_to_rgb(value: str | None) -> tuple[int, int, int] | None:
    """Resolve a CSS colour to (r, g, b) ints; None for none, transparent or unknown.

    Accepts ``#rgb``, ``#rrggbb`` and every CSS colour name, in any case.
    """
    s = str(value or "").strip().lower()
    if not s or s in ("none", "transparent"):
        return None
    try:
        rgb = ImageColor.getrgb(s)
    except ValueError:
        return None
    return rgb[0], rgb[1], rgb[2]


def colors_equivalent(a: str | None, b: str | None) -> bool:
    """True when ``a`` and ``b`` resolve to the same RGB tuple.

    Returns False whenever either color is unknown to ``color_to_rgb`` —
    callers should treat the colors as distinct in that case to preserve
    existing rendering.
    """
    ra = color_to_rgb(a)
    rb = color_to_rgb(b)
    return ra is not None and rb is not None and ra == rb


def contrast_color(bg: str | None, *, dark: str = "black", light: str = "white") -> str:
    """Pick a foreground color (``dark`` or ``light``) that contrasts ``bg``.

    Uses the standard 0.2126 R + 0.7152 G + 0.0722 B luminance formula on the
    8-bit RGB values.  Unknown / transparent backgrounds default to ``dark``
    (same as picking against white).
    """
    rgb = color_to_rgb(bg)
    if rgb is None:
        return dark
    r, g, b = rgb
    luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return light if luminance < 128 else dark


def resolve_icon_on_bar(
    *,
    style_override: str | None,
    configured: str,
    bar_color: str,
) -> str:
    """Pick an icon color that won't disappear against its bar background.

    Precedence:
      1. ``style_override`` (a rule-engine explicit color) always wins.
      2. ``configured`` (the theme's icon:duration color) is used when set —
         unless it matches the bar color, in which case we swap to a
         contrasting color so the glyph stays visible.
      3. Bar color as a last resort, swapped to a contrasting color so the
         glyph never paints navy-on-navy.
    """
    if style_override:
        return style_override
    candidate = configured if configured else bar_color
    if colors_equivalent(candidate, bar_color):
        return contrast_color(bar_color)
    return candidate


def contrast_ratio(a: str | None, b: str | None) -> float | None:
    """WCAG contrast ratio of two colours (1 to 21), or None when either is unknown."""

    def luminance(rgb: tuple[int, int, int]) -> float:
        linear = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in (c / 255 for c in rgb)]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    first, second = color_to_rgb(a), color_to_rgb(b)
    if first is None or second is None:
        return None
    low, high = sorted((luminance(first), luminance(second)))
    return (high + 0.05) / (low + 0.05)
