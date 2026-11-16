"""Generate sample duration bars at several font sizes and widths, plus a gallery.

For each landscape paper size and font size, writes ``<paper>_<fontsize>.svg``
holding one duration bar per width (2.00" down to 0.75").  Text is drawn as glyph
outlines in SofiaSansExtraCondensed-Thin.  Each label is placed by a tiered
fallback (see ``TIERS``): the first tier that can show the label within the
legibility floors wins, and the tier is reported in the bar caption, on stdout and
in the gallery table.  ``index.html`` links every SVG.

Usage: uv run python tools/duration_bar_samples.py [output_dir] [--font STEM | --all-fonts]
"""

from __future__ import annotations

import argparse
import html
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parent.parent
FONTS_DIR = ROOT / "fonts"
DEFAULT_FONT = "SofiaSansExtraCondensed-Thin"
DEFAULT_OUT = ROOT / "output" / "durationbar_samples"

TEXT = "Project Zeus: Activity 23 $99"
FONT_SIZES = (8, 10, 12, 14, 16, 18, 20, 24, 28, 32)
BAR_HEIGHT_FACTOR = 1.25  # bar height as a multiple of the requested font size
BAR_WIDTHS_IN = (2.0, 1.75, 1.5, 1.25, 1.0, 0.75)
PT = 72.0

# Landscape (width, height) in inches.
PAPERS = {
    "5x8": (8.0, 5.0),
    "letter": (11.0, 8.5),
    "legal": (14.0, 8.5),
    "tabloid": (17.0, 11.0),
}

MARGIN = 0.25 * PT
GAP = 0.15 * PT
PAD_X = 4.0  # text inset inside the bar, each side (pt)
CAPTION_SIZE = 6.0
CAPTION_H = 2 * (CAPTION_SIZE + 1) + 2  # two caption lines
PAD_Y = 2.0  # vertical inset for wrapped text (pt)
LEADING = 1.1  # line pitch / font size for wrapped text
OUTSIDE_MAX = 10.0  # largest font for a label placed outside its bar (pt)
OUTSIDE_H = OUTSIDE_MAX * 1.1  # row reserved under every bar for an outside label

# Legibility floors for the tiered fallback.
MIN_FONT = 7.0  # smallest font size ever drawn (pt)
COMPRESS_MIN = 0.8  # gentle horizontal compression floor
DEEP_COMPRESS_MIN = 0.7  # absolute compression floor
# Shortened labels, tried in order (cost dropped first, then the project prefix).
ABBREVIATIONS = ("Project Zeus: Activity 23", "Activity 23")

BAR_FILL = "#4a7fb5"
BAR_STROKE = "#2c5282"
TEXT_FILL = "#ffffff"


class Glyphs:
    """Glyph outlines + advances straight from the TTF (per-glyph advances, no kerning)."""

    def __init__(self, path: Path):
        self.name = path.stem
        self.font = TTFont(path)
        self.upm: int = cast("Any", self.font["head"]).unitsPerEm
        self.cmap: dict[int, str] = self.font.getBestCmap() or {}
        self.glyphset = self.font.getGlyphSet()
        self.hmtx = self.font["hmtx"]
        self._paths: dict[str, str] = {}

    def missing(self, text: str) -> str:
        """Characters of *text* the font has no glyph for."""
        return "".join(sorted({c for c in text if ord(c) not in self.cmap}))

    def advance(self, ch: str) -> int:
        return self.hmtx[self.cmap[ord(ch)]][0]

    def path(self, ch: str) -> str:
        if ch not in self._paths:
            pen = SVGPathPen(self.glyphset)
            self.glyphset[self.cmap[ord(ch)]].draw(pen)
            self._paths[ch] = pen.getCommands()
        return self._paths[ch]

    def width_units(self, text: str) -> int:
        return sum(self.advance(c) for c in text)

    def text_group(self, text: str, x: float, baseline: float, size: float, xscale: float, fill: str) -> str:
        """<g> of glyph paths; font units -> pt with horizontal compression *xscale*."""
        k = size / self.upm
        out = [f'<g fill="{fill}" transform="translate({x:.3f} {baseline:.3f}) scale({k * xscale:.6f} {-k:.6f})">']
        pen_x = 0
        for ch in text:
            d = self.path(ch)
            if d:
                out.append(f'<path transform="translate({pen_x} 0)" d="{d}"/>')
            pen_x += self.advance(ch)
        out.append("</g>")
        return "".join(out)


@dataclass(frozen=True)
class Placement:
    """Where and how a label is drawn for one bar."""

    tier: int  # 1-based position in TIERS
    name: str
    lines: tuple[str, ...]  # empty when the label is hidden
    size: float  # drawn font size (pt)
    ratio: float  # horizontal compression, <= 1
    outside: bool = False  # drawn below the bar in dark ink


def _solve_line(
    glyphs: Glyphs, text: str, avail: float, req: float, min_size: float, min_ratio: float
) -> tuple[float, float] | None:
    """Largest (size, ratio) with min_size <= size <= req and ratio >= min_ratio that fits *avail*."""
    per_pt = glyphs.width_units(text) / glyphs.upm
    size = math.floor(min(req, avail / (per_pt * min_ratio)) * 10) / 10
    if size < min_size - 1e-9:
        return None
    return size, min(1.0, avail / (per_pt * size))


# A tier takes (glyphs, requested size, bar width, bar height) and returns
# (lines, size, ratio, outside) or None when it cannot meet its floors.
TierResult = tuple[tuple[str, ...], float, float, bool]


def _tier_one_line(min_size_of: Callable[[float], float], min_ratio: float, texts: tuple[str, ...] = (TEXT,)):
    def tier(glyphs: Glyphs, req: float, bar_w: float, bar_h: float) -> TierResult | None:
        for text in texts:
            hit = _solve_line(glyphs, text, bar_w - 2 * PAD_X, req, min_size_of(req), min_ratio)
            if hit:
                return (text,), hit[0], hit[1], False
        return None

    return tier


def _tier_wrap(glyphs: Glyphs, req: float, bar_w: float, bar_h: float) -> TierResult | None:
    avail = bar_w - 2 * PAD_X
    words = TEXT.split(" ")
    size_by_height = (bar_h - 2 * PAD_Y) / (2 * LEADING)
    best: tuple[float, float, tuple[str, str]] | None = None
    for k in range(1, len(words)):
        lines = (" ".join(words[:k]), " ".join(words[k:]))
        widest = max(glyphs.width_units(ln) for ln in lines) / glyphs.upm
        size = math.floor(min(req, size_by_height, avail / (widest * COMPRESS_MIN)) * 10) / 10
        if size < MIN_FONT:
            continue
        cand = (size, min(1.0, avail / (widest * size)), lines)
        if best is None or cand[:2] > best[:2]:
            best = cand
    return (best[2], best[0], best[1], False) if best else None


def _tier_outside(glyphs: Glyphs, req: float, bar_w: float, bar_h: float) -> TierResult | None:
    hit = _solve_line(glyphs, TEXT, max(BAR_WIDTHS_IN) * PT, min(req, OUTSIDE_MAX), MIN_FONT, DEEP_COMPRESS_MIN)
    return ((TEXT,), hit[0], hit[1], True) if hit else None


def _tier_hidden(glyphs: Glyphs, req: float, bar_w: float, bar_h: float) -> TierResult | None:
    return (), 0.0, 1.0, False


# Policy: reorder or edit this list to change the fallback order.
TIERS: tuple[tuple[str, Callable[[Glyphs, float, float, float], TierResult | None]], ...] = (
    ("FIT", _tier_one_line(lambda req: req, 1.0)),
    ("COMPRESS", _tier_one_line(lambda req: req, COMPRESS_MIN)),
    ("SHRINK", _tier_one_line(lambda req: MIN_FONT, 1.0)),
    ("SHRINK+COMPRESS", _tier_one_line(lambda req: MIN_FONT, DEEP_COMPRESS_MIN)),
    ("WRAP", _tier_wrap),
    ("ABBREVIATE", _tier_one_line(lambda req: MIN_FONT, DEEP_COMPRESS_MIN, ABBREVIATIONS)),
    ("OUTSIDE", _tier_outside),
    ("HIDDEN", _tier_hidden),
)


def place_label(glyphs: Glyphs, font_size: float, bar_w: float, bar_h: float) -> Placement:
    """Run the tiers in order; the first that meets its floors wins."""
    for number, (name, tier) in enumerate(TIERS, start=1):
        result = tier(glyphs, font_size, bar_w, bar_h)
        if result:
            lines, size, ratio, outside = result
            return Placement(number, name, lines, size, ratio, outside)
    raise AssertionError("the last tier always succeeds")


def draw_label(glyphs: Glyphs, pl: Placement, x: float, y: float, bar_h: float) -> str:
    """Glyph groups for the placement; (x, y) is the bar's top-left."""
    if not pl.lines:
        return ""
    if pl.outside:
        return glyphs.text_group(pl.lines[0], x, y + bar_h + OUTSIDE_MAX * 0.9, pl.size, pl.ratio, "#222222")
    pitch = pl.size * LEADING
    first_centre = y + bar_h / 2 - pitch * (len(pl.lines) - 1) / 2
    return "".join(
        glyphs.text_group(ln, x + PAD_X, first_centre + i * pitch + pl.size * 0.35, pl.size, pl.ratio, TEXT_FILL)
        for i, ln in enumerate(pl.lines)
    )


def bar_height(font_size: float) -> float:
    return round(font_size * BAR_HEIGHT_FACTOR, 2)


def build_svg(glyphs: Glyphs, paper: str, font_size: int) -> tuple[str, list[Placement], bool]:
    """Return (svg text, placement per bar, whether everything fit on the page)."""
    page_w, page_h = (v * PT for v in PAPERS[paper])
    bar_h = bar_height(font_size)
    cell_w = max(BAR_WIDTHS_IN) * PT + GAP
    cell_h = bar_h + OUTSIDE_H + CAPTION_H + GAP
    cols = max(1, int((page_w - 2 * MARGIN + GAP) // cell_w))

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{page_w:g}pt" height="{page_h:g}pt" '
        f'viewBox="0 0 {page_w:g} {page_h:g}">',
        f"<title>Duration bar samples: {paper}, {font_size} pt</title>",
        f'<rect width="{page_w:g}" height="{page_h:g}" fill="#ffffff"/>',
        # Page border: stroke sits fully inside the page edge.
        f'<rect x="0.5" y="0.5" width="{page_w - 1:g}" height="{page_h - 1:g}" fill="none" '
        'stroke="#000000" stroke-width="1"/>',
        glyphs.text_group(f"{paper} landscape - {font_size} pt", MARGIN, MARGIN, 10, 1.0, "#333333"),
    ]
    top = MARGIN + 10 + GAP
    placements: list[Placement] = []
    fits = True
    for i, w_in in enumerate(BAR_WIDTHS_IN):
        row, col = divmod(i, cols)
        x = MARGIN + col * cell_w
        y = top + row * cell_h
        bar_w = w_in * PT
        pl = place_label(glyphs, font_size, bar_w, bar_h)
        placements.append(pl)
        fits &= y + cell_h - GAP <= page_h - MARGIN

        parts.append(
            f'<rect x="{x:.3f}" y="{y:.3f}" width="{bar_w:g}" height="{bar_h:g}" rx="3" '
            f'fill="{BAR_FILL}" stroke="{BAR_STROKE}" stroke-width="0.75"/>'
        )
        parts.append(draw_label(glyphs, pl, x, y, bar_h))
        drawn = f"drawn {pl.size:.1f}pt  ratio {pl.ratio:.3f}" if pl.lines else "no label"
        cap_y = y + bar_h + OUTSIDE_H + CAPTION_SIZE + 1
        for j, line in enumerate((f"{font_size}pt  {w_in:.2f}in  T{pl.tier} {pl.name}", drawn)):
            parts.append(glyphs.text_group(line, x, cap_y + j * (CAPTION_SIZE + 1), CAPTION_SIZE, 1.0, "#555555"))
    parts.append("</svg>")
    return "\n".join(parts), placements, fits


def tier_color(tier: int) -> str:
    """Green (tier 1) through red (last tier)."""
    return f"hsl({120 - 120 * (tier - 1) / (len(TIERS) - 1):.0f} 60% 78%)"


def tier_matrix(glyphs: Glyphs) -> dict[int, list[Placement]]:
    """Placement per (font size, width); identical on every paper size."""
    return {size: [place_label(glyphs, size, w * PT, bar_height(size)) for w in BAR_WIDTHS_IN] for size in FONT_SIZES}


def tier_report(matrix: dict[int, list[Placement]]) -> str:
    head = "font \\ width".ljust(14) + "".join(f"{w:.2f}in".rjust(8) for w in BAR_WIDTHS_IN)
    rows = [head] + [
        f"{size}pt".ljust(14) + "".join(f"T{p.tier}".rjust(8) for p in pls) for size, pls in matrix.items()
    ]
    legend = "  ".join(f"T{i} {name}" for i, (name, _) in enumerate(TIERS, start=1))
    return "\n".join(rows) + "\n" + legend


def tier_table_html(matrix: dict[int, list[Placement]]) -> str:
    head = "<tr><th>font size</th>" + "".join(f"<th>{w:.2f} in</th>" for w in BAR_WIDTHS_IN) + "</tr>"
    rows = []
    for size, pls in matrix.items():
        cells = "".join(
            f'<td style="background:{tier_color(p.tier)}" title="{html.escape(p.name)}">T{p.tier}'
            f"<small>{p.size:.1f}pt x{p.ratio:.2f}</small></td>"
            if p.lines
            else f'<td style="background:{tier_color(p.tier)}">T{p.tier}<small>no label</small></td>'
            for p in pls
        )
        rows.append(f"<tr><th>{size} pt</th>{cells}</tr>")
    legend = " ".join(
        f'<span class="chip" style="background:{tier_color(i)}">T{i} {name}</span>'
        for i, (name, _) in enumerate(TIERS, 1)
    )
    return f"<div class='legend'>{legend}</div><table>{head}{''.join(rows)}</table>"


def build_gallery(
    entries: list[tuple[str, str, int, list[Placement]]], matrix: dict[int, list[Placement]], font_name: str
) -> str:
    sections = []
    for paper in PAPERS:
        cards = []
        for name, p, size, pls in entries:
            if p != paper:
                continue
            tiers = f"T{min(x.tier for x in pls)} to T{max(x.tier for x in pls)}"
            cards.append(
                f'<a class="card" href="{html.escape(name)}"><img loading="lazy" src="{html.escape(name)}" '
                f'alt="{p} {size}pt"><span>{size} pt</span><small>{tiers}</small></a>'
            )
        w, h = PAPERS[paper]
        sections.append(
            f"<h2>{paper} <small>{w:g} x {h:g} in landscape</small></h2><div class='grid'>{''.join(cards)}</div>"
        )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Duration Bar Samples</title>
<style>
body{{font-family:system-ui,sans-serif;margin:24px;background:#f5f6f8;color:#222}}
h2 small{{font-weight:400;color:#666;font-size:.65em;margin-left:.5em}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:14px}}
.card{{display:flex;flex-direction:column;gap:2px;background:#fff;border:1px solid #d5d8de;border-radius:6px;
padding:8px;text-decoration:none;color:inherit}}
.card:hover{{border-color:#4a7fb5}}
.card img{{width:100%;border:1px solid #eee}}
.card small{{color:#666}}
table{{border-collapse:collapse;margin:8px 0 24px}}
th,td{{border:1px solid #d5d8de;padding:6px 10px;text-align:center}}
td small{{display:block;color:#444;font-size:.75em}}
.legend{{display:flex;flex-wrap:wrap;gap:6px}}
.chip{{padding:2px 8px;border-radius:10px;font-size:.8em}}
</style></head><body>
<h1>Duration Bar Samples</h1>
<p>Text "{html.escape(TEXT)}" in {html.escape(font_name)}, bars from 2.00 in to 0.75 in wide. Each label lands in
the first tier of the fallback that meets the floors (font &ge; {MIN_FONT:g} pt, compression &ge; {COMPRESS_MIN:g}
/ {DEEP_COMPRESS_MIN:g}). The tier is the same on every paper size.</p>
<h2>Tier by font size and bar width</h2>
{tier_table_html(matrix)}
{"".join(sections)}
</body></html>
"""


def font_files() -> list[Path]:
    return sorted(p for p in FONTS_DIR.iterdir() if p.suffix.lower() in (".ttf", ".otf"))


def run_all_fonts(out_dir: Path) -> None:
    """Tier matrix for every font in fonts/: fonts_tiers.csv and fonts_tiers.html."""
    needed = set(TEXT)
    csv_rows = ["font,font_size_pt,width_in,tier,tier_name,drawn_size_pt,ratio"]
    sections, summary, skipped = [], [], []
    for path in font_files():
        glyphs = Glyphs(path)
        if any(ord(c) not in glyphs.cmap for c in needed):
            skipped.append((path.name, glyphs.missing(TEXT)))
            continue
        matrix = tier_matrix(glyphs)
        counts = [0] * len(TIERS)
        for size, pls in matrix.items():
            for w, pl in zip(BAR_WIDTHS_IN, pls, strict=False):
                counts[pl.tier - 1] += 1
                csv_rows.append(f"{path.name},{size},{w},{pl.tier},{pl.name},{pl.size:.1f},{pl.ratio:.3f}")
        summary.append((path.name, counts))
        sections.append(f"<details><summary>{html.escape(path.name)}</summary>{tier_table_html(matrix)}</details>")
    (out_dir / "fonts_tiers.csv").write_text("\n".join(csv_rows) + "\n", encoding="utf-8")

    head = (
        "<tr><th>font</th>" + "".join(f"<th>T{i}<small>{n}</small></th>" for i, (n, _) in enumerate(TIERS, 1)) + "</tr>"
    )
    rows = "".join(
        f"<tr><th>{html.escape(n)}</th>" + "".join(f"<td>{c or ''}</td>" for c in counts) + "</tr>"
        for n, counts in summary
    )
    skip = "".join(f"<li>{html.escape(n)}: no glyph for {html.escape(m)!r}</li>" for n, m in skipped)
    (out_dir / "fonts_tiers.html").write_text(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Font Tier Survey</title>
<style>
body{{font-family:system-ui,sans-serif;margin:24px;background:#f5f6f8;color:#222}}
table{{border-collapse:collapse;margin:8px 0 24px}}
th,td{{border:1px solid #d5d8de;padding:4px 10px;text-align:center}}
td small,th small{{display:block;color:#444;font-size:.75em}}
.legend{{display:flex;flex-wrap:wrap;gap:6px}}
.chip{{padding:2px 8px;border-radius:10px;font-size:.8em}}
details{{margin:4px 0}} summary{{cursor:pointer}}
</style></head><body>
<h1>Font Tier Survey</h1>
<p>Bar height {BAR_HEIGHT_FACTOR:g} x font size. Counts are bars (10 font sizes x {len(BAR_WIDTHS_IN)} widths = {len(FONT_SIZES) * len(BAR_WIDTHS_IN)} per font) landing in each tier.</p>
<h2>Tier counts per font</h2><table>{head}{rows}</table>
{"<h2>Skipped (missing glyphs)</h2><ul>" + skip + "</ul>" if skip else ""}
<h2>Per-font matrices</h2>{"".join(sections)}
</body></html>
""",
        encoding="utf-8",
    )
    print(f"{'font':44s}" + "".join(f"{'T' + str(i):>5s}" for i in range(1, len(TIERS) + 1)))
    for n, counts in summary:
        print(f"{n:44s}" + "".join(f"{c or '.':>5}" for c in counts))
    for n, m in skipped:
        print(f"skipped {n}: no glyph for {m!r}")
    print(
        f"surveyed {len(summary)} fonts, skipped {len(skipped)}; wrote fonts_tiers.csv and fonts_tiers.html to {out_dir}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("out_dir", nargs="?", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--font", default=DEFAULT_FONT, help="font file stem in fonts/ (default: %(default)s)")
    parser.add_argument("--all-fonts", action="store_true", help="tier survey of every font in fonts/ (no SVGs)")
    args = parser.parse_args()
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.all_fonts:
        run_all_fonts(out_dir)
        return
    matches = [p for p in font_files() if p.stem == args.font]
    if not matches:
        parser.error(f"no font named {args.font!r} in {FONTS_DIR}")
    glyphs = Glyphs(matches[0])

    matrix = tier_matrix(glyphs)
    entries = []
    for paper in PAPERS:
        for size in FONT_SIZES:
            svg, placements, fits = build_svg(glyphs, paper, size)
            name = f"{paper}_{size}.svg"
            (out_dir / name).write_text(svg, encoding="utf-8")
            entries.append((name, paper, size, placements))
            if not fits:
                print(f"warning: {name}: bars overflow the page")
    (out_dir / "index.html").write_text(build_gallery(entries, matrix, glyphs.name), encoding="utf-8")
    print(tier_report(matrix))
    print(f"wrote {len(entries)} SVGs and index.html to {out_dir}")


if __name__ == "__main__":
    main()
