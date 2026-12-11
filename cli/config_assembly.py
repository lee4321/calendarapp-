"""
CalendarConfig assembly from parsed CLI arguments.

Bridges argparse Namespace -> CalendarConfig: logging setup, argument
application (including the post-theme override re-application pass),
header/footer template-variable expansion, status/weekend-day parsing,
and database open/validation.
"""

from __future__ import annotations

import dataclasses
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import arrow

from cli.errors import ConfigError, DatabaseError
from config.config import CalendarConfig
from config.theme_paths import set_path
from shared.db_access import CalendarDB

if TYPE_CHECKING:
    from argparse import Namespace

logger = logging.getLogger(__name__)


def replace_template_vars(config: CalendarConfig, text: str) -> str:
    """
    Replace bracket-style template variables in header/footer/watermark text.

    This is the single expansion point for all user-supplied text fields so
    that every slot (headerleft, headercenter, footerright, watermark, …)
    behaves identically.  It must be called *after* ``calc_calendar_range()``
    has populated ``config.adjustedstart`` and ``config.adjustedend``.

    Supported variables:
        [now]       — current datetime (YYYY-MM-DD HH:mm)
        [date]      — current date (YYYY-MM-DD)
        [startdate] — config.adjustedstart (first rendered calendar day)
        [enddate]   — config.adjustedend   (last rendered calendar day)
        [events]    — config.events        (database path description)

    ``[page]`` and ``[pages]`` are left untouched here: the page total is
    not known until the view plans its pages, so the renderer fills them
    in as it draws each page (``BaseSVGRenderer._page_text``).

    Called by:
        _apply_text_options() — which is itself called from run() after
        calc_calendar_range() has resolved the adjusted date boundaries.

    Args:
        config: Calendar configuration (must have adjustedstart/adjustedend set)
        text: Text containing bracket-delimited template variables

    Returns:
        Text with all recognised variables substituted; unrecognised tokens
        are left intact.
    """
    now = arrow.now()
    replacements = {
        "[now]": now.format("YYYY-MM-DD HH:mm"),
        "[date]": now.format("YYYY-MM-DD"),
        "[startdate]": str(config.adjustedstart),
        "[enddate]": str(config.adjustedend),
        "[events]": str(config.events),
    }

    for var, value in replacements.items():
        text = text.replace(var, value)

    return text


def _configure_logging(verbose: int, quiet: bool) -> None:
    """
    Set the root logging level and format for the entire run.

    Calling this once immediately after argument parsing ensures that every
    module-level logger (renderers, layout engine, db_access, …) inherits
    the correct level without each module needing its own configuration.

    Level mapping:
        --quiet          → ERROR   (only fatal messages)
        default (0 -v)   → WARNING
        -v  (verbose=1)  → INFO
        -vv (verbose=2)  → INFO    (extended format: LEVEL: module: message)
        -vvv(verbose≥3)  → DEBUG   (extended format)

    Called by:
        run() immediately after argparse.parse_args().

    Args:
        verbose: Verbosity count from --verbose / -v flags (0 = default).
        quiet:   True when --quiet is set; forces ERROR level regardless of verbose.
    """
    if quiet:
        level = logging.ERROR
    elif verbose >= 3:
        level = logging.DEBUG
    elif verbose >= 1:
        # -v and -vv both log INFO; -vv adds logger names (format below).
        level = logging.INFO
    else:
        level = logging.WARNING

    logging.basicConfig(
        level=level,
        format="%(levelname)s: %(message)s" if verbose < 2 else "%(levelname)s: %(name)s: %(message)s",
    )


# Views whose parsers register --durations (opt in) instead of --nodurations
# (opt out): the mini family — candybar included, it reuses the mini day-style
# engine — paints a duration across a run of day cells and buries the
# single-day marks under it, so it defaults to single-day events and
# milestones only.  Keep in step with _durations_optin_views in cli/args.py.
_DURATIONS_OPTIN_COMMANDS = frozenset({"mini", "mini-icon", "text-mini", "candybar"})

# Simple one-to-one CLI → config assignments for layout/content options of the
# mini, candybar, timeline, PIT, fiscal and run-details groups.  Decoration
# (colours, shading, icons, ticks, leaders, watermark, ...) is theme-only and
# has no CLI option.  One row per option:
# (args attribute, config attribute, kind).
#
# kind:
#   "value"   — argparse default is None; assign when the user passed a value.
#               store_true/store_false actions whose default is None also use
#               this kind: the attribute is non-None only when given.
#   "enable"  — store_true with default False; set the config field True.
#   "disable" — store_true with default False; set the config field False.
#
# Every row is applied in _apply_args_to_config(), after the theme is loaded, so an
# explicit CLI value always beats a theme value for the same setting.  A target
# written ``theme:<path>`` is a value in the theme (``candybar.row_height``).
_CLI_CONFIG_OVERRIDES: tuple[tuple[str, str, str], ...] = (
    # Mini calendar
    ("mini_columns", "mini_columns", "value"),
    ("mini_rows", "mini_rows", "value"),
    # Run details (every visualization)
    ("details_md", "theme:details.markdown.enable", "enable"),
    ("no_details_md", "theme:details.markdown.enable", "disable"),
    ("icons", "theme:details.icons.enable", "enable"),
    ("no_icons", "theme:details.icons.enable", "disable"),
    ("csv", "theme:details.csv.enable", "enable"),
    ("no_csv", "theme:details.csv.enable", "disable"),
    # Candybar
    ("candybar_row_height", "theme:candybar.row_height", "value"),
    ("candybar_cell_width", "theme:candybar.cell_width", "value"),
    ("candybar_max_rows_per_page", "theme:candybar.max_rows_per_page", "value"),
    # Fiscal
    ("fiscal_year_offset", "theme:fiscal.year_offset", "value"),
)


def _apply_cli_config_overrides(args: Namespace, config: CalendarConfig) -> None:
    """
    Apply every explicitly-given CLI option in _CLI_CONFIG_OVERRIDES to config.

    Options the user did not pass are left untouched, so config defaults and
    theme-set values survive.  Idempotent — safe to call both before the theme
    is applied and again afterwards to restore CLI precedence.
    """
    direction = getattr(args, "direction", None)
    if direction:
        # One axis direction for every axis view; it lives in the theme's timescale block.
        axis = dataclasses.replace(config.theme_v3.timescale.axis, orientation=direction)
        timescale = dataclasses.replace(config.theme_v3.timescale, axis=axis)
        config.theme_v3 = dataclasses.replace(config.theme_v3, timescale=timescale)
    for arg_name, target, kind in _CLI_CONFIG_OVERRIDES:
        if kind == "value":
            val = getattr(args, arg_name, None)
            if val is None:
                continue
        elif getattr(args, arg_name, False):  # "enable" / "disable"
            val = kind == "enable"
        else:
            continue
        if target.startswith("theme:"):
            config.theme_v3 = set_path(config.theme_v3, target[len("theme:") :], val)
        else:
            setattr(config, target, val)


def _apply_content_filters(args: Namespace, config: CalendarConfig) -> None:
    """
    Transfer the shared content-filter flags into *config*.

    The config side of ``cli.args._add_content_filter_args()`` and the one
    place the event filters are wired, for every subcommand that registers
    them: the SVG views and text-mini (through _apply_args_to_config), and
    excelblockplan and exportdata (called directly from run()).  A flag the
    subcommand does not register reads as its default.

    ``--empty`` overrides the rest: no events, no durations, and not
    milestones-only.

    Args:
        args:   Namespace from argparse.parse_args().
        config: CalendarConfig instance to populate (mutated in-place).
    """
    config.includeevents = not getattr(args, "noevents", False)
    # Most views take durations by default and opt out with --nodurations.
    # The mini family spreads a duration over a run of day cells and hides the
    # single-day marks beneath it, so those views show single-day events and
    # milestones only, and durations are opt-in via --durations.
    if getattr(args, "command", None) in _DURATIONS_OPTIN_COMMANDS:
        config.includedurations = bool(getattr(args, "durations", False))
    else:
        config.includedurations = not getattr(args, "nodurations", False)
    config.milestones = getattr(args, "milestones", False)
    config.WBS = getattr(args, "WBS", config.WBS)
    config.country = getattr(args, "country", None)
    config.status_filter = _parse_status_filter(getattr(args, "status", None))

    if getattr(args, "empty", False):
        logger.info("Creating empty calendar (no events)")
        config.includeevents = False
        config.includedurations = False
        config.milestones = False


def _apply_args_to_config(
    args: Namespace,
    config: CalendarConfig,
    paper_sizes: dict[str, tuple[float, float]],
) -> None:
    """
    Transfer parsed CLI argument values into the CalendarConfig dataclass.

    Separating this mapping from run() keeps the entry-point readable and
    makes it straightforward to unit-test config wiring in isolation.  Each
    section below handles a logical group of related settings:

    Sections handled
    ────────────────
    1. Database source       → config.events  (description string for SVG metadata)
    2. Weekend style         → config.weekend_style
    3. Month display         → config.include_month_name
    4. Week numbers          → config.include_week_numbers
    5. Layout toggles        → header, footer, margin, overflow, shrink flags
    6. Paper size/orientation→ case-insensitive lookup; sets config.pageX/pageY;
                               raises ConfigError on unknown size
    7. Display options       → today-shading, notes; event filters (events,
                               durations, milestones, WBS, status, country,
                               --empty) via _apply_content_filters
    8. Simple field overrides→ mini / candybar / timeline / PIT / fiscal
                               options via _CLI_CONFIG_OVERRIDES (applied only
                               when explicitly given, after the theme loads)
    9. Fiscal calendar type  → type string + per-period colour flag
    10. Week number mode     → ISO vs. custom-anchor

    Called by:
        run() for all calendar-visualizer subcommands, after the database and
        paper-size list have been loaded but before calc_calendar_range().

    Args:
        args:        Namespace from argparse.parse_args().
        config:      CalendarConfig instance to populate (mutated in-place).
        paper_sizes: Dict of ``{name: (width_pts, height_pts)}`` from the DB.

    Raises:
        ConfigError: If the requested paper size is not found in paper_sizes.
    """
    # Data source description
    config.events = f"(database: {args.database})"

    # Weekend style
    config.weekend_style = getattr(args, "weekends", config.weekend_style)
    _wd = getattr(args, "weekend_days", None)
    if _wd:
        config.weekend_days = _parse_weekend_days(_wd)

    # Month display
    if getattr(args, "monthnames", False):
        config.include_month_name = True
    # Week numbers (weekly, mini, mini-icon, text-mini)
    if getattr(args, "weeknumbers", False):
        config.include_week_numbers = True
        config.mini_show_week_numbers = True
    if getattr(args, "week_number_mode", None):
        config.week_number_mode = args.week_number_mode
        config.mini_week_number_mode = args.week_number_mode
    if getattr(args, "week1_start", ""):
        config.week1_start = args.week1_start
        config.mini_week1_start = args.week1_start
        config.week_number_mode = "custom"
        config.mini_week_number_mode = "custom"
        config.include_week_numbers = True
        config.mini_show_week_numbers = True

    # Layout options
    config.include_header = getattr(args, "header", False)
    config.include_footer = getattr(args, "footer", False)
    config.include_margin = getattr(args, "margin", False)

    # Shrink SVG to content bounding box.
    # compactplan and candybar always shrink by default (candybar is a narrow
    # centered strip that otherwise leaves large blank margins); other views
    # require --shrink.
    shrink_default = getattr(args, "command", None) in ("compactplan", "candybar")
    config.shrink_to_content = getattr(args, "shrink", False) or shrink_default
    config.embed_data = getattr(args, "embed_data", False)

    # Paper size and orientation
    paper_name = getattr(args, "papersize", config.papersize)
    if paper_name not in paper_sizes:
        # Try case-insensitive lookup for backward compatibility
        name_map = {k.lower(): k for k in paper_sizes}
        lower_name = paper_name.lower()
        if lower_name in name_map:
            paper_name = name_map[lower_name]
        else:
            available = ", ".join(sorted(paper_sizes.keys()))
            raise ConfigError(f"Unknown paper size: '{args.papersize}'. Available sizes: {available}")

    dims = paper_sizes[paper_name]
    if getattr(args, "orientation", "portrait") == "portrait":
        config.pageX, config.pageY = dims
    else:
        config.pageY, config.pageX = dims
    config.papersize = paper_name
    config.orientation = getattr(args, "orientation", config.orientation)

    # Display options, then the event filters shared with excelblockplan and
    # exportdata.
    _apply_content_filters(args, config)

    # Mini / candybar / timeline / PIT / fiscal simple field overrides —
    # table-driven so the post-theme re-apply pass uses the identical list.
    _apply_cli_config_overrides(args, config)

    if getattr(args, "fiscal", None):
        config.fiscal_calendar_type = args.fiscal


def _apply_text_options(args: Namespace, config: CalendarConfig) -> None:
    """
    Map CLI header/footer text arguments into CalendarConfig, and expand the
    template variables in the theme-supplied watermark text and image path.

    Each non-empty text field is passed through replace_template_vars() so
    that tokens like ``[startdate]`` and ``[enddate]`` are expanded using the
    date boundaries that calc_calendar_range() has already written into config.
    This function must therefore be called *after* calc_calendar_range().

    Fields mapped (CLI arg → config attribute):
        --headerleft            → config.header_left_text
        --headercenter          → config.header_center_text
        --headerright           → config.header_right_text
        --footerleft            → config.footer_left_text
        --footercenter          → config.footer_center_text
        --footerright           → config.footer_right_text
    The watermark (text, rotation, image) is decoration, so it comes from
    the theme only; its text and image path are expanded here.

    Called by:
        run() after calc_calendar_range() has populated adjustedstart/adjustedend.

    Calls:
        replace_template_vars() for every non-empty text field.

    Args:
        args:   Namespace from argparse.parse_args().
        config: CalendarConfig instance to populate (mutated in-place).
    """
    # Keep text-option mapping centralized to avoid drift between argument names
    # and CalendarConfig attribute names as options evolve.
    template_text_fields = (
        ("headerleft", "header_left_text"),
        ("headercenter", "header_center_text"),
        ("headerright", "header_right_text"),
        ("footerleft", "footer_left_text"),
        ("footercenter", "footer_center_text"),
        ("footerright", "footer_right_text"),
    )
    for arg_name, config_attr in template_text_fields:
        value = getattr(args, arg_name, "")
        if value:
            setattr(config, config_attr, replace_template_vars(config, value))

    if config.theme_v3.watermark.text:
        config.theme_v3.watermark.text = replace_template_vars(config, config.theme_v3.watermark.text)
    if config.theme_v3.watermark.image:
        config.theme_v3.watermark.image = replace_template_vars(config, config.theme_v3.watermark.image)


def load_run_theme(config: CalendarConfig, name: str | None, view: str | None = None) -> None:
    """Load the run's theme (``default`` unless *name* is given) into *config*.

    The theme is loaded before any command-line option is applied, so an
    explicit option always wins over the theme's value for the same setting.
    Side margins the theme sets become the page margins.

    Raises:
        config.theme_loader.ThemeError: the theme is not found, not supported, or invalid.
    """
    from config.config import parse_length_to_points
    from config.theme_loader import load_theme
    from shared.palettes import apply_view_palettes
    from shared.timescale_views import apply_view_timescale

    config.theme_v3 = apply_view_timescale(apply_view_palettes(load_theme(name or "default"), view), view)
    margin = config.theme_v3.layout.margin
    sides = {"left": "margin_left", "right": "margin_right", "top": "margin_top", "bottom": "margin_bottom"}
    for side, attr in sides.items():
        raw = getattr(margin, side)
        points = float(parse_length_to_points(raw))
        if points < 0:
            raise ConfigError(f"layout.margin.{side} must be >= 0; got {raw!r}")
        setattr(config, attr, points)
    config.include_margin = True


def _parse_status_filter(raw: str | None) -> frozenset[str] | None:
    """Parse ``--status`` CLI value into the set used by ``config.status_filter``.

    ``None`` (flag omitted) → ``{"active"}`` (the default). Empty / ``"all"``
    → ``None`` (no filter). Otherwise a comma-separated list of status names
    (case-insensitive). Unknown values are rejected against
    :data:`shared.data_models.ALLOWED_STATUSES`.
    """
    from shared.data_models import ALLOWED_STATUSES

    if raw is None:
        return frozenset({"active"})
    cleaned = raw.strip().lower()
    if not cleaned or cleaned == "all":
        return None
    parts = [p.strip().lower() for p in cleaned.split(",") if p.strip()]
    if not parts:
        return None
    bad = [p for p in parts if p not in ALLOWED_STATUSES]
    if bad:
        raise SystemExit(f"--status: unknown value(s) {bad!r}. Allowed: {sorted(ALLOWED_STATUSES)} or 'all'.")
    return frozenset(parts)


def _parse_weekend_days(raw: str) -> list[int]:
    """Parse ``--weekend-days`` CLI value ``"5,6"`` → ``[5, 6]``.

    Raises ``SystemExit`` via argparse-style error on malformed input.
    """
    try:
        parts = [p.strip() for p in str(raw).split(",") if p.strip()]
        days = [int(p) for p in parts]
    except ValueError as exc:
        raise SystemExit(f"--weekend-days: expected comma-separated ints, got {raw!r}") from exc
    for d in days:
        if d < 0 or d > 6:
            raise SystemExit(f"--weekend-days: each value must be 0–6 (ISO weekday), got {d}")
    if len(set(days)) != len(days):
        raise SystemExit(f"--weekend-days: duplicate values in {raw!r}")
    return days


def _validate_database(db_path: str) -> None:
    """
    Confirm that *db_path* refers to an existing regular file.

    Provides a clear, early error message rather than letting sqlite3 raise a
    cryptic OperationalError when the database is missing or mis-specified.

    Called by:
        _open_calendar_db() — which is the single factory for CalendarDB
        instances throughout the entire dispatch chain in run().

    Args:
        db_path: Filesystem path to the SQLite database file.

    Raises:
        DatabaseError: If the path does not exist or is not a regular file.
    """
    path = Path(db_path)
    if not path.exists():
        raise DatabaseError(f"Database file not found: {db_path}")
    if not path.is_file():
        raise DatabaseError(f"Database path is not a file: {db_path}")


def _open_calendar_db(db_path: str) -> CalendarDB:
    """
    Validate *db_path* and return an open CalendarDB instance.

    Acts as the single factory for all CalendarDB instances in run(),
    eliminating the repeated ``_validate_database() + CalendarDB()`` two-step
    that would otherwise appear in every database-using dispatch branch.

    Called by:
        run() for every subcommand that needs database access: papersizes,
        patterns, patternsheet, icons, iconsheet, countersheet, colors, colorsheet,
        palettes,
        palettesheet, excelblockplan, exportdata, and all calendar-visualizer commands.

    Calls:
        _validate_database() → CalendarDB()

    Args:
        db_path: Filesystem path to the SQLite database file.

    Returns:
        An open CalendarDB instance ready for querying.

    Raises:
        DatabaseError: Propagated from _validate_database() if the file is
                       missing or not a regular file.
    """
    _validate_database(db_path)
    return CalendarDB(db_path)
