"""
The run's details document: ``<stem>.html`` beside the chart.

Everything a reader needs to use the chart, written from the render
record (:mod:`renderers.details_record`) rather than re-derived from the
data:

* **Events** -- the theme's ``details.markdown.columns``, in the same
  column schema as ``gantt.columns``, over every events-table field plus
  what the render assigned: the icons and marks each event was drawn
  with, its color, whether it was drawn at all;
* **Color Key** -- every color handed out, where it came from, and how
  many events carry it;
* **Icons & Symbols** -- every icon file in the run folder and what it
  means;
* **Exceptions** -- what the chart could not show faithfully;
* **Holidays & Special Days** -- the days the chart shows that carry one.

The document is a self-contained HTML5 page (inline stylesheet, light and
dark colour schemes) that opens directly in a browser.  Icons are ``<img>``
elements pointing into the run folder's ``icons/``; every file there is the
same size, so the tables line up without per-image attributes.  The theme's
column and section options still live under ``details.markdown`` -- that key
names the document's content settings, not its file format.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from renderers.details_fields import ICON_FIELDS
from renderers.details_record import ROLE_MEANINGS, EventNote, IconUse, event_key, mark
from renderers.table_columns import TableColumn, cell_icon_visible, cell_value, resolve_field, resolve_table_columns
from shared.holiday_listing import format_datekey
from shared.wbs_filter import wbs_depth, wbs_sort_key

if TYPE_CHECKING:
    from config.config import CalendarConfig
    from renderers.details_record import DetailsException, DetailsRecord
    from shared.run_paths import RunPaths

SECTION_EVENTS = "events"
SECTION_COLORS = "colors"
SECTION_SYMBOLS = "symbols"
SECTION_EXCEPTIONS = "exceptions"
SECTION_HOLIDAYS = "holidays"
DEFAULT_SECTIONS: tuple[str, ...] = (
    SECTION_EVENTS,
    SECTION_COLORS,
    SECTION_SYMBOLS,
    SECTION_EXCEPTIONS,
    SECTION_HOLIDAYS,
)

_ALIGN_CLASSES = {"left": "left", "center": "center", "right": "right"}

_STYLE = """
:root { color-scheme: light dark; --fg: #1f2328; --bg: #ffffff; --muted: #656d76; --line: #d0d7de; --head: #f6f8fa; }
@media (prefers-color-scheme: dark) {
  :root { --fg: #e6edf3; --bg: #0d1117; --muted: #8b949e; --line: #30363d; --head: #161b22; }
}
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 15px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 1400px; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 1.6rem; margin: 0 0 12px; }
h2 { font-size: 1.25rem; margin: 32px 0 8px; padding-bottom: 4px; border-bottom: 1px solid var(--line); }
h3 { font-size: 1.05rem; margin: 20px 0 6px; }
ul.meta { list-style: none; margin: 0; padding: 0; color: var(--muted); }
ul.meta strong { color: var(--fg); }
.table-wrap { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-size: 0.9rem; }
th, td { border: 1px solid var(--line); padding: 4px 8px; vertical-align: top; }
th { background: var(--head); position: sticky; top: 0; }
.left { text-align: left; } .center { text-align: center; } .right { text-align: right; }
tbody tr:nth-child(even) { background: var(--head); }
img.icon { height: 1.25em; width: auto; vertical-align: middle; }
code { font: 0.85em ui-monospace, SFMono-Regular, Menlo, monospace; }
a { color: #0969da; } @media (prefers-color-scheme: dark) { a { color: #58a6ff; } }
"""
_ELLIPSIS = "…"


# ── Rows ─────────────────────────────────────────────────────────────────────


class RowView:
    """One table row: named fields first, then the event, then its raw row.

    Columns read values by attribute (see :func:`cell_value`), so a row
    that layers render-derived fields over an event reads exactly like
    the event on the chart does.
    """

    __slots__ = ("_event", "_fields", "_raw")

    def __init__(self, fields: dict[str, Any], event: Any = None, raw: dict | None = None):
        object.__setattr__(self, "_fields", fields)
        object.__setattr__(self, "_event", event)
        object.__setattr__(self, "_raw", raw or {})

    def __getattr__(self, name: str) -> Any:
        fields = object.__getattribute__(self, "_fields")
        if name in fields:
            return fields[name]
        event = object.__getattribute__(self, "_event")
        if event is not None and hasattr(event, name):
            return getattr(event, name)
        lowered = name.lower()
        for key, value in object.__getattribute__(self, "_raw").items():
            if str(key).lower() == lowered:
                return value
        return None


def event_view(record: DetailsRecord, note: EventNote, ranks: dict[str, int]) -> RowView:
    """*note* as a row: its event, with what the render assigned it."""
    color = note.assigned_color
    refs = ", ".join(note.refs)
    return RowView(
        {
            "icons": list(note.icons),
            "icon": next((use for use in note.icons if not use.is_mark), None),
            "marker": record.marker_for(note),
            "event_icon": note.event.icon,
            "assigned_color": color,
            "color_source": note.color_source,
            "category": note.category,
            "lane": note.lane,
            "drawn": note.drawn,
            "page": note.page,
            "ref": refs,
            "link_ref": refs,
            "exceptions": record.exception_count(note) or None,
            "continues_before": note.continues_before,
            "continues_after": note.continues_after,
            "color_rank": ranks.get(color.strip().lower()) if color else None,
            "_order": note.order,
        },
        note.event,
        note.raw,
    )


def _scalar_key(value: Any) -> tuple[int, Any]:
    """Comparable key for one field, keeping mixed types sortable."""
    if value is None or value == "":
        return (2, "")
    if isinstance(value, (bool, int, float)):
        return (0, float(value))
    return (1, str(value).lower())


def sort_views(views: list[RowView], sort_fields: Sequence[str]) -> list[RowView]:
    """Order rows by *sort_fields*, in the vocabulary ``events.item_placement_order`` uses."""

    def key(view: RowView) -> tuple:
        parts: list[Any] = []
        for name in sort_fields:
            name = str(name).strip()
            if name == "wbs":
                wbs = view.wbs
                parts.append((0 if (wbs or "").strip() else 1, wbs_sort_key(wbs)))
            else:
                parts.append(_scalar_key(getattr(view, resolve_field(name))))
        parts.append(view._order)
        return tuple(parts)

    return sorted(views, key=key)


def ordered_event_views(record: DetailsRecord, config: CalendarConfig) -> list[RowView]:
    """Every event row, in the order the Events table lists them."""
    ranks = record.color_ranks()
    views = [event_view(record, note, ranks) for note in record.events]
    sort_fields = list(config.theme_v3.details.markdown.sort or ["start_date", "end_date", "name"])
    return sort_views(views, sort_fields)


# ── Cells ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class IconLinks:
    """How an icon appears in a cell: an image link, its name, or nothing."""

    paths: dict[IconUse, str]
    mode: str = "file"

    def ref(self, use: IconUse) -> str:
        if self.mode == "none":
            return ""
        alt = _alt_text(use)
        path = self.paths.get(use)
        if self.mode == "file" and path:
            return f'<img class="icon" src="{quote(path, safe="/")}" alt="{html.escape(alt)}">'
        return f"<code>{html.escape(alt, quote=False)}</code>"


def _alt_text(use: IconUse) -> str:
    return f"{use.label} {use.color}" if use.is_mark and use.color else use.label


def escape_text(text: Any) -> str:
    """*text* safe as a heading or list item: one line, no raw markup."""
    return html.escape(" ".join(str(text).split()), quote=False)


def escape_cell(text: str, max_lines: int = 1) -> str:
    """*text* made safe inside a table cell."""
    text = html.escape(str(text), quote=False)
    lines = str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    joiner = "<br>" if max_lines > 1 else " "
    return joiner.join(line.strip() for line in lines if line.strip() or max_lines > 1).strip()


def _truncate(text: str, max_chars: int | None) -> str:
    if max_chars and len(text) > max_chars:
        return text[: max(0, max_chars - 1)].rstrip() + _ELLIPSIS
    return text


def _as_uses(value: Any, role: str) -> list[IconUse]:
    """An icon field's value as icon uses: a list, one use, or a bare name."""
    if not value:
        return []
    if isinstance(value, IconUse):
        return [value]
    if isinstance(value, str):
        return [IconUse(value.strip().lower(), None, role)]
    return [use if isinstance(use, IconUse) else IconUse(str(use).strip().lower(), None, role) for use in value]


def color_cell(color: str, links: IconLinks, mode: str) -> str:
    code = f"<code>{escape_cell(color)}</code>"
    if mode == "hex":
        return code
    if mode == "name":
        return escape_cell(color)
    return f"{links.ref(mark('swatch', color))} {code}".strip()


def render_cell(column: TableColumn, row: RowView, links: IconLinks, color_mode: str, empty: str) -> str:
    """One table cell's HTML."""
    attr = column.attr
    if attr in ICON_FIELDS:
        refs = [links.ref(use) for use in _as_uses(getattr(row, attr), column.field)]
        return " ".join(ref for ref in refs if ref) or empty
    if attr == "assigned_color":
        color = getattr(row, attr)
        return color_cell(str(color), links, color_mode) if color else empty
    if column.render == "icon":
        if column.icon and cell_icon_visible(column, row):
            return links.ref(IconUse(column.icon.strip().lower(), None, column.field)) or "Yes"
        return empty
    text = escape_cell(_truncate(cell_value(column, row), column.max_chars), column.max_lines)
    if not text:
        return empty
    if column.indent:
        text = "&nbsp;&nbsp;" * wbs_depth(getattr(row, "wbs", None)) + text
    return text


def table(columns: Sequence[TableColumn], rows: Iterable[list[str]]) -> list[str]:
    """An HTML table: header row, then one ``<tr>`` per row of *rows*."""
    classes = [_ALIGN_CLASSES.get(column.align, "left") for column in columns]
    head = "".join(
        f'<th class="{cls}">{escape_cell(column.header)}</th>' for column, cls in zip(columns, classes, strict=False)
    )
    lines = ['<div class="table-wrap">', "<table>", f"<thead><tr>{head}</tr></thead>", "<tbody>"]
    for cells in rows:
        body = "".join(f'<td class="{cls}">{cell}</td>' for cell, cls in zip(cells, classes, strict=False))
        lines.append(f"<tr>{body}</tr>")
    lines += ["</tbody>", "</table>", "</div>"]
    return lines


# ── Document ─────────────────────────────────────────────────────────────────


def document_icon_uses(record: DetailsRecord, config: CalendarConfig, holiday_rows: list[dict]) -> list[IconUse]:
    """Every icon the document shows, once each: what the export writes."""
    seen: dict[IconUse, None] = dict.fromkeys(record.all_icon_uses())
    for column in resolve_table_columns(config.theme_v3.details.markdown.columns, config):
        if column.render == "icon" and column.icon and column.attr not in ICON_FIELDS:
            use = IconUse(column.icon.strip().lower(), None, column.field)
            if any(cell_icon_visible(column, note.event) for note in record.events):
                seen.setdefault(use, None)
    for row in holiday_rows:
        for use in holiday_icons(record, row):
            seen.setdefault(use, None)
    for entry in record.exceptions:
        use = exception_icon(record, entry)
        # The same icon in the same color is one file, whatever it was drawn for.
        if use is not None and not any((s.icon, s.color) == (use.icon, use.color) for s in seen):
            seen[use] = None
    return list(seen)


def exception_icon(record: DetailsRecord, entry: DetailsException) -> IconUse | None:
    """The number icon of the duration *entry* concerns, as the chart drew it.

    None when the item has no number, or when only a name shared by
    differently numbered items identifies it.
    """
    if entry.key is not None:
        notes = [n for n in record.events if event_key(n.event) == entry.key]
    else:
        notes = [n for n in record.events if entry.task and n.event.task_name == entry.task]
        day = entry.start[:8] or entry.datekey
        notes = [n for n in notes if str(n.event.start)[:8] == day] or notes
    if len({n.event.number_icon for n in notes}) != 1:
        return None
    note = notes[0]
    name = str(note.event.number_icon or "").strip().lower()
    if not name:
        return None
    return next((use for use in note.icons if use.icon == name), IconUse(name, None, "duration"))


def holiday_icons(record: DetailsRecord, row: dict) -> list[IconUse]:
    """The icons the chart drew for a holiday row, or the one it names."""
    drawn = record.holiday_icons.get(row.get("raw_name") or row.get("name") or "")
    if drawn:
        return list(drawn)
    icon = str(row.get("icon") or "").strip().lower()
    return [IconUse(icon, None, "holiday")] if icon else []


def build_html(
    record: DetailsRecord,
    config: CalendarConfig,
    run_paths: RunPaths,
    holiday_rows: list[dict],
    icon_paths: dict[IconUse, str],
    generated: datetime | None = None,
) -> str:
    """The details document for one run, as a complete HTML5 page."""
    links = IconLinks(icon_paths, str(config.theme_v3.details.markdown.icon_mode or "file").lower())
    color_mode = str(config.theme_v3.details.markdown.color_mode or "swatch").lower()
    empty = escape_cell(config.theme_v3.details.markdown.empty_cell_text or "")

    lines = _metadata(record, config, run_paths, generated)
    sections = list(config.theme_v3.details.markdown.sections or DEFAULT_SECTIONS)
    for section in sections:
        name = str(section).strip().lower()
        if name == SECTION_EVENTS:
            lines += _events_section(record, config, links, color_mode, empty)
        elif name == SECTION_COLORS:
            lines += _colors_section(record, config, links)
        elif name == SECTION_SYMBOLS:
            lines += _symbols_section(record, config, links, holiday_rows)
        elif name == SECTION_EXCEPTIONS:
            lines += _exceptions_section(record, config, links, color_mode, empty)
        elif name == SECTION_HOLIDAYS:
            lines += _holidays_section(record, config, links, color_mode, empty, holiday_rows)
    title = escape_text(config.theme_v3.details.markdown.title_text or "Calendar Details")
    head = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{title}</title>",
        f"<style>{_STYLE}</style>",
        "</head>",
        "<body>",
        "<main>",
    ]
    return "\n".join([*head, *lines, "</main>", "</body>", "</html>"]) + "\n"


def _metadata(
    record: DetailsRecord,
    config: CalendarConfig,
    run_paths: RunPaths,
    generated: datetime | None,
) -> list[str]:
    title = config.theme_v3.details.markdown.title_text or "Calendar Details"
    start = format_datekey(getattr(config, "adjustedstart", ""))
    end = format_datekey(getattr(config, "adjustedend", ""))
    lines = [f"<h1>{escape_text(title)}</h1>", '<ul class="meta">']
    lines.append(f"<li><strong>Visualization:</strong> {escape_text(record.visualizer)}</li>")
    if start or end:
        lines.append(f"<li><strong>Date range:</strong> {start} – {end}</li>")
    theme_name = _theme_name(config)
    if theme_name:
        lines.append(f"<li><strong>Theme:</strong> {escape_text(theme_name)}</li>")
    stamp = (generated or datetime.now()).strftime("%Y-%m-%d %H:%M")
    lines.append(f"<li><strong>Generated:</strong> {stamp}</li>")
    command = getattr(config, "command_line", "")
    if command:
        lines.append(f"<li><strong>Command:</strong> <code>{escape_text(command)}</code></li>")
    pages = max(1, int(getattr(record, "page_count", 1)))
    if pages > 1:
        lines.append(f"<li><strong>Pages:</strong> {pages}</li>")
    files = [_file_link(run_paths.page(number).name) for number in range(1, pages + 1)]
    if config.theme_v3.details.csv.enable:
        files.append(_file_link(run_paths.csv.name))
    lines += [f"<li><strong>Files:</strong> {' · '.join(files)}</li>", "</ul>"]
    return lines


def _file_link(name: str) -> str:
    return f'<a href="{quote(name)}">{escape_text(name)}</a>'


def _theme_name(config: CalendarConfig) -> str:
    """The applied theme's ``theme.name``, or ``""``."""
    return str(config.theme_v3.theme.name or "")


def _heading(config: CalendarConfig, attr: str, default: str) -> list[str]:
    return [f"<h2>{escape_text(getattr(config.theme_v3.details.markdown, attr, None) or default)}</h2>"]


def _plain_columns(entries: Any, config: CalendarConfig) -> list[TableColumn]:
    """Columns over a table's own fields, where the events-table aliases do not apply.

    ``name`` on a holiday row is the holiday's name and ``task`` on an
    exception is its task -- not ``Event.task_name``.
    """
    return [replace(column, attr=column.field.strip().lower()) for column in resolve_table_columns(entries, config)]


def _events_section(
    record: DetailsRecord,
    config: CalendarConfig,
    links: IconLinks,
    color_mode: str,
    empty: str,
) -> list[str]:
    lines = _heading(config, "events_section_text", "Events")
    columns = resolve_table_columns(config.theme_v3.details.markdown.columns, config)
    views = ordered_event_views(record, config)
    if not views or not columns:
        return [*lines, "<p>No events in the range.</p>"]

    group_by = str(config.theme_v3.details.markdown.group_by or "none").strip()
    if group_by.lower() in ("", "none"):
        rows = [[render_cell(c, v, links, color_mode, empty) for c in columns] for v in views]
        return [*lines, *table(columns, rows)]

    attr = resolve_field(group_by)
    groups: dict[str, list[RowView]] = {}
    for view in views:
        value = getattr(view, attr)
        groups.setdefault("" if value is None else str(value), []).append(view)
    for value, members in groups.items():
        lines.append(f"<h3>{escape_text(value) or '(none)'}</h3>")
        rows = [[render_cell(c, v, links, color_mode, empty) for c in columns] for v in members]
        lines += table(columns, rows)
    return lines


def _colors_section(record: DetailsRecord, config: CalendarConfig, links: IconLinks) -> list[str]:
    lines = _heading(config, "colors_section_text", "Color Key")
    entries: dict[str, tuple[str, list[str], list[str]]] = {}
    for entry in record.colors:
        _color, labels, sources = entries.setdefault(entry.color.strip().lower(), (entry.color, [], []))
        if entry.label and entry.label not in labels:
            labels.append(entry.label)
        if entry.source and entry.source not in sources:
            sources.append(entry.source)
    counts: dict[str, int] = {}
    for note in record.events:
        if not note.assigned_color:
            continue
        key = note.assigned_color.strip().lower()
        counts[key] = counts.get(key, 0) + 1
        _color, _labels, sources = entries.setdefault(key, (note.assigned_color, [], []))
        if note.color_source and note.color_source not in sources:
            sources.append(note.color_source)
    if not entries:
        return [*lines, "<p>No colors were assigned.</p>"]

    columns = _fixed_columns(("Swatch", "center"), ("Color", "left"), ("Assigned to", "left"), ("Source", "left"))
    columns.append(_fixed_columns(("Events", "right"))[0])
    rows = [
        [
            links.ref(mark("swatch", color)),
            f"<code>{escape_cell(color)}</code>",
            escape_cell(", ".join(labels)),
            escape_cell(", ".join(sources)),
            str(counts.get(key, 0)),
        ]
        for key, (color, labels, sources) in entries.items()
    ]
    return [*lines, *table(columns, rows)]


def _symbols_section(
    record: DetailsRecord,
    config: CalendarConfig,
    links: IconLinks,
    holiday_rows: list[dict],
) -> list[str]:
    lines = _heading(config, "symbols_section_text", "Icons & Symbols")
    uses = document_icon_uses(record, config, holiday_rows)
    if not uses:
        return [*lines, "<p>No icons or day patterns were drawn.</p>"]
    meanings = {symbol.icon: symbol.meaning for symbol in record.symbols}
    used_by: dict[IconUse, int] = {}
    for note in record.events:
        for use in record.marker_for(note):
            used_by[use] = used_by.get(use, 0) + 1
    for row in holiday_rows:
        for use in holiday_icons(record, row):
            used_by[use] = used_by.get(use, 0) + 1

    columns = _fixed_columns(("Icon", "center"), ("Name", "left"), ("Role", "left"), ("Meaning", "left"))
    columns.append(_fixed_columns(("Used by", "right"))[0])
    rows = [
        [
            links.ref(use),
            f"<code>{escape_cell(use.label)}</code>" + (f" <code>{escape_cell(use.color)}</code>" if use.color else ""),
            escape_cell(use.role.replace("_", " ") if use.is_pattern else use.role),
            escape_cell(_symbol_meaning(record, use, meanings)),
            _days_text(record, use) if use.is_pattern else str(used_by.get(use, 0) or ""),
        ]
        for use in uses
    ]
    return [*lines, *table(columns, rows)]


def _symbol_meaning(record: DetailsRecord, use: IconUse, meanings: dict[IconUse, str]) -> str:
    """What *use* means; a day pattern names the rules that applied it."""
    if use.is_pattern:
        return ", ".join(record.day_patterns[use].sources)
    return meanings.get(use) or ROLE_MEANINGS.get(use.role) or use.role.replace("_", " ").capitalize()


def _days_text(record: DetailsRecord, use: IconUse) -> str:
    count = len(record.day_patterns[use].daykeys)
    return f"{count} day" if count == 1 else f"{count} days"


def _exceptions_section(
    record: DetailsRecord,
    config: CalendarConfig,
    links: IconLinks,
    color_mode: str,
    empty: str,
) -> list[str]:
    lines = _heading(config, "exceptions_section_text", "Exceptions")
    columns = _plain_columns(config.theme_v3.details.markdown.exception_columns, config)
    if not record.exceptions or not columns:
        text = config.theme_v3.details.markdown.empty_exceptions_text or "Every item was drawn as scheduled."
        return [*lines, f"<p>{escape_cell(text)}</p>"]
    views = [
        RowView(
            {
                "icon": exception_icon(record, e),
                "visualizer": e.visualizer,
                "kind": e.kind,
                "issue": e.issue,
                "task": e.task,
                "date": e.datekey,
                "start": e.start,
                "end": e.end,
                "ref": e.ref,
                "detail": e.detail,
            }
        )
        for e in sorted(record.exceptions, key=lambda e: (e.datekey or e.start, e.task, e.kind))
    ]
    # By icon name; the sort is stable, so one icon's rows stay in date order.
    views.sort(key=lambda view: _icon_name_key(view.icon))
    # A number the chart drew is linked by the file exported for that use.
    by_look = {(use.icon, use.color): path for use, path in links.paths.items()}
    paths = dict(links.paths)
    for view in views:
        use = view.icon
        if use is not None and (use.icon, use.color) in by_look:
            paths.setdefault(use, by_look[use.icon, use.color])
    links = replace(links, paths=paths)
    rows = [[render_cell(c, v, links, color_mode, empty) for c in columns] for v in views]
    return [*lines, *table(columns, rows)]


def _icon_name_key(use: IconUse | None) -> tuple:
    """Order by icon name, its numbers as numbers (2 before 10); no icon last."""
    if use is None:
        return (1, ())
    parts = re.split(r"(\d+)", use.icon)
    return (0, tuple(int(part) if i % 2 else part for i, part in enumerate(parts)))


def _holidays_section(
    record: DetailsRecord,
    config: CalendarConfig,
    links: IconLinks,
    color_mode: str,
    empty: str,
    holiday_rows: list[dict],
) -> list[str]:
    lines = _heading(config, "holidays_section_text", "Holidays & Special Days")
    columns = _plain_columns(config.theme_v3.details.markdown.holiday_columns, config)
    if not holiday_rows or not columns:
        return [*lines, "<p>No holidays or special days in the range.</p>"]
    views = [RowView({**row, "icons": holiday_icons(record, row)}) for row in holiday_rows]
    rows = [[render_cell(c, v, links, color_mode, empty) for c in columns] for v in views]
    return [*lines, *table(columns, rows)]


def _fixed_columns(*specs: tuple[str, str]) -> list[TableColumn]:
    """Columns for the document's own fixed tables."""
    return [TableColumn(field=header, attr=header, header=header, width=0.0, align=align) for header, align in specs]
