"""CSS colour arithmetic: parsing, contrast, and keeping an icon visible on a bar."""

from __future__ import annotations

# ─── Color helpers (named + hex → RGB → luminance) ──────────────────────────
# A small CSS-named-color → RGB table covering the values that turn up in the
# in-tree themes (palettes + theme.colors).  Anything outside this table that
# isn't a hex literal is treated as "unknown" — the contrast code then leaves
# the icon color alone, which preserves backward behaviour for exotic names.

NAMED_COLORS: dict[str, tuple[int, int, int] | None] = {
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "grey": (128, 128, 128),
    "gray": (128, 128, 128),
    "lightgrey": (211, 211, 211),
    "lightgray": (211, 211, 211),
    "darkgrey": (169, 169, 169),
    "darkgray": (169, 169, 169),
    "dimgrey": (105, 105, 105),
    "dimgray": (105, 105, 105),
    "slategrey": (112, 128, 144),
    "slategray": (112, 128, 144),
    "navy": (0, 0, 128),
    "midnightblue": (25, 25, 112),
    "blue": (0, 0, 255),
    "darkblue": (0, 0, 139),
    "steelblue": (70, 130, 180),
    "lightsteelblue": (176, 196, 222),
    "dodgerblue": (30, 144, 255),
    "deepskyblue": (0, 191, 255),
    "lightblue": (173, 216, 230),
    "powderblue": (176, 224, 230),
    "red": (255, 0, 0),
    "darkred": (139, 0, 0),
    "firebrick": (178, 34, 34),
    "tomato": (255, 99, 71),
    "coral": (255, 127, 80),
    "salmon": (250, 128, 114),
    "pink": (255, 192, 203),
    "gold": (255, 215, 0),
    "goldenrod": (218, 165, 32),
    "yellow": (255, 255, 0),
    "orange": (255, 165, 0),
    "darkorange": (255, 140, 0),
    "green": (0, 128, 0),
    "darkgreen": (0, 100, 0),
    "limegreen": (50, 205, 50),
    "mediumseagreen": (60, 179, 113),
    "springgreen": (0, 255, 127),
    "bisque": (255, 228, 196),
    "purple": (128, 0, 128),
    "darkmagenta": (139, 0, 139),
    "deeppink": (255, 20, 147),
    "mediumpurple": (147, 112, 219),
    "none": None,
    "transparent": None,
}


def color_to_rgb(value: str | None) -> tuple[int, int, int] | None:
    """Resolve a CSS color string to (r, g, b) ints; return ``None`` for unknown.

    Accepts ``#rgb``, ``#rrggbb``, and the named-color subset above.  Case
    insensitive; whitespace is stripped.
    """
    if not value:
        return None
    s = str(value).strip().lower()
    if not s:
        return None
    if s.startswith("#"):
        h = s[1:]
        if len(h) == 3:
            try:
                return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16))
            except ValueError:
                return None
        if len(h) == 6:
            try:
                return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
            except ValueError:
                return None
        return None
    return NAMED_COLORS.get(s)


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
