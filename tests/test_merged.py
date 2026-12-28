import json
import re
import sqlite3
from pathlib import Path

import pytest

from congress_trades.merged import build, checks, listings
from congress_trades.merged.schema import SCHEMA
from congress_trades.store import SCHEMA as SOURCE_SCHEMA

DOC = Path(__file__).parents[1] / "docs" / "DATASET_DESIGN.md"
SQL = re.findall(r"```sql\n(.*?)```", DOC.read_text(), re.S)
KNOWN, ENTRY = [q for q in SQL[1].split(";") if "SELECT" in q]


def _member(bio, last, district, first="Ann"):
    return {"id": {"bioguide": bio}, "name": {"first": first, "last": last},
            "terms": [{"type": "rep", "state": "TX", "district": district,
                       "start": "2021-01-03", "end": "2027-01-03"}]}


@pytest.fixture
def sources(tmp_path):
    db = tmp_path / "source.db"
    c = sqlite3.connect(db)
    c.executescript(SOURCE_SCHEMA)
    add = c.executemany
    add("INSERT INTO tickers VALUES (?,?,'N')", [
        ("BA", "Boeing Company Common Stock"), ("NICE", "Nice Ltd."),
        ("SI", "Shoulder Innovations, Inc. Common Stock"), ("GE", "GE Aerospace Common Stock")])
    add("INSERT INTO hearings VALUES (?,'T','Finance','HOUSE',118,?,'raw',?,'hsba00')",
        [("H1", "2023-03-01", "2023-06-01")])
    add("INSERT INTO participants VALUES ('H1',?,'member',?,'R','TX','H','')",
        [("Ann Carter", "C1"), ("Bob Carter", "C2")])
    add("INSERT INTO statements VALUES ('H1',?,?,?)", [
        (0, "Mr. Carter", "Nice to see you. I want to ask about Boeing today."),
        (1, "Mr. Roe", "Boeing " + "x" * 20_001)])
    add("INSERT INTO model_outputs (package_id, seq, task, model, output, created_at) "
        "VALUES ('H1',0,?,?,?,'t')", [
            ("combined", "qwen2.5.gguf", "{}"),
            ("exposure", "llama-3.1-8b.gguf", json.dumps({"exposures": [
                {"company": "GE Aerospace", "link": "user", "direction": "negative",
                 "mechanism": "m"},
                {"company": "Nobody Such", "link": "user", "direction": "negative",
                 "mechanism": "m"}], "unlisted": ["Private Co"]}))])
    add("INSERT INTO filings VALUES (?,'Ann','Hill','TX01',2023,?)",
        [("early", "2022-05-01"), ("late", "2023-05-01")])
    add("INSERT INTO ptr_documents VALUES (?,'ok',0)", [("early",), ("late",)])
    trade = ("INSERT INTO ptr_transactions VALUES (?,?,'',?,'ST',?,'P',?,?,"
             "'$1,001 - $15,000',1001,15000)")
    add(trade, [
        ("early", 0, "Silvergate Capital Corporation (SI)", "SI", "2022-04-01", "2022-04-02"),
        ("early", 1, "Boeing Company (BA)", "BA", "2022-04-01", "2022-04-02"),
        ("late", 0, "Boeing Company (BA)", "BA", "2022-04-01", "2022-04-02"),
        ("late", 1, "Boeing Company (BA)", "BA", "2023-12-01", "2023-04-02")])
    add("INSERT INTO prices VALUES (?,?,10.0)", [
        ("SPY", "2023-06-02"), ("BA", "2023-06-09"), ("ZZZ", "2023-06-02")])
    c.commit()
    c.close()
    folder = tmp_path / "legislators"
    folder.mkdir()
    (folder / "legislators-current.json").write_text(json.dumps([_member("H9", "Hill", 1)]))
    (folder / "legislators-historical.json").write_text("[]")
    return build.Sources(db, folder, keys=tmp_path / "keys")


@pytest.fixture
def built(sources, tmp_path):
    out = tmp_path / "merged.db"
    assert build.build(sources, out) == {}
    return sqlite3.connect(out)


def one(conn, sql, *args):
    return conn.execute(sql, args).fetchone()


def company(conn, symbol):
    return one(conn, "SELECT company_id FROM listing WHERE symbol = ? AND company_id IS NOT NULL",
               symbol)[0]


def test_schema_matches_the_design():
    def columns(ddl):
        c = sqlite3.connect(":memory:")
        c.executescript(ddl)
        return {(t, *r[1:4]) for t, in c.execute("SELECT name FROM sqlite_master WHERE "
                "type = 'table'") for r in c.execute(f"PRAGMA table_info({t})")}
    assert columns(SCHEMA) == columns(SQL[0])


def test_reused_symbol_keeps_the_better_source(built):
    # The stored list is undated, so it can't be told apart from the filing: the filing loses.
    assert one(built, "SELECT company_id, company_match FROM trade WHERE doc_id='early' AND "
                      "seq=0") == (None, "conflict")


def test_later_refiling_never_hides_the_trade(built):
    rows = built.execute("SELECT doc_id, seq, duplicate_of FROM trade WHERE symbol_as_read='BA' "
                         "ORDER BY doc_id, seq").fetchall()
    assert rows == [("early", 1, None), ("late", 0, "early#1"), ("late", 1, None)]


def test_impossible_dates_have_no_happened_on(built):
    assert one(built, "SELECT happened_on, date_flag FROM trade WHERE doc_id='late' AND seq=1"
               ) == (None, "impossible_dates")


def test_people(built):
    assert one(built, "SELECT person_id, match_rule FROM filer") == ("H9", "surname_state")
    assert one(built, "SELECT person_match FROM turn WHERE seq=0") == ("several",)


def test_mentions(built):
    rows = built.execute("SELECT seq, matched_text, happened_on FROM mention ORDER BY seq")
    assert rows.fetchall() == [(0, "Boeing", "2023-03-01"), (1, "Boeing", None)]


def test_as_of(built):
    ba, ge = company(built, "BA"), company(built, "GE")

    def facts(cid, day):
        return [r[0] for r in built.execute(KNOWN, {"company": cid, "day": day})]

    assert facts(ba, "2022-04-30") == []
    assert facts(ba, "2023-05-31") == ["trade", "trade"]
    assert sorted(facts(ba, "2023-06-01")) == [
        "mention", "mention", "model_answer", "trade", "trade"]
    assert facts(ge, "2023-05-31") == []
    assert facts(ge, "2023-06-01") == ["exposure"]


def test_entry_price_and_benchmark(built):
    def entry(symbol, day):
        return built.execute(ENTRY, {"symbol": symbol, "day": day}).fetchone()

    assert entry("BA", "2023-06-01") is None  # 8 days
    assert entry("BA", "2023-06-02")[0] == "2023-06-09"
    assert entry("SPY", "2023-06-01")[0] == "2023-06-02"


def test_answers_and_accounting(built):
    assert built.execute("SELECT knowledge_cutoff FROM model_answer ORDER BY id").fetchall() == [
        (None,), ("2023-12-31",)]
    log = dict(built.execute("SELECT reason, rows FROM join_log WHERE join_name = "
                             "'exposure_name_to_company'"))
    assert log == {"matched": 1, "unresolved": 1, "unlisted_at_run": 1}
    assert one(built, "SELECT rows FROM join_log WHERE join_name='price_to_company' AND "
                      "reason='unlisted'") == (1,)


def test_rebuild_keeps_ids(sources, tmp_path):
    first, second = tmp_path / "a.db", tmp_path / "b.db"
    build.build(sources, first)
    assert build.build(sources, second, accepted=first) == {}


@pytest.mark.parametrize("name, damage", [
    ("accounting", "UPDATE join_log SET rows = rows + 1 WHERE reason = 'matched'"),
    ("fan_out", "UPDATE join_log SET rows_out = rows_out + 1"),
    ("orphans", "DELETE FROM company"),
    ("dates", "UPDATE mention SET public_on = '2023-01-01'"),
])
def test_each_join_check_fails(built, name, damage):
    built.execute(damage)
    assert name in checks.run(built)


@pytest.mark.parametrize("name, damage", [
    ("silent_fall", "UPDATE join_log SET rows = 0 WHERE reason = 'matched'"),
    ("stable_ids", "DELETE FROM company"),
])
def test_each_comparison_fails(built, tmp_path, name, damage):
    built.execute(damage)
    assert name in checks.run(built, accepted=tmp_path / "merged.db")


def test_an_older_companys_prices_are_not_credited_to_the_current_holder(sources, tmp_path):
    c = sqlite3.connect(sources.db)
    c.execute("INSERT INTO prices VALUES ('SI', '2022-05-02', 100.0)")
    c.commit()
    out = tmp_path / "m.db"
    assert build.build(sources, out) == {}
    merged = sqlite3.connect(out)
    assert one(merged, "SELECT COUNT(*) FROM price WHERE symbol = 'SI'") == (0,)
    assert one(merged, "SELECT rows FROM join_log WHERE join_name = 'price_to_company' AND "
                       "reason = 'conflict'") == (1,)


def test_a_spelling_variant_does_not_hide_a_symbols_prices(sources, tmp_path):
    c = sqlite3.connect(sources.db)
    c.execute("UPDATE ptr_transactions SET asset = 'Boeing Co Commo n Stock (BA)' "
              "WHERE doc_id = 'late' AND seq = 1")
    c.commit()
    out = tmp_path / "m.db"
    assert build.build(sources, out) == {}
    assert one(sqlite3.connect(out), "SELECT COUNT(*) FROM price WHERE symbol = 'BA'") == (1,)


def test_chemical_and_pesticide_links(sources, tmp_path):
    sources.chemicals = tmp_path / "chem"
    sources.chemicals.mkdir()
    (sources.chemicals / "links.csv").write_text(
        "source,year,substance,cas,role,status,relation,company,facility_id,share,ticker,tier\n"
        "tri,2025,lead,7439-92-1,reports,,parent,Boeing,F1,,BA,exact\n")
    (sources.chemicals / "pesticides.csv").write_text(
        "ticker,tier,registrant,status,approved,ingredients\n"
        ",unresolved,Nobody,registered,2001-02-03,9\n")
    out = tmp_path / "m.db"
    assert build.build(sources, out) == {}
    merged = sqlite3.connect(out)
    assert merged.execute(
        "SELECT source, company_id IS NULL, happened_on, public_on, current_owner_only "
        "FROM company_link ORDER BY link_id").fetchall() == [
        ("tri", 0, "2025-12-31", None, 1), ("ppis", 1, "2001-02-03", None, 1)]
    assert [r for r in merged.execute(KNOWN, {"company": company(merged, "BA"),
                                              "day": "2030-01-01"}) if r[0] == "link"] == []


def log_of(conn, join):
    return dict(conn.execute("SELECT reason, rows FROM join_log WHERE join_name = ?", (join,)))


def test_orphans_are_counted_not_lost(sources, tmp_path):
    c = sqlite3.connect(sources.db)
    c.execute("INSERT INTO ptr_transactions SELECT 'ghost', 0, owner, asset, asset_type, ticker, "
              "tx_type, tx_date, notified_on, amount, amount_low, amount_high FROM "
              "ptr_transactions WHERE doc_id = 'early' AND seq = 1")
    c.execute("INSERT INTO model_outputs (package_id, seq, task, model, output, created_at) "
              "VALUES ('H1', 99, 'combined', 'm', '{}', 't')")
    c.commit()
    out = tmp_path / "m.db"
    assert build.build(sources, out) == {}
    merged = sqlite3.connect(out)
    assert log_of(merged, "trade_to_company")["no_filing"] == 1
    assert log_of(merged, "evidence_to_company")["no_filing"] == 1
    assert log_of(merged, "model_answer_to_turn") == {"matched": 2, "no_statement": 1}


@pytest.mark.parametrize("table, times", [("listing_evidence", 2), ("trade", 0),
                                          ("model_answer", 0), ("company", 1)])
def test_a_join_that_adds_or_loses_rows_stops_the_build(sources, tmp_path, monkeypatch, table,
                                                        times):
    add, done = build.Build.add, []

    def faulty(self, name, row):
        repeat = times if name == table and not done else 1
        done.extend([name] if name == table else [])
        for _ in range(repeat):
            add(self, name, row)

    monkeypatch.setattr(build.Build, "add", faulty)
    problems = build.build(sources, tmp_path / "m.db")
    assert ("fan_out" in problems) == (times != 1)


def test_a_suspected_documents_answer_has_no_day(sources, tmp_path):
    c = sqlite3.connect(sources.db)
    c.execute("INSERT INTO model_outputs (package_id, seq, task, model, output, created_at) "
              "VALUES ('H1', 1, 'combined', 'm', '{}', 't')")
    c.commit()
    out = tmp_path / "m.db"
    assert build.build(sources, out) == {}
    assert one(sqlite3.connect(out), "SELECT happened_on FROM model_answer WHERE seq = 1"
               ) == (None,)


def test_a_symbol_of_two_companies_is_read_by_the_name_mentioned(sources, tmp_path):
    c = sqlite3.connect(sources.db)
    c.execute("UPDATE tickers SET name = 'Boeing Company Common Stock' WHERE symbol = 'BA'")
    c.execute("INSERT INTO filings VALUES ('old','Ann','Hill','TX01',2012,'2012-05-01')")
    c.execute("INSERT INTO ptr_documents VALUES ('old','ok',1)")
    c.execute("INSERT INTO ptr_transactions VALUES ('old',0,'','Bygone Airways (BA)','ST','BA',"
              "'P','2012-04-05','2012-04-06','$1,001 - $15,000',1001,15000)")
    c.commit()
    c.close()
    # A dated filing against an undated listing loses, unless a symbol file dates the holder.
    files = tmp_path / "files"
    files.mkdir()
    (files / "nasdaqlisted.txt").write_text(
        "Symbol|Security Name|ETF|Test Issue\nBA|Boeing Company Common Stock|N|N\n")
    (files / "otherlisted.txt").write_text("ACT Symbol|Security Name|ETF|Test Issue\n")
    sources.symbol_files = files
    out = tmp_path / "m.db"
    assert build.build(sources, out) == {}
    merged = sqlite3.connect(out)
    assert log_of(merged, "mention_to_company")["matched"] == 2
    assert one(merged, "SELECT COUNT(DISTINCT company_id) FROM listing WHERE symbol = 'BA'") == (2,)


@pytest.mark.parametrize("name, day, company_id", [
    ("Alpha", "2030-01-01", "A"),       # the name settles it, whatever the day
    ("Omega Inc.", "2020-06-01", "B"),
    ("the miner", "2022-06-01", "B"),   # an alias: the day settles it
    ("the miner", "2021-06-01", None),
])
def test_a_named_company_on_a_symbol_of_two(name, day, company_id):
    b = build.Build.__new__(build.Build)
    b.by_symbol = {"ZZ": [
        listings.Group("ZZ", key, [listings.Evidence("sec", "ZZ", key, "N", d, "r")
                                   for d in days], company_id=cid)
        for key, cid, days in (("alpha", "A", ["2020-01-01", "2020-12-31"]),
                               ("omega", "B", ["2022-01-01", "2022-12-31"]))]}
    assert b.company_named("ZZ", name, day)[0] == company_id
