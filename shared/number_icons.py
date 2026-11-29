"""Numbered duration icons, shared by every view.

Every duration is given a number from ``durations.number_duration_icons`` (a key
into ``ICON_SETS``).  With ``durations.replace_icons_with_numbers`` on, the
number also replaces the icon the event data names (kept in ``original_icon``
for the run details).  The events are rewritten once, before the view lays
anything out, so every renderer draws -- and the run details report -- the
number through the ordinary icon path.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

from shared.data_models import Event
from shared.item_order import sort_events

if TYPE_CHECKING:
    from config.config import CalendarConfig


def numbering_enabled(config: CalendarConfig) -> bool:
    """Whether durations get numbered icons instead of the icons their events name."""
    return bool(config.theme_v3.durations.replace_icons_with_numbers)


def number_duration_icons(events: list[Any], config: CalendarConfig, view: str) -> list[Any]:
    """Return *events* with every duration carrying its number icon.

    Durations (multi-day, non-milestone) are numbered in
    ``events.item_placement_order``, cycling through the icon list, so a
    duration keeps its number wherever the view draws it.  The number is
    ``number_icon``, set whether or not icons are being replaced, so a view
    with no room for a name can show it; with replacement on it also becomes
    the icon.  Other events are returned untouched.  Dicts and ``Event``
    objects are both accepted; inputs are never mutated.
    """
    from config.config import ICON_SETS

    icons = ICON_SETS.get(str(config.theme_v3.durations.number_duration_icons or ""), [])
    if not icons:
        return events
    replace = numbering_enabled(config)

    parsed = [Event.from_dict(e) if isinstance(e, dict) else e for e in events]
    numbered = [i for i, ev in enumerate(parsed) if ev.is_duration and not ev.milestone]
    by_position = {id(parsed[i]): i for i in numbered}
    order = sort_events([parsed[i] for i in numbered], config.theme_v3.events.item_placement_order)

    result = list(events)
    for n, ev in enumerate(order):
        i = by_position[id(ev)]
        icon = icons[n % len(icons)]
        original = events[i]
        if isinstance(original, dict):
            swapped = {"Icon": icon, "Original_Icon": original.get("Icon") or ""} if replace else {}
            result[i] = {**original, **swapped, "Number_Icon": icon}
        elif replace:
            result[i] = dataclasses.replace(original, icon=icon, original_icon=original.icon or "", number_icon=icon)
        else:
            result[i] = dataclasses.replace(original, number_icon=icon)
    return result
