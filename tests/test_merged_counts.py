# ruff: noqa: F811  (tests take the imported fixtures by name)
"""Join-log rows, reused symbols and date checks that mutation testing found unpinned."""

import sqlite3

import pytest
from test_merged import built, one, sources  # noqa: F401  (fixtures)

from congress_trades.merged import build, checks, listings


def lookup(*groups):
    b = build.Build.__new__(build.Build)
    b.by_symbol = {"ZZ": [
        listings.Group("ZZ", name, [listings.Evidence("sec", "ZZ", name, "N", None, "r")],
                       conflict=conflict, company_id=cid)
        for name, cid, conflict in groups]}
    return b


ALPHA = ("Alpha Mining", "A", False)


@pytest.mark.parametrize("others, refused", [
    ([("Omega Foods", None, True)], True),
    ([("Alpha Mining Holdings", None, True)], False),  # a spelling variant
    ([("Omega Foods", None, False)], False),  # no disagreement
    ([("Alpha Mining Holdings", None, True), ("Omega Foods", None, True)], True),
])
def test_only_another_companys_conflicting_name_blocks_a_dated_row(others, refused):
    b = lookup(ALPHA, *others)
    assert (b.company_of("ZZ", "2023-01-01")[0] is None) is refused
    assert b.company_of("ZZ")[0] == "A"  # lookups without a day are unaffected


def log(conn, join):
    return dict(conn.execute("SELECT reason, rows FROM join_log WHERE join_name = ?", (join,)))


def test_every_join_is_logged(built):
    for join in ("turn_to_person", "filer_to_person", "mention_to_company"):
        assert log(built, join), join
    assert sum(log(built, "turn_to_person").values()) == 2


def rebuild(sources, tmp_path, *statements):
    c = sqlite3.connect(sources.db)
    for s in statements:
        c.execute(s)
    c.commit()
    out = tmp_path / "m.db"
    assert build.build(sources, out) == {}
    return sqlite3.connect(out)


def test_an_empty_join_is_still_logged(sources, tmp_path):
    conn = rebuild(sources, tmp_path, "DELETE FROM prices")
    assert log(conn, "price_to_company") == {"matched": 0}


def test_statement_without_a_hearing_is_counted(sources, tmp_path):
    conn = rebuild(sources, tmp_path, "INSERT INTO statements VALUES ('GONE', 0, 'Mr. Roe', 'x')")
    assert log(conn, "turn_to_person")["no_hearing"] == 1


@pytest.mark.parametrize("length, dated", [(20_000, True), (20_001, False)])
def test_an_answer_to_a_suspected_document_has_no_day(sources, tmp_path, length, dated):
    conn = rebuild(sources, tmp_path,
                   f"UPDATE statements SET text = substr(hex(zeroblob(20001)), 1, {length}) "
                   "WHERE seq = 0")
    assert (one(conn, "SELECT happened_on FROM model_answer")[0] is not None) is dated


@pytest.mark.parametrize("damage, expected", [
    ("UPDATE turn SET happened_on = '2030-01-01'", "turn: 2 rows public before they happened"),
    ("UPDATE turn SET happened_on = NULL, public_on = '2000-01-01'",
     "turn: 2 rows public before their hearing"),
])
def test_each_date_rule_alone(built, damage, expected):
    built.execute(damage)
    assert checks.dates(built) == [expected]
