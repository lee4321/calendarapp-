# PIT: start-aligned callout boxes with straight leaders

Status: implemented (2026-12-11) with the recommended answers to the open questions

## Goal

Today the PIT view places each event's label box with labella, then centres the box on the
solved position (`pit.leader_label_anchor: center`). The box drifts away from its date, and
the leader runs at whatever angle joins the dot to the nearest point on the box's near edge.

The new behaviour:

1. **Start-aligned.** A box's leading edge sits on its event's date.
2. **Right-edge fallback.** When a box placed on its date would run past the right edge of the
   diagram, it is right-aligned to that edge instead.
3. **Straight leaders.** Every leader leaves the axis perpendicular and stays straight.
   - A start-aligned box: the leader meets its **lower-left corner** (the corner on the
     axis-facing edge, at the start-date end).
   - A right-aligned box: its date now falls inside the box, so the leader meets the lower edge
     at the date's position.

All rules are stated in axis-local terms so they hold for all four orientation × side cases:
`u` runs along the axis, `v` is distance away from the axis. "Left" means the start-date end
(`u` low), "right edge" means the far end of the axis, and "lower edge" means the axis-facing
edge (the bottom for boxes above a horizontal axis, the top for boxes below it, the left or
right edge for a vertical axis).

```
           ┌──────────────┐                     ┌──────────────┐
           │ Kick-off     │                     │ Go-live      │ ◄── right-aligned
           └──────────────┘                     └──────────────┘     to diagram edge
           │                                           │
   ────────●───────────────────────────────────────────●────────┤ axis end / right edge
        start date                               date near the end
  leader meets lower-left corner           leader meets lower edge at the date
```

## Why labella can't do this

Labella resolves overlaps by sliding boxes along the axis, which is exactly what rule 1 forbids.
A box that may not move along the axis can only avoid a neighbour by moving away from the axis,
so the placement becomes deterministic row packing, not a force solve. Labella stays available
as an option (see Configuration).

## Placement algorithm

New module `visualizers/pit/packing.py`, exposing `pack_pit_callouts(...)` with the same
signature as `layout_pit_callouts` and returning the same `CalloutPlacement` records, so the
renderer's drawing code is unchanged.

Per concrete side (`Side.BOTH` is still split by `partition_for_both`, one pass per side):

1. **Measure.** The width along the axis (`extent_u`) comes from the existing
   `_node_along_axis_extent` (text, inline date, label icon, padding). The depth (`extent_v`)
   comes from `_renderer_node_height`. Boxes keep their own widths; they are not forced to one
   size the way the timeline's packed mode does it.
2. **Anchor along the axis.**
   ```
   u_date  = pos_for_day(event.start)
   u_right = right edge of the diagram, in axis-local units
   u_left  = u_date                      if u_date + extent_u <= u_right
           = max(u_right - extent_u, u_min)   otherwise          (right-aligned)
   u_lead  = u_date                      (the leader always leaves the axis at the date)
   ```
   A box wider than the whole diagram hugs the left edge (`u_min`). Its date still falls inside
   it, so its leader is still straight.
3. **Order.** Process events **latest date first**. This is what keeps leaders clear of boxes
   (see the next section). Ties on the same date fall back to `events.item_placement_order`.
4. **Choose a row.** Rows are fixed. Row `r` has its near edge at `v0 + r * (extent_v + row_gap)`.
   Search from the axis outward and take the first row where **both** hold:
   - **(a)** the interval `[u_left, u_left + extent_u]`, widened by `box_gap`, is clear of every
     box already in row `r` *and* of every leader that passes through row `r` on its way to a
     box further out;
   - **(b)** this box's own leader at `u_lead` does not pass through any box in rows `0 … r-1`.

   There is no nudge along the axis, unlike the timeline's packer (its rule 4). A nudge would
   either break the alignment or slant the leader, so a blocked box always moves outward.
5. **Emit** a `CalloutPlacement` with `x_dot/y_dot` at `u_lead` on the axis and the box at
   `(u_left, v_near)`, converted to SVG with the same `axis_to_xy` / `perp_offset` helpers
   `timeline/packing.py` uses.

The PIT has no row cap today (labella stacks as deep as it needs), so the packer has none
either. The band stacks and today line already hug whatever depth the callouts reach.

### Why the order is latest-first

The default callout box is drawn at `fill_opacity: 0.25`, so a leader running behind a box shows
through it. The leader for a start-aligned box sits at the box's left edge. It crosses a nearer
box only if that box starts at or before the date and ends after it. Packing chronologically
puts the *earlier* box nearest the axis, and the next event's leader then cuts straight through
it:

```
chronological (bad)                    latest-first (good)

          ┌──── B ─────┐               ┌──── A ─────┐
          │            │               │            │
    ┌──── A ─────┐     │               └────────────┘
    │     │      │  B's leader         │     ┌──── B ─────┐
    └─────┼──────┘  crosses A          │     │            │
    │     │                            │     └────────────┘
 ───●─────●───                      ───●─────●───
    A     B                            A     B
```

Packed latest-first, every box nearer the axis starts later than the dates of the boxes beyond
it, so a leader at a box's left edge passes to the left of everything inside it. Rule 4(b) is a
safety net for the cases the ordering can't settle alone: right-aligned boxes, which start
earlier than their own date, and very wide boxes. It turns any remaining crossing into one more
row instead of a leader through a box. The result reads as a staircase that steps down toward
the axis from left to right.

### Same-day events

Two events on one date share a dot. The outer box's leader lies along the left edge of the inner
box, where it is drawn over that box's border. That reads as one bracket from the dot to both
boxes, and it is the recommended behaviour. The alternative is to offset the outer box by
`box_gap` so the leader shows as a separate line, which costs exact start alignment. That
choice is listed as open question 2.

## Leaders

`shared.callouts.leader_ends` already computes the right end point:
`end = (clamp(dot.x, x, x + w), near_edge)`.

- Start-aligned: `dot.x == x`, so the end is the lower-left corner.
- Right-aligned: `x < dot.x <= x + w`, so the end is the point on the lower edge straight above
  the dot.

Either way, `start` and `end` share their along-axis coordinate, so the leader is perpendicular
and straight. `leader_ends` needs no change, and the timeline, which shares it, is unaffected.

One refinement in the PIT renderer: the callout box has `corner_radius: 2` by default, and the
true lower-left corner lies outside the rounded outline. Where a leader lands exactly on the
corner (`end.u == x`), extend it `corner_radius` further away from the axis. It then runs into
the box's straight left side and meets the border cleanly, with no gap at the arc. Leaders that
land mid-edge are unaffected.

## Diagram right edge

> **Superseded (Dec 2026):** once every box became a fixed-length duration bar
> (`pit.box_length`), boxes right-aligned to the area edge ran visibly past the axis.
> The renderer now passes the axis ends as `label_bounds`, so boxes stay within the axis.

"Right edge of the diagram" means the **far end of the drawable area along the axis**
(`PITArea` x + w for a horizontal axis), less half the callout stroke so the border isn't
clipped. It does not mean the axis end, which is inset 4% (`_AXIS_INSET`). Using the area edge
gives late events about 4% more room before they flip to right-aligned, and the box can still
cover its own date. The packer receives this as `label_bounds=(area_lo, area_hi)`, in the same
form `timeline/packing.py` takes it. Open question 1 covers using the axis end instead.

## Configuration

```yaml
pit:
  placement: packed        # new; "packed" (this design) | "labella" (current behaviour)
  row_gap:   null          # new; clear space between rows. null → labella.layer_gap
  box_gap:   2.0           # new; clear space between boxes in one row
  leader_label_anchor: center   # labella only; ignored by packed
```

- Add `placement`, `row_gap`, and `box_gap` to `Pit` in `config/theme_schema.py`, and document
  them in the theme catalogue / USER_GUIDE.
- The first row clears `max(row_gap, scale.beside_height(...))`, the same floor labella gets
  today through `min_layer_gap`.
- Keeping `row_gap` falling back to `labella.layer_gap` means a theme that tuned that value (for
  example `project.yaml`'s `layer_gap: 30`) keeps its spacing when it switches to packed.
- Recommended default: `packed`, since this is the requested behaviour. Keep `labella`
  selectable for dense charts, mirroring `timeline.events.placement`.

## Code changes

| File | Change |
|---|---|
| `visualizers/pit/packing.py` (new) | `pack_pit_callouts`: the algorithm above, reusing `_node_along_axis_extent` / `_renderer_node_height` from `labella_adapter.py` and `partition_for_both`. |
| `visualizers/pit/renderer.py` | Choose `pack_pit_callouts` or `layout_pit_callouts` by `theme.pit.placement`. Pass `label_bounds` from `PITArea`. Apply the rounded-corner leader extension. |
| `config/theme_schema.py` | Add `Pit.placement`, `Pit.row_gap`, `Pit.box_gap`. |
| `tools/generate_demonstration_theme.py` | Emit the new keys, then regenerate `demonstration.yaml` (the dead-key guard requires every key to be consumed). |
| docs | USER_GUIDE PIT section and `docs/architecture/visualizers.md`. |

Not changed: `shared/callouts.py`, `shared/labella_layout.py`, and the timeline's packer. The
timeline's packer could later move onto the same shared core, but it has different rules
(fixed box size, nudging, missing-box icon), so unifying them is a separate change.

## Tests (`tests/test_pit_visualizer.py`, plus a new `tests/test_pit_packing.py`)

1. A lone mid-range event: `x_label == x_dot`, and the leader ends at `(x_label, y_label + h)`
   (primary) or `(x_label, y_label)` (secondary).
2. An event within one box-width of the end: `x_label + w == right edge`, the leader end x equals
   `x_dot`, and `x_label < x_dot`.
3. For every placement in every orientation × side combination: the leader start and end share
   their along-axis coordinate (straight and perpendicular).
4. Overlapping events at days 0/5/10: three rows, the latest nearest the axis, and no leader
   intersects any other box (a generic segment–rect check over all pairs).
5. A right-aligned box and an earlier narrow event that would sit under it: rule 4(b) pushes one
   of them outward, and no leader crosses a box.
6. No two boxes in a row overlap (including `box_gap`).
7. Same-day pair: the dots coincide, and the outer leader's x equals the inner box's left edge.
8. `placement: labella` still produces today's output, checked through the refcorpus PIT
   samples.
9. Vertical axis: the same assertions with `u`/`v` swapped (top edge = start, bottom edge =
   "right").

Refcorpus: PIT renders will change by design. Re-baseline after reviewing them (`render`, then
`check`).

## Open questions

1. **Right edge:** use the drawable area edge (recommended) or the axis end? The axis end
   matches the timeline's packer, but it wastes the inset.
2. **Same-day events:** share the leader along the inner box's edge (recommended), or offset
   the outer box by `box_gap`?
3. **Default:** make `packed` the PIT default (recommended), or opt-in per theme?
