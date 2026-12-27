"""PTR transaction parsing.

Layout tests build positioned text fragments by hand (stdlib only), mirroring what pypdf
reports for e-filed PTRs: 12pt table cells, 11.4pt detail lines, columns at fixed x. The PDF
test needs the `pdf` extra.
"""

import urllib.error
from argparse import Namespace
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from congress_trades import cli, http
from congress_trades.ingest import ptr_transactions as ptx
from congress_trades.ingest.ptr_transactions import Fragment, Transaction, parse_fragments
from congress_trades.models import Filing
from congress_trades.store import Store

PDF = (Path(__file__).parent / "fixtures" / "sample_ptr.pdf").read_bytes()

X = {"id": 25, "owner": 65, "asset": 104, "tx": 263, "date": 327, "notified": 383,
     "amount": 447, "cap": 560}
CELL, DETAIL, LINE = 12.0, 11.4, 10.5


def header(page=0, tail=("$200?",)):
    """The table header; `tail` is how pypdf split its last line ("$200?") into runs."""
    labels = [("ID", "id"), ("Owner", "owner"), ("Asset", "asset"), ("Transaction", "tx"),
              ("Date", "date"), ("Notification", "notified"), ("Amount", "amount"),
              ("Cap.", "cap")]
    frags = [Fragment(page, X[col] + 1, 706, 12.6, text) for text, col in labels]
    frags += [Fragment(page, X["notified"] + 1, 695, 12.6, "Date"),
              *(Fragment(page, X["cap"] + 1, 683, 12.6, text) for text in tail),
              Fragment(page, 480, 712, CELL, "Filing ID #20000001")]
    return frags


def row(y, asset, tx="P", tx_date="01/02/2025", notified="01/03/2025",
        amount=("$1,001 - $15,000",), owner="", details=(), page=0):
    """One table row: asset/amount cells wrap downward from the row's baseline y."""
    frags = [Fragment(page, X["tx"], y, CELL, tx),
             Fragment(page, X["date"], y, CELL, tx_date),
             Fragment(page, X["notified"], y, CELL, notified)]
    if owner:
        frags.append(Fragment(page, X["owner"], y, CELL, owner))
    frags += [Fragment(page, X["asset"], y - i * LINE, CELL, s) for i, s in enumerate(asset)]
    frags += [Fragment(page, X["amount"], y - i * LINE, CELL, s) for i, s in enumerate(amount)]
    below = y - max(len(asset), len(amount)) * LINE - 5
    # Detail lines (Filing Status, Comments...) sit in the asset column at a smaller size.
    frags += [Fragment(page, X["asset"], below - i * 13, DETAIL, s) for i, s in enumerate(details)]
    return frags


def footnote(y, page=0):
    return [Fragment(page, 22, y, DETAIL, "* For the complete list of asset type abbreviations"),
            Fragment(page, 22, y - 30, 16.0, "I V D"),
            # Below the table: never a transaction, even though it sits in the "tx" column.
            Fragment(page, X["tx"], y - 50, CELL, "P"),
            Fragment(page, X["date"], y - 50, CELL, "01/01/2025"),
            Fragment(page, X["notified"], y - 50, CELL, "01/01/2025"),
            Fragment(page, X["amount"], y - 50, CELL, "$1,001 - $15,000")]


COMMENT = ("F S: New",
           "C: This investment is held within a publicly available, widely held fund. I",
           "have no authority to exercise control over or influence the financial interests",
           "direction.")

DOC = [
    *header(),
    *row(650, ["Aero Engineering Holdings LLC [OI]"], amount=["$50,001 -", "$100,000"],
         details=COMMENT),
    *row(580, ["Autodesk, Inc. - Common Stock", "(ADSK) [ST]"], tx="S (partial)", owner="SP",
         details=COMMENT),
    *row(500, ["Berkshire Hathaway Inc. New", "Common Stock (BRK.B)", "[ST]"], owner="JT",
         amount=["$15,001 -", "$50,000"]),
    *row(440, ["Capital One Financial Corporation Depositary shares (COF$I) [ST]"], tx="E"),
    *row(400, ["BTC (Bitcoin) [CT]"], tx="S", owner="DC",
         amount=["Spouse/DC Over", "$1,000,000"]),
    *footnote(340),
]


def test_reads_each_row_by_column():
    txs = parse_fragments("D1", DOC)
    assert [(t.owner, t.ticker or t.asset, t.tx_type, t.amount) for t in txs] == [
        ("", "Aero Engineering Holdings LLC", "P", "$50,001 - $100,000"),
        ("SP", "ADSK", "S (partial)", "$1,001 - $15,000"),
        ("JT", "BRK.B", "P", "$15,001 - $50,000"),
        ("", "COF$I", "E", "$1,001 - $15,000"),
        ("DC", "BTC (Bitcoin)", "S", "Spouse/DC Over $1,000,000"),
    ]
    assert [t.seq for t in txs] == list(range(5))


def test_row_fields():
    first = parse_fragments("D1", DOC)[0]
    assert first == Transaction("D1", 0, "", "Aero Engineering Holdings LLC", "OI", "", "P",
                                date(2025, 1, 2), date(2025, 1, 3), "$50,001 - $100,000",
                                50_001, 100_000)


def test_wrapped_cells_join_and_comments_stay_out():
    adsk, brk = parse_fragments("D1", DOC)[1:3]
    # The comment lines under row 0 and row 1 sit in the asset column but are 11.4pt.
    assert adsk.asset == "Autodesk, Inc. - Common Stock (ADSK)" and adsk.asset_type == "ST"
    assert brk.asset == "Berkshire Hathaway Inc. New Common Stock (BRK.B)"
    assert (brk.amount_low, brk.amount_high) == (15_001, 50_000)


def test_open_ended_amount():
    btc = parse_fragments("D1", DOC)[-1]
    assert (btc.amount_low, btc.amount_high) == (1_000_001, None)


def test_asset_wrapping_onto_the_next_page_joins_its_row():
    doc = [*header(0), *row(120, ["Seagate Technology Holdings PLC -"]),
           *header(1), Fragment(1, X["asset"], 668, CELL, "Ordinary Shares (STX)"),
           Fragment(1, X["asset"], 657, CELL, "[ST]"), *footnote(600, page=1)]
    [tx] = parse_fragments("D1", doc)
    assert (tx.asset, tx.ticker, tx.asset_type) == (
        "Seagate Technology Holdings PLC - Ordinary Shares (STX)", "STX", "ST")


def test_rows_on_later_pages_continue_the_sequence():
    doc = [*header(0), *row(650, ["Apple Inc. (AAPL) [ST]"]),
           *header(1), *row(650, ["Microsoft Corp (MSFT) [ST]"], page=1), *footnote(600, page=1)]
    assert [(t.seq, t.ticker) for t in parse_fragments("D1", doc)] == [(0, "AAPL"), (1, "MSFT")]


def test_row_without_valid_dates_is_dropped():
    doc = [*header(), *row(650, ["Apple Inc. (AAPL) [ST]"], tx_date="Unknown"),
           *row(600, ["Microsoft Corp (MSFT) [ST]"]), *footnote(500)]
    assert [t.ticker for t in parse_fragments("D1", doc)] == ["MSFT"]


def test_lowercase_header_of_older_filings():
    # Before mid-2022 the header font yields "owner", "asset", ... and sizes 32x larger.
    doc = [replace(f, size=f.size * 32, text=f.text.lower() if f in header() else f.text)
           for f in [*header(), *row(650, ["Berkshire Hathaway Inc. New", "(BRK.B) [sT]"]),
                     *footnote(500)]]
    [tx] = parse_fragments("D1", doc)
    assert (tx.asset, tx.ticker, tx.asset_type) == (
        "Berkshire Hathaway Inc. New (BRK.B)", "BRK.B", "ST")


def test_scrambled_case_in_small_caps_cells():
    doc = [*header(),
           *row(650, ["LogMein, Inc. (LoGM) [sT]"], tx="p", owner="sP"),
           *row(600, ["Cigna Corporation (CI) [sT]"], tx="s (partial)"),
           *row(550, ["Fiserv, Inc. (FIsV) [oP]"], tx="s"),
           *row(500, ["Apple Inc. (aaPl) [ST]"], tx="e"),
           *footnote(400)]
    assert [(t.tx_type, t.owner, t.ticker, t.asset_type) for t in parse_fragments("D1", doc)] == [
        ("P", "SP", "LOGM", "ST"), ("S (partial)", "", "CI", "ST"),
        ("S", "", "FISV", "OP"), ("E", "", "AAPL", "ST")]


def test_ticker_without_a_type_code_and_with_a_stray_space():
    doc = [*header(), *row(650, ["Schlumberger N.V. (Slb)"]),
           *row(600, ["CVS Health Corporation ( CVS) [ST]"]), *footnote(500)]
    assert [t.ticker for t in parse_fragments("D1", doc)] == ["SLB", "CVS"]


def test_mixed_case_parenthetical_is_not_a_ticker_outside_stocks():
    doc = [*header(), *row(650, ["BTC (Bitcoin) [CT]"]),
           *row(600, ["Walt Disney Company (The) [ST]"]),
           *row(550, ["Virginia College Fund (Growth) [5F]"]), *footnote(500)]
    assert [(t.ticker, t.asset_type) for t in parse_fragments("D1", doc)] == [
        ("", "CT"), ("", "ST"), ("", "5F")]


def test_header_without_capital_gains_column(monkeypatch):
    no_cap = [f for f in header() if f.text not in ("Cap.", "$200?")]
    doc = [*no_cap, *row(650, ["Equifax, Inc. (EFX) [ST]"], amount=["$985.93"]), *footnote(500)]
    monkeypatch.setattr(ptx, "pdf_fragments", lambda pdf: pdf)
    status, [tx] = ptx.read_pdf("D1", doc)
    assert (status, tx.ticker, tx.amount_low) == ("ok", "EFX", 985)


def test_lowercased_section_heading_still_ends_the_table():
    doc = [*header(), *row(650, ["Apple Inc. (AAPL) [ST]"]),
           Fragment(0, 22, 610, 16.0, "i V D"),
           Fragment(0, X["asset"], 590, CELL, "Investment Fund 1")]
    [tx] = parse_fragments("D1", doc)
    assert tx.asset == "Apple Inc. (AAPL)"


def test_header_last_line_joined_or_missing():
    # pypdf joined "Gains > $200?" into one run on page 0; page 1's header has no tail line.
    doc = [*header(0, tail=("Gains > $200?",)), *row(650, ["Apple Inc. (AAPL) [ST]"]),
           *header(1, tail=()), *row(650, ["Microsoft Corp (MSFT) [ST]"], page=1),
           *footnote(600, page=1)]
    assert ptx.has_text_layer(doc)
    assert [t.ticker for t in parse_fragments("D1", doc)] == ["AAPL", "MSFT"]


def test_table_without_footnote_ends_at_next_section():
    doc = [*header(), *row(650, ["Apple Inc. (AAPL) [ST]"]),
           Fragment(0, 22, 610, 16.0, "I V D"),
           Fragment(0, X["asset"], 590, CELL, "Investment Fund 1"),
           Fragment(0, 22, 570, 16.0, "C  S"),
           Fragment(0, X["date"], 550, CELL, "12/06/2025")]
    [tx] = parse_fragments("D1", doc)
    assert (tx.asset, tx.tx_date) == ("Apple Inc. (AAPL)", date(2025, 1, 2))


def test_unparsed_rows_are_counted_in_the_status(monkeypatch):
    bad = row(650, ["Apple Inc. (AAPL) [ST]"], tx_date="Unknown")
    good = row(600, ["Microsoft Corp (MSFT) [ST]"])
    monkeypatch.setattr(ptx, "pdf_fragments", lambda pdf: pdf)
    status, txs = ptx.read_pdf("D1", [*header(), *bad, *good, *footnote(500)])
    assert (status, [t.ticker for t in txs]) == ("ok (1 unparsed row)", ["MSFT"])
    assert ptx.read_pdf("D1", [*header(), *bad, *footnote(500)]) == (
        "no transactions (1 unparsed row)", [])
    assert ptx.read_pdf("D1", [*header(), *good, *footnote(500)])[0] == "ok"


def test_no_table_no_rows():
    loose = row(650, ["Apple Inc. (AAPL) [ST]"])  # cells, but no header to place them
    assert parse_fragments("D1", loose) == []
    assert not ptx.has_text_layer(loose) and ptx.has_text_layer(header())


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
    assert txs[4].asset == "Solstice Advanced Materials Inc. - Common Stock (SOLS)"
    assert txs[0].asset == "Alphabet Inc. - Class C Capital Stock (GOOG)"


def test_old_pypdf_is_refused_before_anything_is_recorded(monkeypatch):
    pypdf = pytest.importorskip("pypdf")
    monkeypatch.setattr(pypdf, "__version__", "6.10.0")
    with pytest.raises(RuntimeError, match="7 or newer"):
        ptx.require_pypdf()
    monkeypatch.setattr(pypdf, "__version__", "7.0.0")
    ptx.require_pypdf()


def test_pdf_without_text_layer_is_reported_not_parsed(monkeypatch):
    monkeypatch.setattr(ptx, "pdf_fragments", lambda pdf: [])
    assert ptx.read_pdf("8220783", b"%PDF") == (ptx.NO_TEXT, [])


# --- store + CLI ---------------------------------------------------------
def filing(doc_id, year=2025):
    return Filing(doc_id, "Pat", "Doe", "CA01", year, date(year, 2, 1))


def test_store_round_trip_and_unprocessed_list():
    store = Store()
    store.upsert_filings([filing("A"), filing("B"), filing("C", 2024)])
    txs = parse_fragments("A", DOC)
    store.save_ptr_transactions("A", txs)
    store.save_ptr_transactions("A", txs)  # re-saving replaces, never duplicates
    store.save_ptr_transactions("B", [], ptx.NO_TEXT)
    assert sorted(store.ptr_transactions(), key=lambda t: t.seq) == txs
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
        return (ptx.NO_TEXT, []) if pdf == b"SCAN" else ("ok", parse_fragments(doc_id, DOC))

    monkeypatch.setattr(ptx, "require_pypdf", lambda: None)
    monkeypatch.setattr(ptx, "fetch_pdf", fetch_pdf)
    monkeypatch.setattr(ptx, "read_pdf", read_pdf)


def run(store, year=None, limit=None):
    return cli._ptr_transactions(Namespace(year=year, limit=limit), store)


def test_cli_isolates_failures_and_records_permanent_outcomes(clerk, capsys):
    store = Store()
    store.upsert_filings([filing(d) for d in ("OK", "GONE", "FLAKY", "SCAN", "BROKEN")])
    assert run(store) == 1  # FLAKY's timeout is an error
    assert len(store.ptr_transactions()) == 5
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


def test_date_under_notification_is_not_the_transaction_date():
    # The second "Date" label is listed first here: the topmost one must still win.
    head = header()
    doc = [head[-4], *[f for f in head if f is not head[-4]]]
    assert ptx._header(head) == ptx._header(sorted(head, key=lambda f: f.y)) == ptx._header(doc)


def test_header_bottom_ignores_text_that_is_not_part_of_it():
    columns, top = ptx._header(header())
    assert top == 683 - 2
    assert [c for _, c in columns] == ["owner", "asset", "tx_type", "tx_date", "notified_on",
                                       "amount", "cap_gains"]
    # A row just under the header, and a label far below it, do not move the bottom.
    extra = [Fragment(0, X["asset"], 660, CELL, "Some Asset"),
             Fragment(0, X["amount"], 600, CELL, "Amount")]
    assert ptx._header([*header(), *extra]) == (columns, top)


def test_cell_starting_at_the_column_edge_belongs_to_it():
    columns, _ = ptx._header(header())
    for left, name in columns:
        assert ptx._column_at(columns, left) == name
    assert ptx._column_at(columns, columns[0][0] - 0.1) is None


def test_pages_are_read_in_order_however_the_fragments_arrive():
    doc = [*header(1), *row(650, ["Microsoft Corp (MSFT) [ST]"], page=1),
           *header(0), *row(650, ["Apple Inc. (AAPL) [ST]"])]
    assert [t.ticker for t in parse_fragments("D1", doc)] == ["AAPL", "MSFT"]


def test_nothing_after_the_end_of_the_table_is_read_on_later_pages():
    doc = [*header(0), *row(650, ["Apple Inc. (AAPL) [ST]"]), *footnote(500),
           *header(1), *row(650, ["Microsoft Corp (MSFT) [ST]"], page=1)]
    assert [t.ticker for t in parse_fragments("D1", doc)] == ["AAPL"]


def test_two_unparsed_rows_are_plural(monkeypatch):
    bad = [*row(650, ["A [ST]"], tx_date="x"), *row(600, ["B [ST]"], tx_date="x")]
    monkeypatch.setattr(ptx, "pdf_fragments", lambda pdf: pdf)
    assert ptx.read_pdf("D1", [*header(), *bad])[0] == "no transactions (2 unparsed rows)"


def test_positions_go_through_both_matrices(monkeypatch):
    pypdf = pytest.importorskip("pypdf")

    class Page:
        def extract_text(self, visitor_text):
            visitor_text(" a\x00 ", [2, 3, 5, 7, 11, 13], [1, 0, 0, 1, 17, 19], None, 12)
            visitor_text("  ", [1, 0, 0, 1, 0, 0], [1, 0, 0, 1, 0, 0], None, 12)

    monkeypatch.setattr(pypdf, "PdfReader", lambda f: Namespace(pages=[Page()]))
    assert ptx.pdf_fragments(b"") == [
        Fragment(0, 17 * 2 + 19 * 5 + 11, 17 * 3 + 19 * 7 + 13, 12, "a")]


def test_only_a_left_margin_heading_below_the_header_ends_the_table():
    doc = [Fragment(0, 22, 760, 16.0, "C S"), *header(),
           *row(650, ["I P O Acquisition Holdings [ST]"]),
           *row(600, ["Apple Inc. (AAPL) [ST]"])]
    assert len(parse_fragments("D1", doc)) == 2


def test_page_id_and_margin_text_inside_the_table_stay_out_of_cells():
    doc = [*header(), *row(650, ["Apple Inc. (AAPL) [ST]"]),
           Fragment(0, X["amount"], 639, CELL, "Filing ID #20000001"),
           Fragment(0, 22, 639, CELL, "margin")]
    [tx] = parse_fragments("D1", doc)
    assert (tx.asset, tx.amount) == ("Apple Inc. (AAPL)", "$1,001 - $15,000")


def test_a_cell_slightly_above_its_row_baseline_still_belongs_to_it():
    doc = [*header(), *row(650, ["Apple Inc."]),
           Fragment(0, X["asset"], 652, CELL, "The")]
    [tx] = parse_fragments("D1", doc)
    assert tx.asset == "The Apple Inc."


@pytest.mark.parametrize("tail", ["Type", "Gains >", "$200?"])
def test_each_header_tail_word_moves_the_start_of_the_rows(tail):
    labels = [f for f in header() if f.y == 706]
    _, top = ptx._header([*labels, Fragment(0, X["cap"], 684, 12.6, tail)])
    assert top == 682
