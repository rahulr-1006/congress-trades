"""Disagreement rules, ID stability, symbol lookup, member matching and date flags."""
# ruff: noqa: F811  (tests take the imported fixtures by name)

import json
import sqlite3

import pytest
from test_merged import built, one, sources  # noqa: F401  (fixtures)

from congress_trades.merged import build, listings, members


def ev(source, name, seen=None, symbol="ZZ"):
    return listings.Evidence(source, symbol, name, "N", seen, f"{source}:{name}:{seen}")


def groups(*evidence):
    return {g.key: g for g in listings.group_evidence(list(evidence), {})}


# ---------------------------------------------------------------- disagreement
@pytest.mark.parametrize("start, conflict", [("2022-03-01", True), ("2022-03-02", False)])
def test_periods_that_touch_are_a_disagreement(start, conflict):
    g = groups(ev("symbol_file", "Alpha Inc.", "2022-01-01"),
               ev("symbol_file", "Alpha Inc.", "2022-03-01"),
               ev("symbol_file", "Omega Inc.", start))
    assert [x.conflict for x in g.values()] == [conflict, conflict]


def test_an_earlier_or_later_name_is_a_reused_symbol_in_either_order():
    a, b = ev("symbol_file", "Alpha Inc.", "2022-01-01"), ev("sec", "Omega Inc.", "2024-01-01")
    for order in ((a, b), (b, a)):
        assert not any(x.conflict for x in groups(*order).values())


def test_only_the_house_filing_loses_to_a_better_source():
    for order in (("house_filing", "symbol_file"), ("symbol_file", "house_filing")):
        g = groups(ev(order[0], "Alpha Inc."), ev(order[1], "Omega Inc."))
        lost = {x.items[0].source for x in g.values() if x.conflict}
        assert lost == {"house_filing"}
    # One filing next to the better source does not make a group filing-only.
    g = groups(ev("house_filing", "Alpha Inc."), ev("symbol_file", "Alpha Inc."),
               ev("symbol_file", "Omega Inc."))
    assert all(x.conflict for x in g.values())


def test_certainty_dates_and_best_evidence():
    one_item = groups(ev("symbol_file", "Alpha Inc.", "2022-01-01"))["alpha"]
    assert one_item.certainty == "single"
    g = groups(ev("house_filing", "Alpha Inc.", "2021-01-01"),
               ev("symbol_file", "Alpha Corp", "2022-01-01"),
               ev("symbol_file", "Alpha Co", "2023-01-01"),
               ev("stored_list", "Alpha Ltd"))["alpha"]
    assert (g.certainty, g.first_seen, g.last_seen) == ("seen", "2021-01-01", "2023-01-01")
    assert g.best.name == "Alpha Co"  # best source, then the latest day
    stated = groups(ev("sec", "Alpha Inc."))["alpha"]
    assert stated.certainty == "stated"
    stated.conflict = True
    assert stated.certainty == "conflict"


# ---------------------------------------------------------------- company IDs
def assigned(path, *evidence):
    ids = listings.CompanyIds(path)
    found = listings.group_evidence(list(evidence), {})
    ids.assign(found)
    ids.save()
    return {(g.symbol, g.key): g.company_id for g in found}


def test_ids_survive_and_new_ones_come_after(tmp_path):
    path = tmp_path / "keys" / "ids.csv"
    alpha, omega = ev("sec", "Alpha Inc.", symbol="AA"), ev("sec", "Omega Inc.", symbol="OO")
    first = assigned(path, omega)
    second = assigned(path, alpha, omega)
    assert second["OO", "omega"] == first["OO", "omega"] == "C000001"
    assert second["AA", "alpha"] == "C000002"
    # A second share class joins the company it belongs to.
    third = assigned(path, alpha, ev("sec", "Alpha Inc.", symbol="AAA"))
    assert third["AAA", "alpha"] == "C000002"


def test_same_name_on_unrelated_symbols_is_two_companies(tmp_path):
    got = assigned(tmp_path / "ids.csv", ev("sec", "Alpha Inc.", symbol="FBNC"),
                   ev("sec", "Alpha Inc.", symbol="FBP"))
    assert len(set(got.values())) == 2


# ---------------------------------------------------------------- symbol -> company
def lookup(*rows):
    b = build.Build.__new__(build.Build)
    b.by_symbol = {"ZZ": [listings.Group("ZZ", k, [ev("sec", k, d) for d in days],
                                         company_id=cid) for k, cid, days in rows]}
    return b


@pytest.mark.parametrize("day, company", [
    ("2020-01-01", "A"), ("2020-12-31", "A"), ("2022-06-01", "B"), ("2021-06-01", None),
    (None, None)])
def test_a_reused_symbol_is_read_by_date(day, company):
    b = lookup(("a", "A", ["2020-01-01", "2020-12-31"]), ("b", "B", ["2022-01-01", "2022-12-31"]))
    how = "seen_range" if company else "conflict"
    assert b.company_of("ZZ", day) == (company, how)


def test_overlapping_periods_are_not_guessed_and_unknown_is_unlisted():
    b = lookup(("a", "A", ["2020-01-01", "2020-12-31"]), ("b", "B", ["2020-01-01", "2020-12-31"]))
    assert b.company_of("ZZ", "2020-06-01") == (None, "conflict")
    assert b.company_of("QQ", "2020-06-01") == (None, "unlisted")


# ---------------------------------------------------------------- members
def person(bio, last, district, first="Ann", state="TX", type="rep", end="2027-01-03"):
    return {"id": {"bioguide": bio}, "name": {"first": first, "last": last},
            "terms": [{"type": type, "state": state, "district": district,
                       "start": "2011-01-03", "end": end}]}


@pytest.fixture
def roster(tmp_path):
    (tmp_path / "legislators-current.json").write_text(json.dumps([
        person("A1", "Hill", 1), person("A2", "Hill", 2, "Bea"), person("A3", "Hill", 2, "Cal"),
        person("B1", "Pallone, Jr.", 6), person("W1", "Wasserman Schultz", 25),
        person("S1", "Stone", 0, type="sen"), person("O1", "Old", 1, end="2011-01-03")]))
    (tmp_path / "legislators-historical.json").write_text("[]")
    return members.Roster(members.load(tmp_path))


@pytest.mark.parametrize("first, last, seat, bio, rule", [
    ("Zed", "Hill", "TX01", "A1", "surname_state"),  # district settles it
    ("Cal", "Hill", "TX02", "A3", "surname_state"),  # first name settles the rest
    ("Zed", "Hill", "TX02", None, "several"),
    ("Zed", "Hill", "TX09", None, "several"),
    ("Ann", "Hill", "CA01", None, "none"),
    ("Frank", "Pallone", "NJ06", None, "none"),
    ("Frank", "Pallone", "TX06", "B1", "surname_state"),
    ("Deb", "Schultz", "TX25", "W1", "surname_state"),
    ("Ann", "", "TX01", None, "none"),
    ("Sam", "Stone", "TX00", None, "none"),  # senators don't file with the House
    ("Ann", "Old", "TX01", None, "none"),  # left before 2012
])
def test_filer_matching(roster, first, last, seat, bio, rule):
    member, how = roster.match(first, last, seat)
    assert (member and member.bioguide_id, how) == (bio, rule)


# ---------------------------------------------------------------- dates
@pytest.mark.parametrize("traded, notified, flagged", [
    ("2023-05-01", "2023-05-01", False),  # filed the same day
    ("2023-05-02", "2023-05-02", True),  # traded after filing
    ("2023-04-01", "2023-05-02", True),  # notified after filing
    ("2023-04-02", "2023-04-01", True),  # notified before the trade
    ("2012-04-04", "2012-04-04", False), ("2012-04-03", "2012-04-04", True)])
def test_impossible_date_rules(sources, tmp_path, traded, notified, flagged):
    c = sqlite3.connect(sources.db)
    c.execute("UPDATE ptr_transactions SET tx_date = ?, notified_on = ? "
              "WHERE doc_id = 'late' AND seq = 1", (traded, notified))
    c.commit()
    out = tmp_path / "m.db"
    assert build.build(sources, out) == {}
    flag, happened = one(sqlite3.connect(out), "SELECT date_flag, happened_on FROM trade "
                         "WHERE doc_id = 'late' AND seq = 1")
    assert (flag, happened) == (("impossible_dates", None) if flagged else (None, traded))


def test_trade_counts_in_the_join_log(built):
    def log(join):
        return dict(built.execute("SELECT reason, rows FROM join_log WHERE join_name = ?",
                                  (join,)))

    assert log("trade_to_company") == {"matched": 3, "conflict": 1}
    assert log("trade_to_duplicate") == {"matched": 3, "duplicate": 1}


def test_two_lots_refiled_match_one_for_one(sources, tmp_path):
    c = sqlite3.connect(sources.db)
    # A second identical lot in the first filing, and both lots again in the later one.
    for doc, seq in (("early", 9), ("late", 8)):
        c.execute("INSERT INTO ptr_transactions SELECT ?, ?, owner, asset, asset_type, ticker, "
                  "tx_type, tx_date, notified_on, amount, amount_low, amount_high FROM "
                  "ptr_transactions WHERE doc_id = 'early' AND seq = 1", (doc, seq))
    c.commit()
    out = tmp_path / "m.db"
    assert build.build(sources, out) == {}
    rows = sqlite3.connect(out).execute(
        "SELECT doc_id, seq, duplicate_of FROM trade WHERE symbol_as_read = 'BA' AND "
        "tx_date_as_filed = '2022-04-01' ORDER BY doc_id, seq").fetchall()
    assert rows == [("early", 1, None), ("early", 9, None),
                    ("late", 0, "early#1"), ("late", 8, "early#9")]
