# Standard duration bar: specification and plan

Status: **approved and built**. Weekly, blockplan, timeline and compactplan
draw the standard bar; gantt was dropped from scope (section 1). Phase 8 removed
`--includenotes`.

Sources: `durationbars.png` (variants; its proportions are not to scale),
`DurationBarZones.xlsx` (zones), and the review answers. Where they differ, the
later answer wins.

## 1. Goal and scope

A duration bar shows the most information it can while everything on it stays
visible and legible. One shared mechanism draws multi-day activities in:

| View | Orientation |
|---|---|
| weekly | horizontal |
| timeline | horizontal and vertical |
| blockplan | horizontal |
| compactplan | horizontal |

Not included: PIT (it has no duration bars and keeps skipping multi-day
events), excelblockplan, mini, mini-icon, candybar and text-mini.

Candybar counts as one of the mini views.

**Gantt keeps its own bars.** What a standard bar would show is already in the
gantt's task table. The conversion was built, reviewed and reverted. Gantt is
unchanged, including its progress line through the middle of the bar (the move to
the bottom edge was only needed to clear bar content) and `gantt.bar_height`.
There is no `gantt.bar_rows`; a theme that sets it is rejected.

Postponed to separate work:

- Progress indication: `ShowProgress`, `boxes.progress`, the progress fill and
  what the percentage measures.
- Overdue highlighting (a date-relative style rule and an as-of date).

## 2. Zones

Percentages are **preferred starting widths** of the bar's length. A stacked
pair counts as one column.

### Two rows

Order along the bar: column 1/2, zone 3, zones 7/8, zone 4, column 5/6.

| Zone | Content | Position | Width | Alignment |
|---|---|---|---|---|
| 1 | continuation arrow, starts before the range | top | 5% | left middle |
| 2 | start date | bottom | 5% | left middle |
| 3 | icon | both rows | 5% | centered |
| 4 | WBS | both rows | 5% | centered |
| 5 | continuation arrow, ends after the range | top | 5% | right middle |
| 6 | end date | bottom | 5% | right middle |
| 7 | name | top | 80% | centered |
| 8 | notes | bottom | 80% | centered |

### One row

Order along the bar: 1, 2, 3, 7, 4, 5, 6.

| Zone | Content | Width | Alignment |
|---|---|---|---|
| 1 | continuation arrow, starts before the range | 5% | left middle |
| 2 | start date | 5% | centered |
| 3 | icon | 5% | centered |
| 4 | WBS | 5% | centered |
| 5 | end date | 5% | centered |
| 6 | continuation arrow, ends after the range | 5% | right middle |
| 7 | name | 70% | centered |

Zones 5 and 6 hold different content in the two layouts.

### Content rules

- Notes are the events table's `Notes` field. With no notes, zone 8 stays empty
  and the name stays in zone 7. The name never wraps.
- WBS is not rotated relative to the other text. It is squeezed, never truncated.
- Dates are never truncated or changed in value.
- An empty zone gives its width to zones 7 and 8. The 1/2 and 5/6 columns free
  their width only when both zones are empty.
- A zone that needs more than its preferred width first takes unused width from
  zones 7 and 8.
- Continuation arrows appear only when the activity extends past the range.

## 3. Sizing

- Minimum font size for all bar text is **7pt**.
- Squeezing is horizontal along the text and never changes its height. The floor
  is **70%** of natural width.
- A theme that sets a bar text size below 7pt is rejected with an
  error.
- Arrows and icons are at least 7pt high.
- Each view derives bar height from font size and row count: about 9pt for one
  row and 17–18pt for two.

## 4. Fitting

Each bar, and each weekly segment, is fitted to its own length. A level is used
only when the one before it does not fit.

| Step | Two rows | One row |
|---|---|---|
| Level 1 | everything fits at natural width | same |
| Level 2 | squeeze all content, down to 70% | same |
| Level 3 | truncate name and notes | truncate name |
| Level 4 | drop zone 4 (WBS) | drop zone 4 |
| Level 5 | drop zones 2 and 6 (dates) | drop zones 2 and 5 (dates) |
| Level 6 | drop zones 7 and 8; center the number icon | drop zone 7; center the number icon |
| Level 7 | drop zones 1 and 5 (arrows) | drop zones 1 and 6 (arrows) |
| Below 7 | place the icon alone | same |

Before squeezing:

1. Zones borrow unused width from zones 7 and 8.
2. Dates are reformatted by removing leading zeros (`02/09` to `2/9`).
   The theme's field order, month style and year never change.

Level 3:

- Cut at a word boundary and add an ellipsis. At least 40% of the original
  **width** must remain. Then squeeze, down to 70%.
- Name and notes share one squeeze factor.
- A one-word name cannot be truncated and moves to Level 4.
- One squeeze factor applies to everything in the bar.
- After Level 4 or 5 frees width, fitting retries the text
  untruncated first, so freed width restores text before anything else is lost.

**The notes give way before the name.** If Levels 1–5 cannot keep both, they run
again without the notes. Everything else comes back, including a WBS or dates
dropped while trying to keep the notes. The name is dropped only if it still does
not fit. The bar keeps two rows, with the second row's text empty, and the
details document reports that the notes were left off to keep the name. Notes
that can stay still outrank the WBS and dates.

WBS is also dropped before Level 4 if it cannot fit at 7pt and 70% after
borrowing width.

Level 6 shows the number icon even when `replace_icons_with_numbers` is false.

Below Level 7, an icon wider than the bar is centered on it. The
layout reserves the icon's space so neighbors do not overlap it.

### Choices made while building the fitting logic

- Borrowing works both ways. When the name and notes are short of room, side
  zones give up preferred width they are not using, before anything is squeezed.
- Beside a name or notes, a side zone is never more than 6pt wider than its
  contents. Without this, 5% of a very long bar leaves wide gaps between the
  start date and icon and between the WBS and end date.
- 2pt of padding inside each end and 2pt between columns are never squeezed.
- An icon on its own uses no padding, so it extends past the bar only when it is
  longer than the bar at 70% squeeze. It is then drawn at natural width.
- A bar with no icon and no number icon can end up with nothing on it.

### Rows

- `bar_rows` selects one or two rows.
- A two-row bar that does not fit **vertically** falls back to one row. If one
  row does not fit either, it is overflow.

## 5. Vertical orientation (timeline)

- The start date is at the **top**.
- Zones run top to bottom in the same order as left to right, except that the
  icon (zone 3) and WBS (zone 4) trade places. Top to bottom: before arrow,
  start date, WBS, name and notes, icon, end date, after arrow. Read
  bottom-to-top, the icon then comes ahead of the name.
- Text reads bottom-to-top, so the name is left of the notes.
- The before arrow points up and the after arrow points down, using the existing
  `continuation.icon_before` / `icon_after` pairs.
- Fitting is the same, with the bar's height as its length.

## 6. Weekly segments

- Every segment is offered the same name, notes, icon, WBS and both dates.
- The before arrow appears only on the first segment of the activity and the
  after arrow only on the last, each only when the activity leaves the range.
- Each segment is fitted separately, so a short one may show less.
- The row count is chosen once for the whole activity.

## 7. Theme

| Key | Meaning |
|---|---|
| `durations.bar_rows` | 1 or 2 |
| `<view>.bar_rows` | optional per-view override |
| `durations.replace_icons_with_numbers` | existing; stays on by default |
| `durations.number_duration_icons` | existing; number icon set |
| `boxes.duration` | existing bar box style |
| `text.event_name`, `text.event_notes`, `text.duration_date` | existing text roles |

- `bar_rows` defaults to 1, which matches today's default of notes off.
- Add `text.duration_wbs` for WBS text.
- Add `durations.zone_widths`, so themes can change the preferred
  percentages. Defaults are the tables in section 2.
- `durations.show_icons` and `durations.dates.show_start` /
  `show_end` still apply. A zone that is switched off is empty.
- Bar dates use `durations.dates.format` in every view. Timeline
  uses `events.date.format` today.

Phase 2 added `durations.bar_rows`, `<view>.bar_rows`, `text.duration_wbs`
and `durations.zone_widths`. No view reads them until it is converted.

The 7pt check covers the four bar text roles (including `size_by_paper`),
`durations.dates.font_size` and style rules that resize those roles. Every
number icon set is accepted, including those that share icons with gantt's link
families.

The default theme shows both bar dates. Icons keep the theme's size in both
layouts.

Color: style rules come first. Without a match, the current group colors and WBS
grouping still apply.

A bar text color may be `auto`: black or white, whichever contrasts more with the
bar. It is accepted in the four bar text styles, `durations.name_color`,
`durations.dates.color` and style rules aimed only at those text styles. Where
one of those styles draws text that is not on a bar, `auto` means the style's
built-in color. Other text styles reject it. The default theme sets `auto` for
all four.

Each bar text zone takes its color, with its font, size and opacity, from its
text style: `text.event_name`, `text.event_notes`, `text.duration_wbs` and
`text.duration_date`. `durations.name_color` and `durations.dates.color`
override it for the name and the dates, and a style rule overrides both. Bar
text is not recolored for contrast, so a theme with dark bars sets light text.

A theme's arrow or icon color is swapped for black or white when its contrast
with the bar is below 3:1. A style rule's icon color is used as given. The
`boxes.duration` icon outline is not drawn around icons inside a shared bar.

### Keys that may be retired

Review each during its view's phase. Remove those the shared bar
makes meaningless, since themes may not carry dead keys. `gantt.bar_height`
stays, since gantt does not draw the standard bar.

Phase 5 retired `compact_plan.duration_line_width` and
`compact_plan.duration_date_column_ratio`.

Phase 4 retired the whole `timeline.durations` block (`box_width`, `box_height`
and `icon_column_ratio`).

`blockplan.duration_bar_height` was retired in phase 3: a bar's height comes from
its text sizes and row count. A theme that still sets it is rejected.

## 8. Notes on single-day events

`--includenotes` is gone. The view's `bar_rows` decides whether single-day events
show notes: 2 shows them and 1 does not. Single-day events do not use zones or
compression.

- **Weekly:** an event with notes takes two day box rows. Without two free rows
  together it falls back to one, as a duration bar does: the notes are left off
  and the details document says so. With no free row it overflows.
- **Blockplan:** notes are drawn under the event's name.
- **Timeline:** callouts show notes and are sized for them. Before phase 8 they
  showed notes whether or not the flag was given, so at the default of one row
  they now show none.
- **PIT:** follows the same rule, using `pit.bar_rows` or the shared value.
- **Gantt:** no change; notes are a column of its table.

## 9. Number icons

- Every duration is assigned a number before layout, whether or not icon
  replacement is on, so a fallback number matches across views.
- Numbers come from `durations.number_duration_icons`, in
  `events.item_placement_order`.
- The icon sets repeat once used up (`darksquare` has 50). The
  details document reports a repeated number that is used to identify a bar.
- A number shown because a bar cannot fit its content is treated like overflow.
- Gantt dependency links keep their own families
  (`gantt.marks.link_ref_icon_families`) and their own numbering code. Only gantt
  has off-page link markers.
- Every number icon set is accepted, even one that shares icons with the gantt
  link families.

## 10. Details document

Every event that passes the filters is listed, drawn or not. These are reported
as exceptions:

- truncated or dropped content (Level 3 and above)
- a number icon substituted for lack of space
- a fallback from two rows to one, including the lost notes
- an icon extending past its bar
- a bar that does not fit at all

Squeezing and date reformatting alone are not reported.

`renderers.duration_bar.bar_exceptions` produces these entries.
`repeated_number` reports a repeated number only where the bar's name is gone,
so the number is what identifies it.

## Sample sheet

`uv run python tools/duration_bar_sheet.py` draws the variants, each compression
step and vertical bars to `output/durationbar_sheet/sheet.svg`.

## Blockplan

- A row is never shorter than one row of bar text plus `duration_row_gap` (or 5%
  of the row when unset). Bars in rows past the lane section's height are not
  drawn and are reported as having no height left.
- `duration_row_gap` is the least space between stacked bars.
- Row packing reserves the room an icon takes when it reaches past a short bar.
- Bar rows come from `bar_rows`, which also decides notes on single-day events.

## Timeline

- Bars take `boxes.duration` for their fill opacity and outline, like every
  standard bar. `line:duration_bar` now styles only the connector lines.
- Bar dates follow `durations.dates` (format and the show switches);
  `events.date.format` still formats callouts and holiday marks.
- Lanes stack outward from the axis. Each takes the theme's rows while it fits on
  the page, and one row otherwise. A lane that still does not fit is not drawn:
  its connector ends in the missing icon, as before.
- Lane packing reserves the room an icon takes when it reaches past a short bar.
- Bar rows come from `bar_rows`, which also decides notes in callouts.

## Compactplan

- Bars are boxes, no longer thick lines. A style rule's `fill` colors a bar and
  its `stroke` the outline.
- Rows alternate above and below the axis. `timescale.axis.padding` is the gap
  from the axis to the nearest bar's edge.
- From one row to the next is the row's tallest bar plus 1.5pt, or
  `compact_plan.lane_spacing` when that is more.
- The chart is sized to its content, so rows have no height limit and every bar
  takes the theme's row count.
- Back-to-back bars share a row. Row packing reserves the room an icon takes when
  it reaches past a short bar.
- Milestone stems are drawn under the bars. Pennants, icons and labels are drawn
  above them, and stems are long enough that a label's descenders clear the top
  row.
- The key's bar swatches in the details document are unchanged; its continuation
  symbols still come from `continuation`.

## Weekly

- A bar takes day box rows: one per row of bar text, or more if a style rule
  enlarges the text past them. The rows must be free together on every day of
  the activity. Two rows fall back to one; with no free row the activity
  overflows, marked on its first day as before.
- A two-row bar keeps two rows even for an activity without notes.
- Continuation arrows compare the activity with the calendar's first and last
  visible days. Before this, an activity starting or ending on a hidden day
  inside the calendar got an arrow.
- Without a style rule, bars take `boxes.duration.fill`. An activity that is not
  active (draft, on hold and so on) is faded whole.
- Corner rounding follows `weekly.bar_corner_radius`, or
  `boxes.duration.corner_radius` when it is unset. The default theme sets 2pt for
  weekly only.
- A shortfall is reported once per activity, saying how many weekly pieces have
  it.

## 11. Plan

Each phase passes the tests, `ruff` and `ty`. Before a phase, render the
reference corpus (`tools/refcorpus.sh render`). Afterwards, run
`tools/refcorpus.sh check` and confirm that only the expected views changed.

| Phase | Work | Verified by |
|---|---|---|
| 1 | Shared fitting engine: content and box size in, layout and level out. No drawing. | A test per level for both layouts, empty zones, borrowing, date reformatting, WBS and one-word names |
| 2 | Shared SVG drawing in both orientations, theme keys, strict loader checks, regenerated demonstration theme | Geometry and theme loader tests; a sample sheet of the variants for visual review |
| 3 | Blockplan, and number assignment for every duration. Moved ahead of timeline because turning on bar dates overlapped its old drawing | Blockplan and number tests |
| 4 | Timeline, horizontal and vertical (its current bar layout is the closest) | Timeline tests; visual review |
| 5 | Compactplan, including taller bars, packing and key marks in the details document | Compactplan and details tests |
| 6 | Weekly overhaul: segments, arrows and the one-row fallback | Multi-week, hidden-weekend and overflow tests |
| 7 | Withdrawn: gantt keeps its own bars | |
| 8 | Remove `--includenotes`; apply `bar_rows` to single-day notes, including PIT; update the option catalog, gallery, style guide and user guide | Removed-flag and CLI tests |

Details reporting (section 10) is built with each view, using shared exception
types added in phase 2. Phase 8 also adds a test that every filtered event is
listed in the details document.

### Risks

- Taller bars mean fewer bars per page, especially in compactplan (5pt today)
  and blockplan (8pt). Expect more overflow on dense charts.
- At 5% preferred widths, dates on short bars depend on borrowing from the name
  zones.
- Rendered output changes in every converted view, so each needs a new reference
  baseline.
