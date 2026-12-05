"""PTR transaction parsing. Text tests are stdlib-only; PDF tests need the `pdf` extra."""

import urllib.error
from argparse import Namespace
from datetime import date
from pathlib import Path

import pytest

from congress_trades import cli, http
from congress_trades.ingest import ptr_transactions as ptx
from congress_trades.ingest.ptr_transactions import Transaction, parse_transactions
from congress_trades.models import Filing
from congress_trades.store import Store

FIX = Path(__file__).parent / "fixtures"
TEXT = (FIX / "sample_ptr.txt").read_text()
PDF = (FIX / "sample_ptr.pdf").read_bytes()


def test_parses_every_row_with_wrapped_amounts():
    txs = parse_transactions("D1", TEXT)
    assert [(t.ticker or t.asset, t.tx_type, t.amount) for t in txs] == [
        ("Aero Engineering Holdings LLC", "P", "$50,001 - $100,000"),
        ("ABT", "S (partial)", "$1,001 - $15,000"),
        ("ADSK", "P", "$1,001 - $15,000"),
        ("BRK.B", "P", "$1,001 - $15,000"),
        ("Pacific Co B1 Bond - Martha Gardens 06/01/2027", "E", "$1,000,001 - $5,000,000"),
        ("BTC (Bitcoin)", "S", "Spouse/DC Over $1,000,000"),
    ]
    assert [t.seq for t in txs] == list(range(6))


def test_row_fields():
    first, abt = parse_transactions("D1", TEXT)[:2]
    assert first == Transaction("D1", 0, "", "Aero Engineering Holdings LLC", "OI", "", "P",
                                date(2025, 1, 27), date(2025, 1, 27), "$50,001 - $100,000",
                                50_001, 100_000)
    assert (abt.owner, abt.asset, abt.asset_type) == (
        "SP", "Abbott Laboratories Common Stock (ABT)", "ST")
    assert (abt.tx_date, abt.notified_on) == (date(2025, 7, 10), date(2025, 8, 13))


def test_asset_cell_straddling_its_own_row_tail():
    # pypdf prints the tail columns before the asset's second line.
    _, _, adsk, brk = parse_transactions("D1", TEXT)[:4]
    assert adsk.asset == "Autodesk, Inc. - Common Stock (ADSK)" and adsk.asset_type == "ST"
    assert brk.asset == "Berkshire Hathaway Inc. New Common Stock (BRK.B)"
    assert brk.owner == "SP"


def test_owner_codes_and_open_ended_amount():
    bond, btc = parse_transactions("D1", TEXT)[4:]
    assert (bond.owner, bond.amount_low, bond.amount_high) == ("JT", 1_000_001, 5_000_000)
    assert (btc.owner, btc.ticker, btc.amount_low, btc.amount_high) == ("DC", "", 1_000_001,
                                                                         None)


def test_ignores_text_outside_the_transactions_table():
    assert parse_transactions("D1", "Scanned filing, P 01/02/2025 01/03/2025 $1,001") == []
    assert not ptx.has_text_layer("")


def test_pdf_decrypts_and_parses_across_a_page_break():
    pytest.importorskip("pypdf")
    status, txs = ptx.read_pdf("20029105", PDF)
    assert status == "ok"
    assert [(t.ticker, t.tx_type, t.tx_date.isoformat()) for t in txs] == [
        ("GOOG", "S (partial)", "2025-11-24"),
        ("AAPL", "S (partial)", "2025-11-24"),
        ("HON", "S (partial)", "2025-11-24"),
        ("Q", "E", "2025-11-03"),
        ("SOLS", "E", "2025-10-30"),
        ("SOLS", "E", "2025-10-30"),  # last row on page 1, details continue on page 2
        ("SOLS", "S", "2025-11-24"),
        ("SOLS", "E", "2025-10-30"),
    ]
    assert txs[1].amount == "$50,001 - $100,000"


def test_pdf_without_text_layer_is_reported_not_parsed(monkeypatch):
    monkeypatch.setattr(ptx, "pdf_text", lambda pdf: "")
    assert ptx.read_pdf("8220783", b"%PDF") == (ptx.NO_TEXT, [])


# --- store + CLI ---------------------------------------------------------
def filing(doc_id, year=2025):
    return Filing(doc_id, "Pat", "Doe", "CA01", year, date(year, 2, 1))


def test_store_round_trip_and_unprocessed_list():
    store = Store()
    store.upsert_filings([filing("A"), filing("B"), filing("C", 2024)])
    txs = parse_transactions("A", TEXT)
    store.save_ptr_transactions("A", txs)
    store.save_ptr_transactions("A", txs)  # re-saving replaces, never duplicates
    store.save_ptr_transactions("B", [], ptx.NO_TEXT)
    assert store.ptr_transactions() == sorted(txs, key=lambda t: t.tx_date, reverse=True)
    assert [t.asset_type for t in store.ptr_transactions(ticker="adsk")] == ["ST"]
    assert store.ptr_status("B") == ptx.NO_TEXT
    assert [f.doc_id for f in store.filings_without_transactions()] == ["C"]
    assert store.filings_without_transactions([2025]) == []


@pytest.fixture
def clerk(monkeypatch):
    """Fake House Clerk: GONE 404s, FLAKY times out, OK returns a PTR, SCAN has no text."""
    def fetch_pdf(year, doc_id):
        if doc_id == "GONE":
            raise urllib.error.HTTPError("u", 404, "Not Found", {}, None)
        if doc_id == "FLAKY":
            raise urllib.error.URLError(TimeoutError("timed out"))
        return doc_id.encode()

    def read_pdf(doc_id, pdf):
        if pdf == b"BROKEN":
            raise KeyError("/Root")
        return (ptx.NO_TEXT, []) if pdf == b"SCAN" else ("ok", parse_transactions(doc_id, TEXT))

    monkeypatch.setattr(ptx, "require_pypdf", lambda: None)
    monkeypatch.setattr(ptx, "fetch_pdf", fetch_pdf)
    monkeypatch.setattr(ptx, "read_pdf", read_pdf)


def run(store, year=None, limit=None):
    return cli._ptr_transactions(Namespace(year=year, limit=limit), store)


def test_cli_isolates_failures_and_records_permanent_outcomes(clerk, capsys):
    store = Store()
    store.upsert_filings([filing(d) for d in ("OK", "GONE", "FLAKY", "SCAN", "BROKEN")])
    assert run(store) == 1  # FLAKY's timeout is an error
    assert len(store.ptr_transactions()) == 6
    statuses = {d: store.ptr_status(d) for d in ("OK", "GONE", "FLAKY", "SCAN", "BROKEN")}
    assert statuses == {"OK": "ok", "GONE": "http 404", "FLAKY": None, "SCAN": ptx.NO_TEXT,
                        "BROKEN": "unreadable: KeyError"}
    assert "5 filings processed, 1 errors" in capsys.readouterr().out
    # Only the transient failure is retried.
    assert [f.doc_id for f in store.filings_without_transactions()] == ["FLAKY"]


def test_cli_year_filter_and_limit(clerk):
    store = Store()
    store.upsert_filings([filing("OK"), filing("SCAN", 2024)])
    assert run(store, year=[2024]) == 0
    assert store.ptr_status("OK") is None and store.ptr_status("SCAN") == ptx.NO_TEXT
    assert run(store, limit=0) == 0 and store.ptr_status("OK") is None


def test_fetch_pdf_goes_through_polite_http(monkeypatch):
    seen = []
    monkeypatch.setattr(http, "get", lambda url, **kw: seen.append(url) or b"%PDF")
    assert ptx.fetch_pdf(2025, "20029105") == b"%PDF"
    assert seen == ["https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2025/20029105.pdf"]


def test_missing_pypdf_fails_fast(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_pypdf(name, *a, **kw):
        if name == "pypdf":
            raise ImportError(name)
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", no_pypdf)
    with pytest.raises(RuntimeError, match="pip install"):
        ptx.require_pypdf()
