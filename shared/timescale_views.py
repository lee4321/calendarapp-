"""Fold ``timescale.views`` into the timescale rows of the view being drawn.

The timescale is declared once and every view draws it, but text that reads
well in a table band can be wrong on an axis or a grid.  ``timescale.views``
holds text for one view; this module lays it over the rows when the theme
loads, so the renderers keep reading ``row.text`` and ``text.band_label``.

Per field, most specific first::

    views.<view>.units[<unit>] -> views.<view>.text -> row.text -> text.band_label
"""

from __future__ import annotations

import dataclasses
from typing import Any

from config.theme_schema import RowText, TextRole, TimescaleRow, TimescaleViews, ViewTimescale
from shared.palettes import view_block_key

_ROW_TEXT_FIELDS = tuple(f.name for f in dataclasses.fields(RowText))
#: Fields a view's ``text`` lays over ``text.band_label`` (a role has no rotation).
_ROLE_FIELDS = ("font", "size", "color", "opacity", "align")


def _over(top: RowText, under: RowText) -> RowText:
    """*top* laid over *under*: each field set in *top* wins."""
    return RowText(
        **{
            name: getattr(top, name) if getattr(top, name) is not None else getattr(under, name)
            for name in _ROW_TEXT_FIELDS
        }
    )


def _row(row: TimescaleRow, spec: ViewTimescale) -> TimescaleRow:
    text = _over(spec.text, row.text)
    unit = spec.units.get(row.unit)
    if unit is not None:
        text = _over(unit, text)
    return dataclasses.replace(row, text=text)


def _role(role: TextRole, text: RowText) -> TextRole:
    values = {name: getattr(text, name) for name in _ROLE_FIELDS if getattr(text, name) is not None}
    if not values:
        return role
    if "size" in values:
        # The view asked for one size: the role's per-paper sizes would otherwise beat it.
        values["size_by_paper"] = {}
    return dataclasses.replace(role, **values)


def apply_view_timescale(theme: Any, view: str | None) -> Any:
    """A copy of *theme* whose timescale rows (and ``text.band_label``) carry *view*'s text.

    ``timescale.views`` is emptied in the result, so applying it twice changes nothing.
    """
    ts = theme.timescale
    spec = getattr(ts.views, view_block_key(view), None)
    cleared = dataclasses.replace(ts, views=TimescaleViews())
    if spec is None:
        return dataclasses.replace(theme, timescale=cleared)
    timescale = dataclasses.replace(
        cleared,
        primary=[_row(r, spec) for r in ts.primary],
        secondary=[_row(r, spec) for r in ts.secondary],
    )
    text = dataclasses.replace(theme.text, band_label=_role(theme.text.band_label, spec.text))
    return dataclasses.replace(theme, timescale=timescale, text=text)
