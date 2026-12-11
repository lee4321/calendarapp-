"""Resolve a theme palette (a database palette name or an inline colour list) to colours."""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: What a sequence is when neither it nor any ``default`` names a palette.
BUILTIN_PALETTES: dict[str, str | list[str]] = {
    "month": "colorblind1",
    "fiscal": "paired",
    "group": "pastel1",
    "event": ["lightskyblue", "gold", "tomato", "springgreen", "plum", "khaki"],
}

#: ``palettes.views`` / ``timescale.views`` key of each command whose key is not the command name.
_VIEW_KEYS = {"mini": "mini_calendar", "mini-icon": "mini_calendar", "compactplan": "compact_plan"}


def view_block_key(view: str | None) -> str:
    """The ``views`` key (``palettes.views``, ``timescale.views``) of *view*, a command or view-block name."""
    return _VIEW_KEYS.get(view or "", view or "")


def effective_palettes(palettes: Any, view: str | None = None) -> Any:
    """*palettes* as *view* (a command or view-block name) sees it, every sequence filled in.

    Most specific first: the view's key, the view's ``default``, the shared key,
    the shared ``default``, the built-in.  A view that names a palette also
    drops the shared explicit colours for it.  In the result, ``default`` is
    set only when one palette was asked for across the board (or for this
    view's bars); it then equals ``event``, and views whose bars otherwise keep
    a fixed colour take it.  Safe to apply twice.
    """
    from config.theme_schema import PaletteSet, ViewPalettes

    over = getattr(palettes.views, view_block_key(view), None)
    if over is None:
        over = PaletteSet()
    elif not isinstance(over, PaletteSet):
        over = PaletteSet(default=over)

    values = {
        name: next(
            v
            for v in (getattr(over, name), over.default, getattr(palettes, name), palettes.default, builtin)
            if v is not None
        )
        for name, builtin in BUILTIN_PALETTES.items()
    }
    for explicit, name in (("month_colors", "month"), ("fiscal_period_colors", "fiscal")):
        replaced = getattr(over, name) is not None or over.default is not None
        values[explicit] = {**({} if replaced else getattr(palettes, explicit)), **getattr(over, explicit)}
    replaced = over.group is not None or over.default is not None
    values["group_colors"] = over.group_colors or ([] if replaced else palettes.group_colors)
    asked = any(v is not None for v in (over.event, over.default, palettes.default))
    return dataclasses.replace(palettes, **values, default=values["event"] if asked else None, views=ViewPalettes())


def apply_view_palettes(theme: Any, view: str | None) -> Any:
    """A copy of *theme* whose ``palettes`` are the ones *view* draws with."""
    return dataclasses.replace(theme, palettes=effective_palettes(theme.palettes, view))


def bar_group_colors(config: Any, events: Any, db: Any) -> dict[str, str]:
    """``resource group -> colour`` for views whose bars take a palette only when one is asked for.

    ``{}`` unless ``palettes.default`` or the view's override asks.  Groups
    take colours in sorted name order, wrapping; ungrouped sorts first.
    """
    palettes = effective_palettes(config.theme_v3.palettes)
    if palettes.default is None:
        return {}
    colors = resolve_palette(palettes.default, db)
    groups = sorted({(e.resource_group or "").strip() for e in events})
    return {g: colors[i % len(colors)] for i, g in enumerate(groups)} if colors else {}


def resolve_palette(palette: str | list[str] | None, db: Any) -> list[str]:
    """The colours of *palette*; ``[]`` for ``None``.  An unknown name raises ``ValueError``."""
    if palette is None:
        return []
    if isinstance(palette, list):
        return list(palette)
    found = db.get_palette(palette) if db is not None else None
    if not found:
        raise ValueError(f"palette '{palette}' not found")
    return list(found)


def event_colors(theme: Any, db: Any, fallback: str) -> list[str]:
    """``palettes.event`` resolved, or ``[fallback]`` when the palette is empty."""
    return resolve_palette(effective_palettes(theme.palettes).event, db) or [fallback]


def resolve_event_palette(config: Any, db: Any) -> list[str]:
    """Replace ``config.theme_v3.palettes.event`` with its colours, so code without a database reads a list."""
    theme = apply_view_palettes(config.theme_v3, None)
    colors = resolve_palette(theme.palettes.event, db)
    config.theme_v3 = dataclasses.replace(theme, palettes=dataclasses.replace(theme.palettes, event=colors))
    return colors


def _numbered(colors: list[str], count: int) -> dict[str, str]:
    """``{"01": colour, ...}`` for *count* entries, cycling a shorter list."""
    return {f"{i + 1:02d}": colors[i % len(colors)] for i in range(count)} if colors else {}


def _try(palette: str | list[str] | None, db: Any, what: str) -> list[str]:
    """``resolve_palette`` that warns and returns ``[]`` when the palette cannot be found."""
    try:
        return resolve_palette(palette, db)
    except (ValueError, AttributeError):
        logger.warning("palettes.%s: palette %r not found; using the built-in colours", what, palette)
        return []


def resolve_theme_palettes(config: Any, db: Any) -> None:
    """Resolve the theme's named palettes to the colours the grid views read.

    ``palettes.month`` and ``palettes.fiscal`` become the month and fiscal-period
    colour maps; colours the theme lists itself (``month_colors``, ``fiscal_period_colors``) win, ``palettes.group``
    the group colours and ``palettes.event`` a colour list.  A palette the
    database lacks falls back to the built-in colours.  The result replaces
    ``config.theme_v3`` so code without a database reads plain values.
    """
    from config.config import fiscalperiodcolors, monthcolors

    theme = apply_view_palettes(config.theme_v3, None)
    p = theme.palettes
    month = {**(_numbered(_try(p.month, db, "month"), 12) or monthcolors), **p.month_colors}
    fiscal = {**(_numbered(_try(p.fiscal, db, "fiscal"), 13) or fiscalperiodcolors), **p.fiscal_period_colors}
    group = p.group_colors or _try(p.group, db, "group")
    event = _try(p.event, db, "event")
    resolved = dataclasses.replace(p, month_colors=month, fiscal_period_colors=fiscal, group_colors=group, event=event)
    config.theme_v3 = dataclasses.replace(theme, palettes=resolved)
