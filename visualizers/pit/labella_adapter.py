"""
PIT labella adapter — events → placed callouts.

The layout skeleton (Force/Renderer invocation, Side.BOTH partitioning,
placement records) lives in `shared/labella_layout.py`. This module
supplies the PIT-specific parts:

* box sizing: every event gets the same standard duration bar,
  ``pit.box_length`` long and as thick as its rows of text,
* the `PIT_MAX_EVENTS_PER_SIDE` density cap with a logged WARNING —
  over-budget layouts still render,
* placement post-processing: re-anchoring the label along the axis
  (`pit_leader_label_anchor`) and rewriting leader paths so they start
  and end with straight perpendicular stubs (`pit_leader_*_stub`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import replace

import arrow

from config.config import CalendarConfig
from renderers.duration_bar import bar_appearance, bar_rows
from shared.data_models import Event
from shared.duration_bar import bar_height
from shared.labella_layout import (
    CalloutPlacement,
)
from shared.labella_layout import (
    layout_callouts as _layout_callouts_shared,
)
from shared.orientation import Orientation, Side

logger = logging.getLogger(__name__)

__all__ = [
    "PIT_MAX_EVENTS_PER_SIDE",
    "PITPlacement",
    "layout_pit_callouts",
]

# The PIT renderer consumes the shared placement record; the historical
# name is kept because the renderer and tests import it.
PITPlacement = CalloutPlacement

# Density safety cap from §10 of the plan. Above this, labella's Force
# can struggle to converge; we emit a WARNING but still render so the
# user can see what they asked for.
PIT_MAX_EVENTS_PER_SIDE: int = 80


def pit_bar_thickness(config: CalendarConfig) -> float:
    """Height of an event's duration bar: what its rows of text need (no style rule applied)."""
    style = bar_appearance(config, None, config.theme_v3.boxes.duration.fill).style
    return bar_height(bar_rows(config, "pit"), style)


def _node_along_axis_extent(event: Event, config: CalendarConfig, direction: Orientation) -> float:
    """Return the value passed as `Node.width` to labella: the box's extent **along** the axis.

    Every box is the same: ``pit.box_length`` long, one bar thick.  Bars always
    run across the page, so on a vertical axis the thickness is the along-axis extent.
    """
    if direction is Orientation.HORIZONTAL:
        return float(config.theme_v3.pit.box_length)
    return _renderer_node_height([event], config, Orientation.HORIZONTAL)


def _renderer_node_height(events: Sequence[Event], config: CalendarConfig, direction: Orientation) -> float:
    """Per-layer extent perpendicular to the axis.

    Horizontal → the bar's thickness, at least ``pit.labella.node_height``.
    Vertical   → ``pit.box_length``.
    """
    if direction is Orientation.HORIZONTAL:
        return max(pit_bar_thickness(config), config.theme_v3.pit.labella.node_height)
    return float(config.theme_v3.pit.box_length)


def _re_anchor_and_stub(
    placements: list[CalloutPlacement],
    config: CalendarConfig,
    direction: Orientation,
) -> list[CalloutPlacement]:
    """PIT post-pass over shared placements: re-anchor labels.

    Re-anchoring: labella reserves space centered on each node's
    currentPos, but its renderer reports the box origin (n.x / n.y) at
    currentPos itself — i.e. the leading edge. Shifting the box back onto
    currentPos ("center") makes the drawn geometry match labella's
    overlap model, so boxes that labella placed without collision
    actually render without collision.
    """
    anchor = config.theme_v3.pit.leader_label_anchor

    out: list[CalloutPlacement] = []
    for p in placements:
        x_label, y_label = p.x_label, p.y_label
        # Re-anchor along the axis. Horizontal → shift x; vertical → y.
        if direction is Orientation.HORIZONTAL:
            if anchor == "center":
                x_label -= p.label_w / 2.0
            elif anchor == "end":
                x_label -= p.label_w
        else:
            if anchor == "center":
                y_label -= p.label_h / 2.0
            elif anchor == "end":
                y_label -= p.label_h

        out.append(replace(p, x_label=x_label, y_label=y_label))
    return out


def layout_pit_callouts(
    events: Sequence[Event],
    *,
    axis_origin: tuple[float, float],
    axis_length: float,
    direction: Orientation,
    side: Side,
    config: CalendarConfig,
    pos_for_day: Callable[[arrow.Arrow], float],
    min_layer_gap: float = 0.0,
) -> list[PITPlacement]:
    """Return labella-placed PIT callouts for the given events.

    Args:
        events: Single-day events to place. Empty input → empty output.
        axis_origin: (x, y) where labella's idealPos=0 maps. For
            horizontal: left end of the axis. For vertical: top end.
        axis_length: Length of the axis in SVG units.
        direction: HORIZONTAL or VERTICAL.
        side: PRIMARY, SECONDARY, or BOTH. BOTH partitions events
            chronologically into alternating sides and runs labella
            twice with opposing directions.
        config: Supplies font names/sizes and labella tuning.
        pos_for_day: Maps an arrow Date to a 1-D axis position in
            [0, axis_length].
        min_layer_gap: Floor on the axis-to-first-row gap: the room the
            timescale's rows beside the axis take.

    Returns:
        List of PITPlacement records. For BOTH, primary placements
        first, then secondary.
    """

    def _warn_over_cap(side_events: Sequence[Event], concrete_side: Side) -> None:
        if len(side_events) > PIT_MAX_EVENTS_PER_SIDE:
            logger.warning(
                "PIT: %d events on %s side exceeds soft cap of %d; labella may not converge cleanly.",
                len(side_events),
                concrete_side.value,
                PIT_MAX_EVENTS_PER_SIDE,
            )

    placements = _layout_callouts_shared(
        events,
        axis_origin=axis_origin,
        axis_length=axis_length,
        orientation=direction,
        side=side,
        pos_for_day=pos_for_day,
        node_width=lambda ev: _node_along_axis_extent(ev, config, direction),
        node_height=lambda evs: _renderer_node_height(evs, config, direction),
        density=float(config.theme_v3.pit.labella.density),
        layer_gap=max(float(config.theme_v3.pit.labella.layer_gap), float(min_layer_gap)),
        on_side_events=_warn_over_cap,
    )
    return _re_anchor_and_stub(placements, config, direction)
