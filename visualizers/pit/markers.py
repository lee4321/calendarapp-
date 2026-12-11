"""
PIT marker resolution + draw helpers.

There are two distinct glyphs per event in PIT:

* **Axis marker** — the glyph drawn *on the axis* where the leader
  line originates. PIT no longer supports DB icons on the axis; the
  axis marker is always a built-in shape:

    - ``circle``  for ordinary events
    - ``diamond`` for milestones (``event.milestone == True``)

  ``resolve_marker`` returns the ``MarkerSpec`` for the axis glyph and
  ``draw_marker`` paints it.

* **Box icon** — an optional DB icon in the event's duration bar
  (its icon zone), placed by :mod:`renderers.duration_bar` like any
  other bar's icon.

This module is the single source of truth for the axis glyph: the
renderer calls ``resolve_marker`` + ``draw_marker``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import drawsvg

from shared.data_models import Event
from shared.rule_engine import StyleResult

if TYPE_CHECKING:
    from config.config import CalendarConfig


# Built-in shapes recognized by draw_marker.
BUILTIN_SHAPES: frozenset[str] = frozenset(
    {
        "circle",
        "diamond",
        "square",
        "triangle",
        "star",
    }
)


@dataclass(frozen=True)
class MarkerSpec:
    """Resolved axis marker for one event.

    The axis marker is always a built-in shape — DB icons are rendered
    in the event's duration bar, never on the
    axis. ``kind`` is retained as ``"shape"`` to keep the dataclass
    shape stable for downstream consumers.
    """

    kind: str = "shape"  # always "shape" — retained for API stability
    shape: str = ""  # one of BUILTIN_SHAPES
    css_class: str = ""  # ec-pit-event-marker / ec-milestone-marker


def resolve_marker(
    event: Event,
    *,
    config: CalendarConfig | None = None,  # kept for signature stability
    icon_svg_map: dict[str, str] | None = None,  # ignored — axis uses shapes
    style_result: StyleResult | None = None,  # ignored — axis uses shapes
) -> MarkerSpec:
    """Pick the axis marker for one event.

    PIT axis markers are always built-in shapes:

      * ``diamond`` for milestones (``event.milestone == True``)
      * ``circle`` for ordinary events

    The ``config``, ``icon_svg_map``, and ``style_result`` parameters
    are retained for signature stability — callers may still pass them
    — but they no longer influence the axis glyph. DB icons now live
    in the event's duration bar.
    """
    is_milestone = bool(event.milestone)
    css = "ec-milestone-marker" if is_milestone else "ec-pit-event-marker"
    shape = "diamond" if is_milestone else "circle"
    return MarkerSpec(kind="shape", shape=shape, css_class=css)


def draw_marker(
    drawing,
    spec: MarkerSpec,
    x: float,
    y: float,
    *,
    size: float,
    color: str,
    strip_svg_wrapper=None,  # kept for signature stability; unused
) -> None:
    """Draw the axis marker (always a built-in shape) centered on (x, y)."""
    _draw_shape_marker(drawing, spec.shape, x, y, size, color, spec.css_class)


def _draw_shape_marker(
    drawing,
    shape: str,
    cx: float,
    cy: float,
    size: float,
    color: str,
    css_class: str,
) -> None:
    """Draw a built-in shape centered on (cx, cy)."""
    r = size / 2.0
    if shape == "circle":
        drawing.append(
            drawsvg.Circle(
                round(cx, 2),
                round(cy, 2),
                round(r, 2),
                fill=color,
                stroke="none",
                class_=css_class,
            )
        )
        return
    if shape == "square":
        drawing.append(
            drawsvg.Rectangle(
                round(cx - r, 2),
                round(cy - r, 2),
                round(size, 2),
                round(size, 2),
                fill=color,
                stroke="none",
                class_=css_class,
            )
        )
        return
    if shape == "diamond":
        # Rotated square — same area as the equivalent circle.
        pts = [
            (cx, cy - r),
            (cx + r, cy),
            (cx, cy + r),
            (cx - r, cy),
        ]
        d = "M " + " L ".join(f"{px:.2f},{py:.2f}" for px, py in pts) + " Z"
        drawing.append(drawsvg.Raw(f'<path d="{d}" fill="{color}" stroke="none" class="{css_class}"/>'))
        return
    if shape == "triangle":
        # Upward-pointing equilateral.
        pts = [
            (cx, cy - r),
            (cx + r * 0.866, cy + r * 0.5),
            (cx - r * 0.866, cy + r * 0.5),
        ]
        d = "M " + " L ".join(f"{px:.2f},{py:.2f}" for px, py in pts) + " Z"
        drawing.append(drawsvg.Raw(f'<path d="{d}" fill="{color}" stroke="none" class="{css_class}"/>'))
        return
    if shape == "star":
        # 5-point star.
        import math

        pts: list[tuple[float, float]] = []
        for i in range(10):
            angle = -math.pi / 2 + i * math.pi / 5
            radius = r if i % 2 == 0 else r * 0.4
            pts.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
        d = "M " + " L ".join(f"{px:.2f},{py:.2f}" for px, py in pts) + " Z"
        drawing.append(drawsvg.Raw(f'<path d="{d}" fill="{color}" stroke="none" class="{css_class}"/>'))
        return

    # Unknown shape: degrade to circle.
    drawing.append(
        drawsvg.Circle(
            round(cx, 2),
            round(cy, 2),
            round(r, 2),
            fill=color,
            stroke="none",
            class_=css_class,
        )
    )
