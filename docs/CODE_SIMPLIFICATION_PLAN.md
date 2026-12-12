# Code simplification plan

**Status:** proposed (2026-12-11), baseline `e99d96d7`. Nothing here has been implemented.

**Goal:** remove dead code, merge logic that is written more than once, and split
the functions that are hardest to follow, without changing rendered output except
where an item says so.

This follows `docs/archive/CONSOLIDATION_PLAN.md` and
`docs/BLOAT_REDUCTION_PLAN.md`. Those removed most literal copy-paste. What is
left is code stranded by the version-3.0 theme rewrite, the same decision made in
several places, and a few very large functions.

Line numbers refer to the baseline commit. Find the symbol by name if they have
moved. Line savings and effort are estimates.

---

## Baseline

| Measure | Value |
|---|---|
| App and tools Python (excluding tests and `vendor/`) | about 43,700 lines |
| Test suite | 2,060 passed, about 30 s |
| `CalendarConfig` | 78 fields |
| Unreachable functions and classes | 567 lines, of which about 550 are removable |
| Largest function | `_create_argument_parser`, 983 lines |
| Most complex function | `ecalendar.run`, 618 lines, cyclomatic complexity 133 |

## Summary

| Phase | Items | Benefit | Risk | Output change |
|---|---|---|---|---|
| 1. Bug fixes | 1.1–1.3 | Correct help and shading | Low | Only 1.3, if confirmed |
| 2. Dead code | 2.1–2.4 | About 550 lines | Low | None |
| 3. Small duplicates | 3.1–3.6 | About 300 lines | Low | Only 3.2 |
| 4. One style lookup | 4.1 | Removes a parallel API | Medium | None |
| 5. CLI structure | 5.1–5.2 | The two largest functions | Medium | None |
| 6. Long functions | 6.1–6.5 | Readability | Medium | None |
| 7. One rule matcher | 7.1–7.2 | One rule vocabulary | Higher | None intended |
| 8. Repository weight | 8.1–8.3 | Up to about 76 MB | Low | None |

Phases 1–3 can go in any order. Do phase 4 before phase 6, because both touch the
same renderers. Phases 7 and 8 need decisions first (see "Decisions needed").

## Rules for every phase

1. Branch from `main`, with one pull request per phase or smaller.
2. On the base commit, run `tools/refcorpus.sh render`. `output/` is gitignored, so
   without a fresh baseline every file is reported as EXTRA.
3. After the change, run `tools/refcorpus.sh check`. It must be byte-identical
   unless the item says otherwise. SVG attribute order counts as a difference.
4. Run the tests, ruff and ty (the `.githooks` pre-commit hook does all three).
5. Set `UV_NO_SYNC=1` for `uv run`, including through refcorpus. Pillow is built
   from source, and a sync replaces it and shifts all text.

Refcorpus covers SVG views in the `default` and `demonstration` themes only.
It does not cover Excel output, importers, CLI messages or custom themes; those
need tests.

---

## Phase 1: Bugs found during the review

### [ ] 1.1 `help gantt` and `help pit` omit the configurable values

`help weekly` prints 12 value sections; `help gantt` and `help pit` print none.
Both commands are missing from the hard-coded sets in `_print_subcommand_help`
(`cli/args.py:1316`).

**Change:** add them, preferably by deriving the sets from the parser's view
tuples so that a new view cannot be forgotten. Add a test that loops over every
SVG view.

### [ ] 1.2 Pattern help recommends theme keys the loader rejects

`ecalendar.py:340-341,354`, `cli/args.py:1426-1428` and the docstring at
`visualizers/sheets.py:1308` recommend top-level `day_box.*` and `hash_rules`.
The version-3.0 loader rejects both.

**Change:** recommend `weekly.day_box.hash_pattern`, and `style_rules` for per-day
patterns. Check the `hash_pattern_target_size` and `hash_pattern_scale` paths
against `config/theme_schema.py` before rewriting that line.

### [ ] 1.3 Merged day cells take shading from their first day only

In `_cells` (`renderers/timescale.py:439`), `single_day` tests
`(...).days >= 1`, which is always true. A merged cell (`every: 3`) covering
Thursday to Saturday is therefore unshaded, while one starting on Saturday is
fully shaded. The line came in with commit `13c8a7cd`.

**Change:** decide the intended behaviour first. The variable name suggests
`== 1`, which would leave merged cells unshaded and without day icons. This
changes output for themes that use `every:` on day rows.

---

## Phase 2: Dead code

A transitive scan of the app found no callers for the items below. "Tests" means
only tests use it, so those tests must be removed or moved to the live code path.

Keep `get_path` (`config/theme_paths.py`) and `_reset_caches_for_testing`
(`config/element_catalog.py`). The scan lists them, but they are test helpers.

### [ ] 2.1 Holiday "marks" in `renderers/timescale.py`

`if False:` at line 253 disables the feature (commit `36b425a6`). Remove:

- that block, the `Mark` dataclass (100) and `RowPlan.marks` (122)
- `"marks"` from the `RowPlan.kind` literal (115) and its branches (221, 743)
- `_marks_extent` (287), `_marks` (300), `draw_marks` (747), `_draw_mark_icon`
  (762), `_assign_date_rows` (770), `_draw_mark_dates` (796)

Update the docstrings at 739 and 884, which still mention marks. About 110–130 lines.

### [ ] 2.2 Shared and renderer helpers

| File | Symbol (line) | Used by |
|---|---|---|
| `shared/day_classifier.py` | `NonWorkdayStyle` (117), `NonWorkdayOverride` (127), `nonworkday_override` (135) | Nothing; replaced by `shared/holidays.resolve_day_styles` |
| `shared/rule_engine.py` | `is_empty` (104), `evaluate_band_segment` (834) | Tests |
| `shared/color_utils.py` | `colors_equivalent` (23), `contrast_color` (35), `resolve_icon_on_bar` (50) | Nothing |
| `shared/db_access.py` | `resolve_color_name` (663) | Dead `_resolve_color_list`; tests name it |
| `shared/db_access.py` | `sample_palette_n` (829) | Nothing |
| `shared/predecessors.py` | `parse_links` (109) | Tests |
| `shared/holidays.py` | `best_icon` (54) | Tests |
| `shared/span.py` | `side_of` (203) | Nothing |
| `shared/fiscal_calendars.py` | `period_count` (68, 166, 272) | Tests; see 3.3 |
| `renderers/svg_base.py` | `_tk_opacity_default` (154) | Nothing |
| `renderers/svg_base.py` | `_draw_icon_band_row` (1539) | Tests |
| `renderers/lines.py` | `draw_segments` (208) | Nothing |

### [ ] 2.3 Visualizer helpers

| File | Symbol (line) | Used by |
|---|---|---|
| `visualizers/blockplan/renderer.py` | `_resolve_color_list` (368), `_normalize_halign` (1478) | Nothing |
| `visualizers/compactplan/renderer.py` | `_row_y` (899) | Tests |
| `visualizers/excelblockplan.py` | `_resolve_excel_token` (73), `_col_for_day` (403) | Nothing |
| `visualizers/factory.py` | `available_types` (72) | Tests |
| `visualizers/gantt/renderer.py` | `_day_width` (337) | Tests |
| `visualizers/mini/renderer.py` | `_draw_day_cell` (378) | Tests |
| `visualizers/timeline/renderer.py` | `_event_date_font` (1563) | Nothing |

### [ ] 2.4 Values that are set but never read

- `config/config.py` fields: `maxrows` (124), `header_center_font_size` (224),
  `header_right_font_size` (225), `footer_center_font_size` (227),
  `footer_right_font_size` (228), `nonworkday_fill_color` (343)
- The assignments to them: `config/config.py:891-895` and
  `visualizers/weekly/renderer.py:387`. Keep the local `MaxRows`, which is used.
  `tests/test_duration_notes.py:70` also sets `maxrows`.
- `config/config.py:587-592`: `FederalHolidayColor`/`Alpha`,
  `CompanyHolidayColor`/`Alpha`, `hashlinecolor`
- `ecalendar.py:243`: `args.sanitize_atfiles`
- `ecalendar.py`: empty section banners and `if TYPE_CHECKING: pass`

---

## Phase 3: Small duplicates

### [ ] 3.1 Nine style-rule wrappers

Nine module-level helpers all return `role_styles.style_rules(config.theme_v3)`:
`_weekly_`, `_mini_` (twice: `mini/renderer.py` and `mini/day_styles.py`),
`_timeline_`, `_pit_`, `_gantt_` and `_blockplan_style_rules` (twice:
`blockplan/renderer.py` and `excelblockplan.py`), and compactplan's
`_resolve_style_rules`.

**Change:** call `style_rules` directly. In weekly, build one `StyleEngine` per
render instead of one per event (lines 1079, 1210, 1414). That is for clarity:
a rebuild was measured at 0.03 ms.

### [ ] 3.2 Mini-icon's copied cell background

`visualizers/mini_icon/renderer.py:46` copies `_draw_day_cell_background` from
`visualizers/mini/renderer.py:401`, but leaves out the `ec-cell` and `ec-day-box`
CSS classes.

**Change:** delete the override. **Output change:** mini-icon SVGs gain those
classes. The element catalog already lists `ec-day-box` for mini-icon. Refcorpus
should show only class differences in mini-icon files.

### [ ] 3.3 `ThirteenPeriodCalendar`

`shared/fiscal_calendars.py:200` repeats `_NRFBase` (93) almost line for line.

**Change:** subclass `_NRFBase` with `PATTERN = [4] * 13`. The base class must then:

- give the extra week of a 53-week year to period `len(PATTERN)`, not period 12
- cap the quarter at 4, because period 13 belongs to Q4
- treat only periods 1, 4, 7 and 10 as quarter starts; the current
  `(period_num - 1) % 3 == 0` test would wrongly include period 13

Add tests for period 13 in both 52-week and 53-week years.

### [ ] 3.4 Visible date range and date parsing

- About ten places choose `userstart or adjustedstart` themselves, and most also
  parse the result and swap reversed dates. They are: `excelblockplan.py` 424, 730,
  962; `candybar/visualizer.py:44`; `mini/visualizer.py:39`;
  `compactplan/renderer.py:135`; `gantt/renderer.py:330`;
  `blockplan/renderer.py:241`; `timeline/renderer.py` 678, 937.
- There are five private date parsers: `_to_date` (`gantt/renderer.py:123`),
  `_parse_date` (`compactplan/renderer.py:879`), `_parse_event_date`
  (`excelblockplan.py:923`) and `_safe_day` (`timeline/packing.py:479`,
  `timeline/renderer.py:1642`).
- `compute_visible_days` (`excelblockplan.py:418`) overlaps
  `date_utils.visible_days` (317).

**Change:** add `display_range(config)` and one tolerant parser to
`shared/date_utils.py`. Compare how each parser handles bad input first: some
return `None` and others a fallback date.

### [ ] 3.5 Importer loop

`import_file` in `importers/import_events.py:691` and
`importers/import_specialdays.py:281` is 87% the same. `normalize_row` (256 and
157) is also similar.

**Change:** move the loop to `importers/common.py` and pass in the row transform
and insert steps. About 70 lines. Cover `--replace`, `--skip-errors` and rollback
with tests, since refcorpus does not exercise importers.

### [ ] 3.6 Repeated draw calls in `_draw_swimlanes`

`visualizers/blockplan/renderer.py:750` (246 lines) contains eight nearly
identical draw calls in four pairs.

**Change:** compute the duration and event sections' top and bottom first, then
make one pair of calls. Keep the current order, which differs when events are on
top, because SVG order decides what overlaps.

---

## Phase 4: One style lookup

### [ ] 4.1 Retire `_tk()`

Renderers read the same theme role through two APIs: `self._tk("text:x")`, which
returns a dict, and `config.get_*_style("ec-x")`, which returns a typed object.
Code such as `tk.get("font") or style.font` falls back from one to the other.
There are 44 `_tk` and 50 `get_*_style` call lines.

**Evidence:** 4,080 comparisons of the two paths found no differences. They
covered both built-in themes and the no-theme default at four paper settings.
Custom themes were not compared, but both paths read the same role object.

**Change:** keep the typed objects and convert one visualizer per commit. Then
delete `_tk`, `_populate_tokens` (`renderers/svg_base.py:125`), `TOKENS` and
`TokenStyle`.

**Watch for:**

- A fallback is only redundant when both sides name the same role. Check each pair.
- `box` tokens carry `pattern*`, and `icon` tokens carry `stroke_width` and
  `stroke_opacity`. The style dataclasses lack these and need them added first.
- `or` also skips `0` and `""`, so check numeric fields.

---

## Phase 5: CLI structure

### [ ] 5.1 Split `ecalendar.run()`

`ecalendar.py:155` handles every command in one chain of `if args.command ==`
blocks. Its own comment suggests a handler map.

**Change:** give each command a handler function, with a command-to-handler table,
in a new module under `cli/`. Keep the order of setup and checks before dispatch.

The six sheet commands (`fontsheet`, `iconsheet`, `countersheet`, `patternsheet`,
`colorsheet`, `palettesheet`) share a sequence: filter, check for no matches,
choose the output path, generate, print. Give them one helper. All except
`patternsheet` also validate pagination. Preserve exit codes and messages.

### [ ] 5.2 Split `_create_argument_parser`

`cli/args.py:331` is 983 lines. `--paginate`, `--columns`, `--rows` and `--sized`
are each defined four times, and `--outputfile` nine times.

**Change:** add `_add_pagination_args()` and `_add_output_arg()`, following the
existing `_add_content_filter_args()`, then one builder function per command
group. Pass the help text and defaults in, because they vary. Save `--help` for
every command before and after, and compare.

---

## Phase 6: Long functions

Complexity is cyclomatic complexity as reported by radon.

### [ ] 6.1 `build_segments` (`shared/timeband.py:64`, 237 lines, complexity 65)

Use one function per unit behind a lookup table, and accept `TimescaleRow`
directly. That also removes `_band_dict` (`renderers/timescale.py:359`), whose
docstring says it goes once `timeband` takes rows.

### [ ] 6.2 Timeline and PIT `_render_content`

`visualizers/timeline/renderer.py:207` (328 lines, complexity 43) and
`visualizers/pit/renderer.py:125` share axis geometry, fitting the band stack to
its content, and drawing vertical fills and lines. Extract those three parts only.

### [ ] 6.3 `_draw_lane_events` (`visualizers/blockplan/renderer.py:1126`, 241 lines, complexity 55)

Separate measuring and packing from drawing. Do this after 3.6.

### [ ] 6.4 Compactplan `_render_content` (`visualizers/compactplan/renderer.py:126`, complexity 48)

Split it into setup, layout and drawing steps.

### [ ] 6.5 Lower priority

`_build_style_result` (`shared/rule_engine.py:501`, complexity 53) and `_coerce`
(`config/theme_loader.py:181`, complexity 42) have many branches, but each does
one job. Split them only when changing them for another reason.

---

## Phase 7: One rule matcher

### [ ] 7.1 Event matching

Four pieces of code decide whether a rule matches an event:

| Matcher | Used for | Complexity |
|---|---|---|
| `_matches_event_fields` (`shared/rule_engine.py:403`) | `style_rules` | 48 |
| `icon_rule_matches` (`shared/icon_band.py:44`) | `icon_rules` | 31 |
| `_event_matches_lane` (`visualizers/blockplan/renderer.py:411`) | Swimlane `match:` | 34 |
| `shared/select_match.py` | Dict contexts | – |

They name the same criteria differently:

- `task_name` or `task_contains`
- `resource_group`, or `resource_groups` and `groups`
- `wbs` or `wbs_prefixes`

`event_type` also differs in meaning: event/duration in two matchers, and
milestone/duration/task in the icon band.

**Change:**

1. Write tests that record what each matcher does now, including substring versus
   prefix matching, letter case, lists and empty values.
2. Translate the lane and icon keys into `select` when the theme loads, so that
   existing themes keep working.
3. Switch lanes and icons to the shared matcher, then delete the old ones.

### [ ] 7.2 Day matching

`_matches_day_context` (`shared/rule_engine.py:333`) and `day_rule_matches`
(`shared/day_classifier.py:76`) both test day criteria. Merge them using the same
approach as 7.1.

---

## Phase 8: Repository weight

### [ ] 8.1 `docs/StyleElementGuide.html` (7.75 MB)

It is generated by `tools/generate_style_element_guide.py`. Stop tracking it and
document the command, or keep it on purpose as a published guide. Deleting it
does not shrink the existing git history.

### [ ] 8.2 Fonts

112 of 135 fonts (68.7 of 78.5 MB) are not named by tracked Python code, themes,
shell scripts or the user guide. Users may name them in their own themes, so
removal could break those themes. This has been open since item 0.5 of the bloat
plan.

### [ ] 8.3 Finished plans

Move these to `docs/archive/`: `docs/BLOAT_REDUCTION_PLAN.md` (mostly done, and it
names deleted files) and the three root files `Theme_Phase0_Findings.md`,
`Theme_Schema_Mapping.md` and `Theme_Simplification.md` (1,288 lines in total). Carry over anything still open.

---

## Decisions needed

| Item | Question | Recommendation |
|---|---|---|
| 1.3 | How should a merged cell that includes a weekend or holiday look? | Leave it unshaded unless every day in it is a non-workday |
| 3.2 | May mini-icon SVGs gain the missing CSS classes? | Yes |
| 7.1 | Keep the old lane and icon keys, or reject them? | Keep accepting them and translate on load |
| 8.1 | Keep tracking the generated guide? | No |
| 8.2 | Are the unreferenced fonts a supported feature? | Keep them until decided |

## Leave alone

- **PIT and timeline placement code.** The labella adapters and packers share
  names, but the algorithms differ.
- **`tools/icon_pattern_gallery.py`.** Its copy of `renderers/svg_patterns.py` is
  deliberate, because the script runs standalone. A test detects drift.
- **Splitting `renderers/svg_base.py`.** At 1,733 lines it is large but cohesive.
  Splitting it would mostly move code around.

## How the findings were produced

The review used an AST scan for transitively unreferenced symbols, similarity
scans (pylint and AST), radon, a script comparing the two style lookups, and
reading the code. The dead-code scan matches names, so search for each symbol
again before deleting it. Refcorpus was not run, because nothing was changed.
