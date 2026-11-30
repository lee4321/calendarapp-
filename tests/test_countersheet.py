"""``countersheet`` draws the ``counter_icons`` table and nothing else."""

import sqlite3

import ecalendar

# An unpainted path, white paint, and a root style the sheet must not lose.
_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" style="fill-rule:evenodd;">'
    '<path d="M0 0h24v24H0z"/><path fill="#ffffff" d="M6 6h12v12H6z"/><path fill="#000000" d="M9 9h6v6H9z"/></svg>'
)


def _db(tmp_path, counters):
    path = tmp_path / "icons.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE icon (filename TEXT, name TEXT, alternativenames TEXT, svg TEXT)")
        conn.execute("INSERT INTO icon VALUES (NULL, 'rocket', NULL, ?)", (_SVG,))
        conn.execute("CREATE TABLE counter_icons (name TEXT NOT NULL UNIQUE, svg TEXT NOT NULL)")
        conn.executemany("INSERT INTO counter_icons VALUES (?, ?)", [(name, _SVG) for name in counters])
    return path


def _run(db, out, *extra):
    return ecalendar.run(["ecalendar.py", "countersheet", "-db", str(db), "-of", str(out), "-q", *extra])


def test_sheet_holds_counter_icons_in_numeric_order(tmp_path):
    out = tmp_path / "sheet.svg"
    assert _run(_db(tmp_path, ["Sans-10", "Sans-2", "Sans-1"]), out, "-c", "#ff0000") == 0

    text = out.read_text(encoding="utf-8")
    assert "rocket" not in text
    assert text.index(">Sans-1<") < text.index(">Sans-2<") < text.index(">Sans-10<")
    assert text.count("fill-rule:evenodd") == 3
    assert text.count('fill="#ff0000"') >= 6  # unpainted and black paths take --color
    assert "#ffffff" in text
    assert "currentColor" not in text


def test_filter_and_pagination(tmp_path):
    db = _db(tmp_path, ["Sans-1", "Sans-2", "Sans-3", "Serif-1"])
    out = tmp_path / "sheet.svg"
    assert _run(db, out, "-f", "sans", "--paginate", "-cols", "2", "-rows", "1") == 0
    assert sorted(p.name for p in tmp_path.glob("sheet*.svg")) == ["sheet_p01.svg", "sheet_p02.svg"]


def test_empty_table_and_unmatched_filter_fail(tmp_path, capsys):
    out = tmp_path / "sheet.svg"
    assert _run(_db(tmp_path, []), out) == 1
    assert "no counter icons in database" in capsys.readouterr().err

    (tmp_path / "icons.db").unlink()
    assert _run(_db(tmp_path, ["Sans-1"]), out, "-f", "rocket") == 1
    assert "no counter icons match filter" in capsys.readouterr().err
    assert not out.exists()
