"""Every data check must stay quiet on clean data and fail on deliberately broken data.

The clean database is built from literals below. Each corruption changes one thing, and names the
check that has to notice it.
"""

import json
import random
import sqlite3
import types
from datetime import date

import pytest

from congress_trades.quality import checks, golden, nyse, snapshot
from congress_trades.store import SCHEMA

NAMES = {"BA": "Boeing", "LMT": "Lockheed Martin", "WMT": "Walmart", "INTC": "Intel"}


def _series(rng, market, beta=1.2, noise=0.004):
    px, out = 100.0, []
    for m in market:
        px *= 1 + beta * m + rng.gauss(0, noise)
        out.append(px)
    return out


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    rng = random.Random(7)
    ex = conn.execute

    for i in range(4):
        pid = f"CHRG-118hhrg{i}"
        ex("INSERT INTO hearings VALUES (?,?,?,?,?,?,?,?,?)",
           (pid, f"Hearing {i}", "Finance", "HOUSE", 118, f"2023-03-0{i + 1}", "raw",
            f"2023-06-1{i}", "hsba00"))
        for role, name in (("member", "Ann Hill"), ("member", "Bob Foster"), ("witness", "Cy Roe")):
            ex("INSERT INTO participants VALUES (?,?,?,?,?,?,?,?)",
               (pid, name, role, "H1" if role == "member" else "", "", "", "", ""))
        for s in range(8):
            company = list(NAMES.values())[(i + s) % 4]
            ex("INSERT INTO statements VALUES (?,?,?,?)",
               (pid, s, ("Mr. Hill", "Mr. Foster", "Mr. Roe")[s % 3],
                f"Turn {s}. I want to ask about {company} and what it did in case {i}."))
            if s % 2 == 0:
                ex("INSERT INTO model_outputs (package_id, seq, task, model, output, created_at) "
                   "VALUES (?,?,?,?,?,?)", (pid, s, "combined", "m.gguf",
                                            json.dumps({"companies": [company]}), "2026-01-01"))

    listed = {s: f"{word} Listed Inc. Common Stock" for s, word in checks.EXPECTED.items()}
    listed |= {s: f"{n} Company Common Stock" for s, n in NAMES.items()}
    listed |= {f"OLD{i}": f.split("|")[0] for i, f in enumerate(checks.FORMER)}
    conn.executemany("INSERT INTO tickers VALUES (?,?,'N')", listed.items())

    days = [d.isoformat() for d in nyse.trading_days(date(2023, 1, 3), date(2023, 8, 31))]
    market = [rng.gauss(0, 0.01) for _ in days]
    for s in ("SPY", *NAMES):
        px = _series(rng, market, 1.0 if s == "SPY" else 1.2, 0 if s == "SPY" else 0.004)
        conn.executemany("INSERT INTO prices VALUES (?,?,?)",
                         [(s, d, p) for d, p in zip(days, px, strict=True)])
        ex("INSERT INTO price_coverage VALUES (?,?,?)", (s, days[0], days[-1]))

    for i in range(3):
        doc = f"2000000{i}"
        ex("INSERT INTO filings VALUES (?,?,?,?,?,?)",
           (doc, "Ann", f"Hill{i}", f"TX0{i}", 2023, "2023-05-20"))
        ex("INSERT INTO ptr_documents VALUES (?,'ok',5)", (doc,))
        for s in range(5):
            t = list(NAMES)[(i + s) % 4]
            ex("INSERT INTO ptr_transactions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (doc, s, "SP", f"{NAMES[t]} Company ({t})", "ST", t, "P" if s % 2 else "S",
                f"2023-04-0{s + 3}", "2023-05-02", "$1,001 - $15,000", 1001, 15000))
    conn.commit()
    return conn


SOURCE = types.SimpleNamespace(
    MOVES=[],
    FILING_ROWS={"20000000": 5},
    TRADES=[("20000000", "SP", "BA", "S", "2023-04-03", "2023-05-02", "$1,001 - $15,000")],
    HEARINGS=[("CHRG-118hhrg0", "2023-03-01", "2023-06-10")],
    STATEMENTS=[("CHRG-118hhrg0", 0, "Mr. Hill", "Turn 0. I want to ask about Boeing")])


def found_by(conn, before):
    """Names of the checks that report a problem."""
    out = {n for n, problems in checks.run_checks(conn).items() if problems}
    if "schema" in out:
        return out  # the rest can't run
    if checks.golden_records(conn, SOURCE):
        out.add("golden_records")
    if snapshot.compare(before, conn):
        out.add("snapshot")
    return out


def test_clean_data_is_quiet(db):
    assert found_by(db, json.loads(json.dumps(snapshot.take(db)))) == set()


def sql(*statements):
    def apply(conn):
        for s in statements:
            conn.execute(s)
    return apply


def rebuild(table, *statements):
    """Corrupt a table whose primary key would refuse the change, as a bad import could."""
    return sql(f"CREATE TABLE copy AS SELECT * FROM {table}", f"DROP TABLE {table}",
               f"ALTER TABLE copy RENAME TO {table}", *statements)


def merge_turns(conn):
    (a,), (b,) = conn.execute("SELECT text FROM statements WHERE package_id = 'CHRG-118hhrg0' "
                              "AND seq IN (3, 4) ORDER BY seq").fetchall()
    conn.execute("UPDATE statements SET text = ? WHERE package_id = 'CHRG-118hhrg0' AND seq = 3",
                 (f"{a} {b}",))
    conn.execute("DELETE FROM statements WHERE package_id = 'CHRG-118hhrg0' AND seq = 4")
    conn.execute("UPDATE statements SET seq = seq - 1 WHERE package_id = 'CHRG-118hhrg0' "
                 "AND seq > 4")


def shift_days(symbol, by):
    def apply(conn):
        rows = conn.execute("SELECT day, adj_close FROM prices WHERE symbol = ? ORDER BY day",
                            (symbol,)).fetchall()
        days = [d for d, _ in rows]
        moved = [(symbol, days[i + by], p) for i, (_, p) in enumerate(rows)
                 if 0 <= i + by < len(days)]
        conn.execute("DELETE FROM prices WHERE symbol = ?", (symbol,))
        conn.executemany("INSERT INTO prices VALUES (?,?,?)", moved)
    return apply


def duplicate_filing(conn):
    conn.execute("INSERT INTO filings SELECT '29999999', first, last, state_district, year, "
                 "filing_date FROM filings WHERE doc_id = '20000001'")
    conn.execute("INSERT INTO ptr_documents VALUES ('29999999', 'ok', 5)")
    conn.execute("INSERT INTO ptr_transactions SELECT '29999999', seq, owner, asset, asset_type, "
                 "ticker, tx_type, tx_date, notified_on, amount, amount_low, amount_high "
                 "FROM ptr_transactions WHERE doc_id = '20000001'")


H0 = "package_id = 'CHRG-118hhrg0'"
BROKEN = {
    # The testing session's list, in its order.
    "outputs shifted by one statement": (
        "output_alignment", sql(f"UPDATE model_outputs SET seq = seq + 1 WHERE {H0}")),
    "outputs of two hearings swapped": (
        "snapshot", sql(f"UPDATE model_outputs SET package_id = 'x' WHERE {H0}",
                        "UPDATE model_outputs SET package_id = 'CHRG-118hhrg0' "
                        "WHERE package_id = 'CHRG-118hhrg1'",
                        "UPDATE model_outputs SET package_id = 'CHRG-118hhrg1' "
                        "WHERE package_id = 'x'")),
    "answers belong to other statements throughout": (
        "output_alignment", sql("UPDATE model_outputs SET seq = 7 - seq")),
    "outputs name companies never mentioned": (
        "invented_companies", sql("UPDATE model_outputs SET output = '{\"companies\": "
                                f"[\"Pfizer\"]}}' WHERE {H0}")),
    "two turns merged": ("snapshot", merge_turns),
    "one turn deleted": ("statement_numbering",
                         sql(f"DELETE FROM statements WHERE {H0} AND seq = 3")),
    "2-for-1 split not adjusted": (
        "price_jumps", sql("UPDATE prices SET adj_close = adj_close * 2 "
                           "WHERE symbol = 'BA' AND day < '2023-05-01'")),
    "3-for-2 split not adjusted": (
        "price_jumps", sql("UPDATE prices SET adj_close = adj_close * 1.5 "
                           "WHERE symbol = 'BA' AND day < '2023-05-01'")),
    "history rescaled before a date": (
        "snapshot", sql("UPDATE prices SET adj_close = adj_close * 2 "
                        "WHERE symbol = 'BA' AND day < '2023-05-01'")),
    "another stock's prices": (
        "price_identity", sql("UPDATE prices SET adj_close = (SELECT p.adj_close FROM prices p "
                              "WHERE p.symbol = 'LMT' AND p.day = prices.day) "
                              "WHERE symbol = 'BA'")),
    "a day missing from every symbol": (
        "price_calendar", sql("DELETE FROM prices WHERE day = '2023-05-10'")),
    "a week missing from one symbol": (
        "price_calendar", sql("DELETE FROM prices WHERE symbol = 'BA' "
                              "AND day BETWEEN '2023-05-08' AND '2023-05-12'")),
    "a price on a holiday": (
        "price_calendar", sql("INSERT INTO prices VALUES ('BA', '2023-07-04', 100.0)")),
    "prices a day early": ("price_shift", shift_days("BA", -1)),
    "prices a day late": ("price_shift", shift_days("BA", 1)),
    "buys and sells swapped": (
        "golden_records", sql("UPDATE ptr_transactions SET tx_type = CASE tx_type WHEN 'P' "
                              "THEN 'S' ELSE 'P' END WHERE doc_id = '20000000'")),
    "buys and sells swapped elsewhere": (
        "snapshot", sql("UPDATE ptr_transactions SET tx_type = CASE tx_type WHEN 'P' "
                        "THEN 'S' ELSE 'P' END WHERE doc_id = '20000001'")),
    "trade day and month swapped": (
        "trade_dates", sql("UPDATE ptr_transactions SET tx_date = '2023-07-04' "
                           "WHERE doc_id = '20000000' AND seq = 4")),
    "trade in the year 2202": (
        "trade_dates", sql("UPDATE ptr_transactions SET tx_date = '2202-04-03' "
                           "WHERE doc_id = '20000000' AND seq = 0")),
    "notified after filing": (
        "trade_dates", sql("UPDATE ptr_transactions SET notified_on = '2023-05-21' "
                           "WHERE doc_id = '20000000' AND seq = 0")),
    "impossible dates everywhere": (
        "trade_dates_share", sql("UPDATE ptr_transactions SET notified_on = '2023-01-01'")),
    "amount one bracket up": (
        "trade_amounts", sql("UPDATE ptr_transactions SET amount_low = 15001 "
                             "WHERE doc_id = '20000000' AND seq = 0")),
    "last page lost": (
        "golden_records", sql("DELETE FROM ptr_transactions WHERE doc_id = '20000000' AND seq > 2",
                              "UPDATE ptr_documents SET transactions = 3 "
                              "WHERE doc_id = '20000000'")),
    "last page lost elsewhere": (
        "snapshot", sql("DELETE FROM ptr_transactions WHERE doc_id = '20000001' AND seq > 2",
                        "UPDATE ptr_documents SET transactions = 3 "
                        "WHERE doc_id = '20000001'")),
    "rows lost without a record": (
        "joins", sql("DELETE FROM ptr_transactions WHERE doc_id = '20000001' AND seq > 2")),
    "published before held": (
        "publication_date", sql(f"UPDATE hearings SET published_on = '2023-02-01' WHERE {H0}")),
    "published the same day": (
        "publication_date", sql(f"UPDATE hearings SET published_on = held_on WHERE {H0}")),
    "published on the download date": (
        "publication_date", sql("UPDATE hearings SET published_on = '2026-12-24'")),
    "unlisted symbol on a listed company": (
        "unlisted_tickers", sql("UPDATE ptr_transactions SET ticker = 'ZZZQ' "
                                "WHERE doc_id = '20000000' AND seq = 0")),
    "symbol reused by another company": (
        "reused_tickers", sql("UPDATE tickers SET name = 'Shoulder Innovations, Inc.' "
                              "WHERE symbol = 'BA'")),
    "same filing under a new number": ("duplicate_filings", duplicate_filing),
    "price is empty": (
        "price_values", rebuild("prices", "UPDATE prices SET adj_close = NULL "
                                          "WHERE symbol = 'BA' AND day = '2023-05-10'")),
    "price is text": (
        "allowed_values", sql("UPDATE prices SET adj_close = 'NaN' "
                              "WHERE symbol = 'BA' AND day = '2023-05-10'")),
    "price is zero": (
        "price_values", sql("UPDATE prices SET adj_close = 0 "
                            "WHERE symbol = 'BA' AND day = '2023-05-10'")),
    "ticker is the word None": (
        "required_values", sql("UPDATE ptr_transactions SET ticker = 'None' "
                               "WHERE doc_id = '20000000' AND seq = 0")),
    "speaker is empty": (
        "required_values", sql(f"UPDATE statements SET speaker = '' WHERE {H0} AND seq = 0")),
    # The testing session's second list.
    "same hearing under two ids": (
        "duplicate_hearings", sql("INSERT INTO statements SELECT 'CHRG-118hhrg9', seq, speaker, "
                                  f"text FROM statements WHERE {H0}")),
    "download stopped early": (
        "price_ends", sql("DELETE FROM prices WHERE symbol = 'BA' AND day > '2023-06-01'")),
    "one price in cents": (
        "price_spikes", sql("UPDATE prices SET adj_close = adj_close * 100 "
                            "WHERE symbol = 'BA' AND day = '2023-05-10'")),
    # Structure, and the problems the audit found.
    "a column is missing": ("schema", sql("ALTER TABLE hearings DROP COLUMN committee_id")),
    "duplicate statement": (
        "unique_keys", rebuild("statements", "INSERT INTO statements SELECT * FROM statements "
                                             f"WHERE {H0} AND seq = 7")),
    "output stored twice": (
        "unique_keys", sql("INSERT INTO model_outputs (package_id, seq, task, model, output, "
                           "created_at) SELECT package_id, seq, task, model, output, created_at "
                           "FROM model_outputs WHERE id = 1")),
    "unknown trade type": (
        "allowed_values", sql("UPDATE ptr_transactions SET tx_type = 'B' "
                              "WHERE doc_id = '20000000' AND seq = 0")),
    "American date format": (
        "date_format", sql("UPDATE filings SET filing_date = '05/20/2023' "
                           "WHERE doc_id = '20000000'")),
    "date that doesn't exist": (
        "date_format", sql("UPDATE ptr_transactions SET tx_date = '2023-02-30' "
                           "WHERE doc_id = '20000000' AND seq = 0")),
    "hearing deleted": ("joins", sql(f"DELETE FROM hearings WHERE {H0}")),
    "output with no statement": (
        "joins", sql(f"UPDATE model_outputs SET seq = 99 WHERE {H0} AND seq = 6")),
    "hearing with nobody listed": (
        "hearings_without_people", sql(f"DELETE FROM participants WHERE {H0}")),
    "speaker details never downloaded": ("people_present", sql("DELETE FROM participants")),
    "speakers match nobody": (
        "speakers", sql(f"UPDATE statements SET speaker = 'Sheriff Bouchard' WHERE {H0}")),
    "appended document stored as speech": (
        "long_statements", sql("UPDATE statements SET text = text || hex(zeroblob(10001)) "
                               f"WHERE {H0} AND seq = 1")),
    "statement longer than the model reads": (
        "truncated_outputs", sql("UPDATE statements SET text = text || hex(zeroblob(3001)) "
                                 f"WHERE {H0} AND seq = 0")),
    "large company not listed": (
        "expected_listings", sql("DELETE FROM tickers WHERE symbol = 'UPS'")),
    "failed bank not listed": (
        "former_listings", sql("DELETE FROM tickers WHERE name = 'Signature Bank'")),
    "ticker with garbled letters": (
        "garbled_tickers", sql("UPDATE ptr_transactions SET ticker = '', asset = 'Apple Inc. "
                               "(AAPl)' WHERE doc_id = '20000000' AND seq = 0")),
    "scanned filing": (
        "unread_filings", sql("INSERT INTO filings VALUES ('8000001', 'Ro', 'Doe', 'CA17', 2023, "
                              "'2023-05-20')",
                              "INSERT INTO ptr_documents VALUES ('8000001', 'no text layer', 0)")),
}


@pytest.mark.parametrize("corruption", BROKEN)
def test_corruption_is_caught(db, corruption):
    expected, break_it = BROKEN[corruption]
    before = json.loads(json.dumps(snapshot.take(db)))
    break_it(db)
    assert expected in found_by(db, before)


def test_every_check_is_shown_to_fail():
    assert set(checks.CHECKS) - {name for name, _ in BROKEN.values()} == set()


def test_what_the_tables_alone_cannot_show(db):
    """Recorded so nobody assumes otherwise: with no snapshot, and outside the documents that
    were read by hand, a swapped buy and sell looks like any other trade."""
    db.execute("UPDATE ptr_transactions SET tx_type = CASE tx_type WHEN 'P' THEN 'S' ELSE 'P' END "
               "WHERE doc_id = '20000001'")
    assert not any(checks.run_checks(db).values())
    assert checks.golden_records(db, SOURCE) == []


# ---------------------------------------------------------------- edges of single checks
def test_late_entry_allows_a_short_halt_but_not_a_later_listing(db):
    db.execute("DELETE FROM prices WHERE symbol = 'BA' AND day < '2023-06-01'")
    # LMT has no price on the entry day only: a one-day halt.
    db.execute("DELETE FROM prices WHERE symbol = 'LMT' AND day = '2023-03-02'")
    events = [("BA", "2023-03-01"),   # listed three months later
              ("BA", "2023-05-31"),   # listed the day after the decision
              ("LMT", "2023-03-01"),  # halted on the entry day
              ("WMT", "2023-03-01"),
              ("BA", "2023-08-31"),   # too recent: no later price
              ("GONE", "2023-03-01")]  # no prices at all
    assert checks.late_entries(db, events) == ["BA: decided 2023-03-01, first price 2023-06-01"]


def test_late_entry_limit_is_seven_calendar_days(db):
    db.execute("DELETE FROM prices WHERE symbol = 'BA' AND day < '2023-03-08'")
    assert checks.late_entries(db, [("BA", "2023-03-01")]) == []  # exactly 7 days
    assert len(checks.late_entries(db, [("BA", "2023-02-28")])) == 1  # 8 days


def test_snapshot_accepts_new_rows_and_a_later_dividend(db):
    before = json.loads(json.dumps(snapshot.take(db)))
    db.execute("UPDATE prices SET adj_close = adj_close * 0.9936 WHERE symbol = 'BA'")
    db.execute("INSERT INTO model_outputs (package_id, seq, task, model, output, created_at) "
               "VALUES ('CHRG-118hhrg0', 1, 'combined', 'm.gguf', '{}', '2026-01-02')")
    db.execute("INSERT INTO filings VALUES ('20000009', 'Al', 'Roe', 'TX09', 2023, '2023-06-01')")
    assert snapshot.compare(before, db) == []


def test_live_hearings_are_public_the_day_they_are_held(db):
    db.execute("UPDATE hearings SET package_id = 'LIVE-1', published_on = held_on WHERE " + H0)
    assert checks.CHECKS["publication_date"].run(db) == []


def test_exact_dollar_amounts_are_valid(db):
    db.execute("UPDATE ptr_transactions SET amount = '$4,450.50', amount_low = 4450, "
               "amount_high = 4450 WHERE doc_id = '20000000' AND seq = 0")
    assert checks.CHECKS["trade_amounts"].run(db) == []


@pytest.mark.parametrize("asset, listed, same", [
    ("Exxon Mobil Corporation Common Stock", "ExxonMobil Holdings Corporation Common Stock", True),
    ("3M Company", "3M Company Common Stock", True),
    ("General Electric Company", "GE Aerospace Common Stock", False),  # renamed: worth a look
    ("Silvergate Capital Corporation Class A", "Shoulder Innovations, Inc. Common Stock", False),
    ("BB&T Corporation", "Beacon Financial Corporation Common stock", False),
])
def test_company_names_are_compared_by_their_own_words(asset, listed, same):
    assert checks._same_company(asset, listed) is same


def test_model_limit_matches_the_prompt_code():
    from congress_trades.llm.tasks import MAX_STATEMENT_CHARS
    assert checks.MODEL_SEES == MAX_STATEMENT_CHARS


# NYSE's published holiday calendars, typed in.
HOLIDAYS = {
    2022: "01-17 02-21 04-15 05-30 06-20 07-04 09-05 11-24 12-26",
    2023: "01-02 01-16 02-20 04-07 05-29 06-19 07-04 09-04 11-23 12-25",
    2024: "01-01 01-15 02-19 03-29 05-27 06-19 07-04 09-02 11-28 12-25",
    2025: "01-01 01-09 01-20 02-17 04-18 05-26 06-19 07-04 09-01 11-27 12-25",
    2026: "01-01 01-19 02-16 04-03 05-25 06-19 07-03 09-07 11-26 12-25",
}


@pytest.mark.parametrize("year", HOLIDAYS)
def test_nyse_holidays(year):
    assert sorted(d.strftime("%m-%d") for d in nyse.holidays(year)) == HOLIDAYS[year].split()


def test_new_years_day_on_a_saturday_is_not_moved():
    assert date(2021, 12, 31) in nyse.trading_days(date(2021, 12, 27), date(2022, 1, 3))


def test_golden_records_are_internally_consistent():
    assert {t[0] for t in golden.TRADES} == set(golden.FILING_ROWS)
    assert all(held < published for _, held, published in golden.HEARINGS)


def test_a_price_on_the_decision_day_is_not_an_entry(db):
    db.executemany("INSERT INTO prices VALUES ('ZZ',?,10.0)", [("2023-03-01",), ("2023-05-01",)])
    assert checks.late_entries(db, [("ZZ", "2023-03-01")]) == [
        "ZZ: decided 2023-03-01, first price 2023-05-01"]
