# ruff: noqa: F811  (tests take the imported `db` fixture by name)
"""Limits and inputs that mutation testing showed no test was pinning."""

import json
import types
from datetime import date, timedelta

import pytest
from test_data_checks import H0, db, sql  # noqa: F401  (db is a fixture)

from congress_trades.quality import checks, nyse, snapshot


def run(conn, name):
    return checks.CHECKS[name].run(conn)


def prices(conn, symbol, values, start=date(2023, 1, 3)):
    """``values`` on consecutive trading days from ``start``."""
    days = nyse.trading_days(start, start + timedelta(len(values) * 2 + 10))
    conn.executemany("INSERT INTO prices VALUES (?,?,?)",
                     [(symbol, d.isoformat(), v) for d, v in zip(days, values, strict=False)])


# ---------------------------------------------------------------- bad dates must be reported
@pytest.mark.parametrize("statement", [
    "UPDATE prices SET day = '05/10/2023' WHERE symbol = 'BA' AND day = '2023-05-10'",
    "UPDATE price_coverage SET end = 'yesterday' WHERE symbol = 'BA'",
])
def test_a_badly_written_date_is_reported_not_a_crash(db, statement):
    db.execute(statement)
    assert checks.run_checks(db)["date_format"]


# ---------------------------------------------------------------- model answers
def test_short_names_and_none_are_not_looked_for():
    answer = json.dumps({"companies": ["Ford", "none", "GM", "Acme, Inc."]})
    assert checks._names(answer) == ["ford", "acme"]
    assert checks._names('{"companies": null}') == []


def hearing(conn, answers, turns=6):
    """A new hearing where turn i mentions only firm000i; ``answers``: (seq, firm numbers)."""
    for i in range(turns):
        conn.execute("INSERT INTO statements VALUES ('X', ?, 'Mr. Hill', ?)",
                     (i, f"about firm{i:04d} only"))
    for seq, firms in answers:
        conn.execute("INSERT INTO model_outputs (package_id, seq, task, model, output, "
                     "created_at) VALUES ('X', ?, 'combined', 'other', ?, 'now')",
                     (seq, json.dumps({"companies": [f"firm{f:04d}" for f in firms]})))
    misplaced, invented = checks._alignment(conn)
    return [m for m in misplaced if m.startswith("X:")], [i for i in invented if i.startswith("X:")]


@pytest.mark.parametrize("by", [-1, 1])
def test_two_companies_one_turn_off_name_the_direction(db, by):
    [problem], _ = hearing(db, [(2, [2 + by]), (4, [4 + by])])
    assert problem.startswith(f"X: 2 of 2 companies fit the statement at {by:+d}, 0 fit")


def test_one_company_is_too_little_to_call_a_shift(db):
    assert hearing(db, [(2, [3])]) == ([], [])


def test_a_tie_with_the_neighbour_is_not_a_shift(db):
    assert hearing(db, [(2, [2, 3])]) == ([], [])


def test_a_company_from_elsewhere_in_the_hearing_is_not_invented(db):
    assert hearing(db, [(0, [5])]) == ([], [])
    db.execute("DELETE FROM model_outputs WHERE package_id = 'X'")
    db.execute("DELETE FROM statements WHERE package_id = 'X'")
    assert len(hearing(db, [(0, [9])])[1]) == 1


def test_half_the_turns_matching_is_enough(db):
    db.execute(f"DELETE FROM statements WHERE {H0}")
    for i, who in enumerate(["Mr. Hill", "Sheriff Bouchard"]):
        db.execute("INSERT INTO statements VALUES ('CHRG-118hhrg0', ?, ?, 'x')", (i, who))
    assert run(db, "speakers") == []


@pytest.mark.parametrize("asset, listed, same", [
    ("The Walt Disney Company", "Disney (Walt) Company", True),  # first letters differ
    ("Acme Corporation", "Zeta Corporation", False),  # only a generic word in common
    ("J Kellogg", "M J Holdings", False),  # only an initial in common
])
def test_one_distinctive_word_in_common_is_needed(asset, listed, same):
    assert checks._same_company(asset, listed) is same


# ---------------------------------------------------------------- trades
# The brackets as the House form prints them.
FORM = [(1001, 15000), (15001, 50000), (50001, 100000), (100001, 250000), (250001, 500000),
        (500001, 1000000), (1000001, 5000000), (5000001, 25000000), (25000001, 50000000)]


@pytest.mark.parametrize("amount, lo, hi", [
    *((f"${a:,} - ${b:,}", a, b) for a, b in FORM),
    ("Over $50,000,000", 50000001, None), ("Spouse/DC Over $1,000,000", 1000001, None)])
def test_every_bracket_on_the_form(db, amount, lo, hi):
    db.execute("UPDATE ptr_transactions SET amount = ?, amount_low = ?, amount_high = ?",
               (amount, lo, hi))
    assert run(db, "trade_amounts") == []


def test_an_amount_that_is_neither_bracket_nor_dollars_is_reported(db):
    db.execute("UPDATE ptr_transactions SET amount = 'Unknown', amount_low = 1, "
               "amount_high = NULL WHERE doc_id = '20000000' AND seq = 0")
    assert len(run(db, "trade_amounts")) == 1


def test_an_empty_ticker_without_a_symbol_in_the_name_is_fine(db):
    db.execute("UPDATE ptr_transactions SET ticker = '', asset = 'Private Fund LP' "
               "WHERE doc_id = '20000000' AND seq = 0")
    assert run(db, "garbled_tickers") == []


# ---------------------------------------------------------------- prices
def test_no_prices_at_all(db):
    db.execute("DELETE FROM prices")
    assert run(db, "price_calendar") == []
    assert run(db, "price_ends") == []


def test_benchmark_absent(db):
    db.execute("DELETE FROM prices WHERE symbol = 'SPY'")
    assert run(db, "price_calendar") == ["SPY has no prices"]


def test_a_later_listing_is_not_a_hole(db):
    db.execute("DELETE FROM prices WHERE symbol = 'BA' AND day < '2023-05-10'")
    assert run(db, "price_calendar") == []


def test_history_downloaded_only_to_where_it_ends_is_complete(db):
    db.execute("DELETE FROM prices WHERE symbol = 'BA' AND day > '2023-06-01'")
    db.execute("UPDATE price_coverage SET end = '2023-06-01' WHERE symbol = 'BA'")
    assert run(db, "price_ends") == []


@pytest.mark.parametrize("middle, after, reported", [
    (200.0, 100.0, 1), (50.0, 100.0, 1), (199.0, 100.0, 0), (250.0, 100.0, 1),
    (300.0, 50.0, 0),  # moved again instead of going back
])
def test_spike_is_two_times_or_more_and_undone(db, middle, after, reported):
    prices(db, "ZZ", [100.0, middle, after])
    assert len(run(db, "price_spikes")) == reported


@pytest.mark.parametrize("shared, own, reported", [
    (10, 0, 1), (9, 0, 0), (11, 9, 1), (10, 10, 0)])
def test_same_price_needs_ten_days_and_most_of_the_shorter_history(db, shared, own, reported):
    same = [7.0 + i for i in range(shared)]
    prices(db, "ZZ", same + [500.0 + i for i in range(own)])
    prices(db, "YY", same + [900.0 + i for i in range(own)])
    assert len([p for p in run(db, "price_identity") if p.startswith(("YY", "ZZ"))]) == reported


def test_three_symbols_with_one_history_are_three_pairs(db):
    for s in ("XX", "YY", "ZZ"):
        prices(db, s, [7.0 + i for i in range(10)])
    assert len(run(db, "price_identity")) == 3


@pytest.mark.parametrize("n, reported", [(40, 0), (41, 1)])
def test_shift_needs_forty_returns(db, monkeypatch, n, reported):
    monkeypatch.setattr(checks.statistics, "correlation", _correlations(0.0, 0.9))
    db.execute("DELETE FROM prices WHERE symbol NOT IN ('SPY', 'BA')")
    db.execute("DELETE FROM prices WHERE symbol = 'BA' AND day > (SELECT day FROM prices WHERE "
               "symbol = 'BA' ORDER BY day LIMIT 1 OFFSET ?)", (n - 1,))
    assert len(run(db, "price_shift")) == reported  # n prices give n - 1 returns


def _correlations(same_day, lagged):
    """Stands in for ``statistics.correlation``: called for lags -1, 0 and +1 in turn."""
    calls = iter([0.0, same_day, lagged] * 20)
    return lambda x, y: next(calls)


@pytest.mark.parametrize("same_day, lagged, reported", [
    (0.0, 0.2, 0), (0.0, 0.21, 1),  # above 0.2
    (0.5, 0.65, 0), (0.5, 0.66, 1),  # and 0.15 better than the same day
])
def test_shift_thresholds(db, monkeypatch, same_day, lagged, reported):
    monkeypatch.setattr(checks.statistics, "correlation", _correlations(same_day, lagged))
    db.execute("DELETE FROM prices WHERE symbol NOT IN ('SPY', 'BA')")
    assert len(run(db, "price_shift")) == reported


def test_a_flat_history_does_not_crash_the_shift_check(db):
    db.execute("UPDATE prices SET adj_close = 5 WHERE symbol = 'BA'")
    assert run(db, "price_shift") == []


@pytest.mark.parametrize("ratio", [6, 7, 25, 30])
def test_rarer_split_ratios_are_seen(db, ratio):
    prices(db, "ZZ", [100.0 * ratio, 100.0])
    [problem] = [p for p in run(db, "price_jumps") if p.startswith("ZZ")]
    assert problem.endswith(f"a {ratio}-for-1 split")


@pytest.mark.parametrize("ratio, reported", [
    (2.09, 1), (2.11, 0), (1.91, 1), (1.89, 0)])
def test_a_jump_within_five_percent_of_a_split_is_listed(db, ratio, reported):
    prices(db, "ZZ", [100.0, 100.0 * ratio])
    assert len([p for p in run(db, "price_jumps") if p.startswith("ZZ")]) == reported


def test_late_entry_ignores_a_price_on_the_decision_day(db):
    prices(db, "ZZ", [1.0], date(2023, 3, 1))
    prices(db, "ZZ", [1.0], date(2023, 5, 1))
    assert checks.late_entries(db, [("ZZ", "2023-03-01")]) == [
        "ZZ: decided 2023-03-01, first price 2023-05-01"]


# ---------------------------------------------------------------- golden records and snapshot
def source(**kw):
    base = dict(MOVES=[], FILING_ROWS={}, TRADES=[], HEARINGS=[], STATEMENTS=[])
    return types.SimpleNamespace(**base | kw)


@pytest.mark.parametrize("stored, reported", [(105.9, 0), (106.2, 1)])
def test_known_market_day_may_differ_by_one_point(db, stored, reported):
    prices(db, "ZZ", [100.0, stored])
    day = db.execute("SELECT max(day) FROM prices WHERE symbol = 'ZZ'").fetchone()[0]
    assert len(checks.golden_records(db, source(MOVES=[("ZZ", day, 0.05)]))) == reported


def test_known_market_day_without_a_day_before(db):
    prices(db, "ZZ", [100.0])
    assert len(checks.golden_records(db, source(MOVES=[("ZZ", "2023-01-03", 0.05)]))) == 1


@pytest.mark.parametrize("kind, row", [
    ("HEARINGS", ("CHRG-118hhrg0", "2023-03-01", "2023-06-11")),
    ("STATEMENTS", ("CHRG-118hhrg0", 0, "Mr. Roe", "Turn 0.")),
])
def test_hearing_and_statement_that_differ_from_the_source(db, kind, row):
    assert len(checks.golden_records(db, source(**{kind: [row]}))) == 1


def test_snapshot_reports_fewer_rows_in_a_table_it_does_not_hash(db):
    before = json.loads(json.dumps(snapshot.take(db)))
    db.execute("DELETE FROM tickers WHERE symbol = 'BA'")
    [problem] = snapshot.compare(before, db)
    assert problem.startswith("tickers: ")


def test_snapshot_sees_later_history_scaled_down(db):
    before = json.loads(json.dumps(snapshot.take(db)))
    db.execute("UPDATE prices SET adj_close = adj_close * 0.4 "
               "WHERE symbol = 'BA' AND day >= '2023-05-01'")
    assert snapshot.compare(before, db) == ["prices: BA history changed shape"]


# ---------------------------------------------------------------- calendar
@pytest.mark.parametrize("year, good_friday", [
    (1954, "04-16"), (1981, "04-17"), (2000, "04-21"), (2008, "03-21"), (2019, "04-19"),
    (2038, "04-23"), (2049, "04-16"), (2076, "04-17"), (2285, "03-20")])
def test_good_friday_from_published_easter_dates(year, good_friday):
    assert date.fromisoformat(f"{year}-{good_friday}") in nyse.holidays(year)


def test_trading_days_include_both_ends_and_no_weekend():
    days = nyse.trading_days(date(2023, 3, 3), date(2023, 3, 6))
    assert days == [date(2023, 3, 3), date(2023, 3, 6)]
