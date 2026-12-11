"""Start-aligned PIT packing (``pit.placement: packed``)."""

from __future__ import annotations

import itertools
import re
from pathlib import Path

import arrow
import pytest
from band_helpers import set_fields
from test_pit_visualizer import _DummyDB, _make_config

from shared.callouts import leader_ends
from shared.data_models import Event
from shared.labella_layout import CalloutPlacement
from shared.orientation import Orientation, Side
from visualizers.pit.layout import PITLayout
from visualizers.pit.packing import pack_pit_callouts
from visualizers.pit.renderer import PITRenderer

ORIGIN = (50.0, 300.0)
LENGTH = 600.0
BOUNDS = (20.0, 680.0)  # drawable area along the axis, wider than the axis


def _pos(day: arrow.Arrow) -> float:
    """Day of 2026 → axis position, the year spread over the whole axis."""
    return (day.date() - arrow.get("20260101", "YYYYMMDD").date()).days * LENGTH / 365.0


def _ev(name: str, start: str) -> Event:
    return Event(task_name=name, start=start, end=start)


def _pack(tmp_path, events, *, direction=Orientation.HORIZONTAL, side=Side.PRIMARY, **fields):
    config = _make_config(tmp_path)
    if fields:
        set_fields(config, **fields)
    origin = ORIGIN if direction is Orientation.HORIZONTAL else (300.0, 50.0)
    return pack_pit_callouts(
        events,
        axis_origin=origin,
        axis_length=LENGTH,
        direction=direction,
        side=side,
        config=config,
        pos_for_day=_pos,
        label_bounds=BOUNDS,
    )


def _along(p: CalloutPlacement) -> tuple[float, float, float]:
    """(dot, box low, box high) along the axis."""
    if p.orientation is Orientation.HORIZONTAL:
        return p.x_dot, p.x_label, p.x_label + p.label_w
    return p.y_dot, p.y_label, p.y_label + p.label_h


def _across(p: CalloutPlacement) -> tuple[float, float]:
    """(near, far) distance of the box from the axis."""
    if p.orientation is Orientation.HORIZONTAL:
        a, b = abs(p.y_label - p.y_dot), abs(p.y_label + p.label_h - p.y_dot)
    else:
        a, b = abs(p.x_label - p.x_dot), abs(p.x_label + p.label_w - p.x_dot)
    return min(a, b), max(a, b)


def _crossings(placements) -> list[tuple[str, str]]:
    """(leader owner, box) pairs where a leader runs through another box."""
    out = []
    for p, q in itertools.permutations(placements, 2):
        if p.side is not q.side:
            continue
        dot, _, _ = _along(p)
        _, q_lo, q_hi = _along(q)
        if q_lo + 0.01 < dot < q_hi - 0.01 and _across(q)[1] <= _across(p)[0] + 0.01:
            out.append((p.event.task_name, q.event.task_name))
    return out


def _assert_straight(placements) -> None:
    for p in placements:
        ends = leader_ends((p.x_dot, p.y_dot), (p.x_label, p.y_label, p.label_w, p.label_h), p.side, p.orientation)
        i = 0 if p.orientation is Orientation.HORIZONTAL else 1
        assert ends.end[i] == pytest.approx(ends.start[i]), f"{p.event.task_name} leader slants"


def test_lone_box_starts_on_its_date_and_leader_meets_lower_left(tmp_path):
    for side in (Side.PRIMARY, Side.SECONDARY):
        (p,) = _pack(tmp_path, [_ev("Kick-off", "20260301")], side=side)
        assert p.x_label == pytest.approx(p.x_dot)
        ends = leader_ends((p.x_dot, p.y_dot), (p.x_label, p.y_label, p.label_w, p.label_h), side, p.orientation)
        near = p.y_label + p.label_h if side is Side.PRIMARY else p.y_label
        assert ends.end == pytest.approx((p.x_label, near))


def test_box_near_the_end_is_right_aligned_to_the_diagram_edge(tmp_path):
    (p,) = _pack(tmp_path, [_ev("A fairly long final milestone name", "20261220")])
    assert p.x_label + p.label_w == pytest.approx(BOUNDS[1])
    assert p.x_label < p.x_dot < p.x_label + p.label_w
    _assert_straight([p])


@pytest.mark.parametrize("direction", [Orientation.HORIZONTAL, Orientation.VERTICAL])
@pytest.mark.parametrize("side", [Side.PRIMARY, Side.SECONDARY, Side.BOTH])
def test_every_leader_is_straight(tmp_path, direction, side):
    dates = ["20260105", "20260110", "20260112", "20260401", "20260402", "20261101", "20261228"]
    events = [_ev(f"Event number {i}", d) for i, d in enumerate(dates)]
    placed = _pack(tmp_path, events, direction=direction, side=side)
    assert len(placed) == len(events)
    _assert_straight(placed)
    assert _crossings(placed) == []


def test_overlapping_events_stack_latest_nearest_without_crossings(tmp_path):
    events = [_ev("Alpha event", "20260301"), _ev("Bravo event", "20260304"), _ev("Charlie event", "20260307")]
    placed = {p.event.task_name: p for p in _pack(tmp_path, events)}
    assert [placed[n].layer for n in ("Charlie event", "Bravo event", "Alpha event")] == [0, 1, 2]
    for p in placed.values():
        assert p.x_label == pytest.approx(p.x_dot)
    assert _crossings(placed.values()) == []


def test_right_aligned_box_never_covers_a_leader(tmp_path):
    # The late box is right-aligned and reaches back over the earlier, short
    # event's date; one of them has to give way so no leader runs through it.
    events = [_ev("A very long right aligned milestone title here", "20261225"), _ev("Short", "20261120")]
    placed = _pack(tmp_path, events)
    late = next(p for p in placed if p.event.task_name != "Short")
    assert late.x_label + late.label_w == pytest.approx(BOUNDS[1])
    assert late.x_label < _pos(arrow.get("20261120", "YYYYMMDD")) + ORIGIN[0]
    assert _crossings(placed) == []
    # The short box opened a row *inside* the late one to keep its leader clear.
    short = next(p for p in placed if p.event.task_name == "Short")
    assert (short.layer, late.layer) == (0, 1)
    _assert_straight(placed)


def test_two_right_aligned_boxes_cross_at_most_once(tmp_path):
    # Both end on the edge and each covers the other's date, so whichever is
    # further out has its leader run through the nearer one: unavoidable,
    # and kept to that single crossing.
    events = [_ev("Event number 6", "20261228"), _ev("Event number 7", "20261230")]
    placed = _pack(tmp_path, events)
    assert len(_crossings(placed)) == 1
    _assert_straight(placed)


def test_boxes_sharing_a_row_keep_the_box_gap(tmp_path):
    dates = [f"202603{d:02d}" for d in range(1, 29, 3)]
    placed = _pack(tmp_path, [_ev(f"Item {d}", d) for d in dates], pit_box_gap=4.0)
    rows: dict[int, list[tuple[float, float]]] = {}
    for p in placed:
        rows.setdefault(p.layer, []).append((p.x_label, p.x_label + p.label_w))
    for spans in rows.values():
        for (_, hi), (lo, _) in itertools.pairwise(sorted(spans)):
            assert lo >= hi + 4.0 - 0.01


def test_same_day_events_share_the_dot(tmp_path):
    a, b = _pack(tmp_path, [_ev("First", "20260601"), _ev("Second", "20260601")])
    assert a.x_dot == b.x_dot == a.x_label == b.x_label
    assert {a.layer, b.layer} == {0, 1}


def test_row_gap_falls_back_to_labella_layer_gap(tmp_path):
    (p,) = _pack(tmp_path, [_ev("Solo", "20260601")], pit_labella_layer_gap=17.0)
    assert _across(p)[0] == pytest.approx(17.0)
    (q,) = _pack(tmp_path / "rg", [_ev("Solo", "20260601")], pit_labella_layer_gap=17.0, pit_row_gap=9.0)
    assert _across(q)[0] == pytest.approx(9.0)


def test_vertical_box_starts_at_its_date(tmp_path):
    (p,) = _pack(tmp_path, [_ev("Kick-off", "20260301")], direction=Orientation.VERTICAL)
    assert p.y_label == pytest.approx(p.y_dot)
    assert p.x_label > p.x_dot  # primary = right of a vertical axis


# ---------------------------------------------------------------------------
# Through the renderer
# ---------------------------------------------------------------------------


def _render(tmp_path, placement: str) -> str:
    config = _make_config(tmp_path)
    set_fields(config, pit_placement=placement)
    dates = ["20260115", "20260118", "20260601", "20261015", "20261222", "20261229"]
    events = [{"Task_Name": f"Event {i}", "Start": d, "End": d} for i, d in enumerate(dates)]
    PITRenderer().render(config, PITLayout().calculate(config), events, _DummyDB())
    return Path(config.outputfile).read_text(encoding="utf-8")


def _leader_xs(svg: str) -> list[tuple[float, float]]:
    out = []
    for d in re.findall(r'<path d="([^"]*)"[^>]*class="ec-callout-leader"', svg):
        xs = [float(x) for x in re.findall(r"([-0-9.]+) [-0-9.]+", d)]
        out.append((xs[0], xs[-1]))
    return out


def _box_xs(svg: str) -> list[float]:
    return [float(x) for x in re.findall(r'<rect x="([0-9.]+)"[^>]*ec-callout-box', svg)]


def _starting_on_a_leader(svg: str) -> int:
    """Boxes whose left edge sits on some leader's x."""
    xs = [first for first, _ in _leader_xs(svg)]
    return sum(any(abs(b - x) < 0.01 for x in xs) for b in _box_xs(svg))


def test_packed_render_draws_straight_start_aligned_leaders(tmp_path):
    svg = _render(tmp_path, "packed")
    leaders = _leader_xs(svg)
    assert len(leaders) == 6
    for first, last in leaders:
        assert first == pytest.approx(last, abs=0.01)
    # All but the right-aligned last box start on their leader.
    assert _starting_on_a_leader(svg) >= 5


def test_labella_placement_still_available(tmp_path):
    # Labella centres boxes on their dots, so none starts on its leader.
    assert _starting_on_a_leader(_render(tmp_path, "labella")) == 0
