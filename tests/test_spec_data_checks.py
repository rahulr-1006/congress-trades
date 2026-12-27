# ruff: noqa: F811  (tests take the imported `db` fixture by name)
"""Ways past the data checks, and the exact limits their documentation gives.

Each limit is tested on both sides. Expected values come from docs/DATA_CHECKS.md, from the
exchange's calendar or from hand counts, not from running the checks.
"""

import json
import types

import pytest
from test_data_checks import H0, db, shift_days, sql  # noqa: F401  (db is a fixture)

from congress_trades.quality import checks, snapshot


def run(conn, name):
    return checks.CHECKS[name].run(conn)


def scale(factor, where):
    return sql(f"UPDATE prices SET adj_close = adj_close * {factor} WHERE symbol = 'BA' "
               f"AND day {where}")


# ---------------------------------------------------------------- prices
def test_every_price_a_day_early_is_caught_by_a_known_market_day(db):
    """All series still agree with each other, so only an outside fact can show it."""
    before, day = [r[0] for r in db.execute(
        "SELECT day FROM prices WHERE symbol = 'SPY' AND day <= '2023-05-10' "
        "ORDER BY day DESC LIMIT 2")][::-1]
    a, b = (db.execute("SELECT adj_close FROM prices WHERE symbol = 'SPY' AND day = ?",
                       (d,)).fetchone()[0] for d in (before, day))
    db.execute("UPDATE prices SET adj_close = adj_close * ? WHERE symbol = 'SPY' AND day >= ?",
               (1.055 * a / b, day))  # make 10 May 2023 a +5.5% day
    src = types.SimpleNamespace(MOVES=[("SPY", day, 0.055)], FILING_ROWS={}, TRADES=[],
                                HEARINGS=[], STATEMENTS=[])
    assert checks.golden_records(db, src) == []
    for (s,) in db.execute("SELECT DISTINCT symbol FROM prices").fetchall():
        shift_days(s, -1)(db)
    assert not any(checks.run_checks(db).values())
    assert len(checks.golden_records(db, src)) == 1


@pytest.mark.parametrize("ratio", [1.5, 2, 3, 4, 5, 8, 10, 15, 20, 50])
@pytest.mark.parametrize("reverse", [False, True])
def test_common_split_ratios_are_seen(db, ratio, reverse):
    scale(1 / ratio if reverse else ratio, "< '2023-05-01'")(db)
    [problem] = run(db, "price_jumps")
    assert problem.startswith("BA 2023-05-01") and problem.endswith(f"a {ratio:g}-for-1 split")


def test_a_single_wrong_price_is_not_mistaken_for_news(db):
    scale(2, "> '2023-05-10'")(db)
    assert run(db, "price_spikes") == []  # doubled and stayed there
    scale(1.6, "= '2023-03-15'")(db)
    assert run(db, "price_spikes") == []  # real news has moved a stock this far for one day
    scale(0.01, "= '2023-04-12'")(db)
    [problem] = run(db, "price_spikes")
    assert problem.startswith("BA 2023-04-12")


@pytest.mark.parametrize("last, reported", [("2023-08-24", 0), ("2023-08-23", 1)])
def test_a_history_may_end_a_week_before_the_others(db, last, reported):
    db.execute("DELETE FROM prices WHERE symbol = 'BA' AND day > ?", (last,))
    assert len(run(db, "price_ends")) == reported


def test_downloaded_company_without_prices_is_listed(db):
    db.execute("DELETE FROM prices WHERE symbol = 'BA'")
    assert run(db, "price_ends") == ["BA: no prices, though marked as downloaded"]


def test_benchmark_must_reach_the_last_day(db):
    db.execute("DELETE FROM prices WHERE symbol = 'SPY' AND day > '2023-08-30'")
    assert len(run(db, "price_calendar")) == 1


@pytest.mark.parametrize("symbol, days, reported", [
    ("BA", ["2023-05-10", "2023-05-11"], 0),
    ("BA", ["2023-05-10", "2023-05-11", "2023-06-14"], 1),
    ("SPY", ["2023-05-10"], 1)])
def test_two_missing_days_are_allowed_but_none_in_the_benchmark(db, symbol, days, reported):
    for d in days:
        db.execute("DELETE FROM prices WHERE symbol = ? AND day = ?", (symbol, d))
    assert len(run(db, "price_calendar")) == reported


# ---------------------------------------------------------------- answers and hearings
def answers(conn, own, misplaced):
    """One hearing where ``own`` answers fit their statement and ``misplaced`` fit only a
    statement three turns away."""
    conn.execute("DELETE FROM model_outputs")
    conn.execute(f"DELETE FROM statements WHERE {H0}")
    n = own + misplaced
    for i in range(n + 3):
        conn.execute("INSERT INTO statements VALUES ('CHRG-118hhrg0', ?, 'Mr. Hill', ?)",
                     (i, f"about firm{i:04d} only"))
    for i in range(n):
        name = f"firm{i if i < own else i + 3:04d}"
        conn.execute("INSERT INTO model_outputs (package_id, seq, task, model, output, "
                     "created_at) VALUES ('CHRG-118hhrg0', ?, 'combined', 'm', ?, 'now')",
                     (i, json.dumps({"companies": [name]})))


@pytest.mark.parametrize("own, misplaced, reported", [(90, 10, 0), (89, 11, 1)])
def test_ninety_percent_of_companies_must_be_in_their_statement(db, own, misplaced, reported):
    answers(db, own, misplaced)
    assert len(run(db, "output_alignment")) == reported


@pytest.mark.parametrize("companies", [5, "Boeing", {"name": "Boeing"}, True])
def test_malformed_company_list_is_reported_not_a_crash(db, companies):
    db.execute("UPDATE model_outputs SET output = ? WHERE id = 1",
               (json.dumps({"companies": companies}),))
    assert len(run(db, "output_alignment")) == 1


@pytest.mark.parametrize("same, reported", [(5, 0), (6, 1)])
def test_five_percent_of_hearings_may_share_a_publication_date(db, same, reported):
    for i in range(96):
        day = "2024-05-01" if i < same else f"2024-{6 + i // 28:02d}-{i % 28 + 1:02d}"
        db.execute("INSERT INTO hearings SELECT ?, title, committee, chamber, congress, held_on, "
                   f"raw_text, ?, committee_id FROM hearings WHERE {H0}", (f"X{i}", day))
    assert len(run(db, "publication_date")) == reported


@pytest.mark.parametrize("empty, reported", [(1, 0), (2, 1)])
def test_one_percent_of_hearings_may_list_nobody(db, empty, reported):
    for i in range(96):
        db.execute("INSERT INTO hearings SELECT ?, title, committee, chamber, congress, held_on, "
                   f"raw_text, published_on, committee_id FROM hearings WHERE {H0}", (f"X{i}",))
        if i >= empty:
            db.execute("INSERT INTO participants VALUES (?,'A B','member','','','','','')",
                       (f"X{i}",))
    assert len(run(db, "people_present")) == reported


# ---------------------------------------------------------------- trades and listings
@pytest.mark.parametrize("bad, reported", [(1, 0), (2, 1)])
def test_one_percent_of_trades_may_have_impossible_dates(db, bad, reported):
    for i in range(85):
        db.execute("INSERT INTO ptr_transactions SELECT doc_id, ?, owner, asset, asset_type, "
                   "ticker, tx_type, tx_date, notified_on, amount, amount_low, amount_high FROM "
                   "ptr_transactions WHERE doc_id = '20000000' AND seq = 0", (100 + i,))
    db.execute("UPDATE ptr_transactions SET tx_date = '2023-05-21' WHERE seq BETWEEN 100 AND ?",
               (99 + bad,))
    assert len(run(db, "trade_dates")) == bad
    assert len(run(db, "trade_dates_share")) == reported


def test_dates_on_the_limit_are_possible(db):
    db.execute("UPDATE ptr_transactions SET tx_date = '2023-05-20', notified_on = '2023-05-20'")
    assert run(db, "trade_dates") == []  # traded, notified and filed on one day


def test_names_attached_to_the_wrong_symbols(db):
    a, b = (db.execute("SELECT name FROM tickers WHERE symbol = ?", (s,)).fetchone()[0]
            for s in ("AAPL", "MSFT"))
    db.execute("UPDATE tickers SET name = ? WHERE symbol = 'AAPL'", (b,))
    db.execute("UPDATE tickers SET name = ? WHERE symbol = 'MSFT'", (a,))
    assert len(run(db, "expected_listings")) == 2


@pytest.mark.parametrize("change", ["party = 'R'", "bioguide_id = 'H2'"])
def test_snapshot_covers_the_people(db, change):
    before = json.loads(json.dumps(snapshot.take(db)))
    db.execute(f"UPDATE participants SET {change} WHERE {H0} AND name = 'Ann Hill'")
    assert snapshot.compare(before, db) == ["participants: CHRG-118hhrg0 changed"]
