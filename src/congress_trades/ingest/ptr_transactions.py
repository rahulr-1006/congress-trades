"""Transactions from House Periodic Transaction Report (PTR) PDFs.

E-filed PTRs (doc IDs ``2xxxxxxx``) are generated PDFs with a text layer. They are
RC4-encrypted with an empty user password, and their fonts map glyph IDs through ToUnicode
CMaps, so reading them needs a real PDF library: ``pypdf``, the optional ``pdf`` extra.
Paper filings (``8xxxxxx``/``9xxxxxx``, ~13% in 2025) are scanned images with no text layer
and are reported as such rather than OCR'd.

The transactions table is read by position, not from pypdf's plain text. In plain text,
cells that wrap interleave with their neighbours: a wrapped amount ("$15,001 -" /
"$50,000") lands around the next asset name, and multi-line comments run into the next
row. Positions are unambiguous:

- Column boundaries come from the header row ("Owner", "Asset", "Transaction", ...),
  which repeats on every page. Rows start below the header's last line ("$200?").
- The table ends at the first left-margin line after it: the asset-type footnote or, when
  a filing has none, the next section heading or the certification.
- Small-caps fonts in older filings scramble letter case inside cells too ("s (partial)",
  "[sT]", "(LoGM)"), so codes are compared without case. Some of those filings also have
  no capital-gains column.
- A row starts at its transaction-type cell (P, S, S (partial), E). The owner code and the
  first line of the asset share that baseline; wrapped lines sit below it, above the
  next row.
- Table cells are set at 12pt; the per-row detail lines (Filing Status, Subholding Of,
  Description, Comments) beneath them at 11.4pt, so they are dropped by size.
"""

from __future__ import annotations

import io
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime

from .. import http

PDF_URL = "https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/{year}/{doc_id}.pdf"
NO_TEXT = "no text layer"  # scanned paper filing

TX_TYPES = {"P": "purchase", "S": "sale", "S (partial)": "partial sale", "E": "exchange"}
OWNERS = {"SP": "spouse", "JT": "joint", "DC": "dependent child"}
_TX_BY_LOWER = {code.lower(): code for code in TX_TYPES}

# Header label -> column it starts. "Date" appears twice (under "Notification" too); the
# topmost one is the transaction date. Compared in lowercase: filings before mid-2022 use a
# small-caps font whose text comes out as "owner", "asset", ...
HEADER = {"owner": "owner", "asset": "asset", "transaction": "tx_type", "date": "tx_date",
          "notification": "notified_on", "amount": "amount", "cap.": "cap_gains"}
_REQUIRED = set(HEADER.values()) - {"cap_gains"}
# Header lines under the labels ("Type", "Date", "Gains >", "$200?"). pypdf may draw
# "Gains > $200?" as one run, so tail lines are matched by content.
_HEADER_TAIL = ("type", "date", "gains", "$200?")
_HEADER_DEPTH = 30.0  # the tail lines sit within ~23pt below the labels; rows start ~44pt
# Left-margin text after the table: the asset-type footnote, then the section headings
# (Investment Vehicle Details, Initial Public Offerings, Certification and Signature).
TABLE_END = ("* For the complete list", "I V D", "I P O", "C S", "I CERTIFY",
             "Digitally Signed")
_X_SLACK = 3.0  # cells start a point or two left of their header label
_Y_SLACK = 2.0  # baseline jitter within one line

_ASSET_TYPE = re.compile(r"^(.*?)\s*\[([A-Za-z0-9]{2})\]\s*$")  # "[gS]" older, "[5F]" 529
_TICKER = re.compile(r"\(\s*([A-Z][A-Z0-9.$\-]{0,9})\)\s*$")  # "(BRK.B)", preferred "(COF$I)"
# Asset types whose trailing parenthetical is a ticker even when its case is scrambled.
_TICKER_TYPES = ("ST", "OP", "")  # "": some 2018 filings have no type codes
_ANY_CASE_TICKER = re.compile(_TICKER.pattern, re.IGNORECASE)
_DAY = "%m/%d/%Y"


@dataclass(frozen=True)
class Transaction:
    doc_id: str
    seq: int
    owner: str  # "" (the member), "SP", "JT" or "DC"
    asset: str
    asset_type: str  # House asset-type code: ST stock, GS government security, ...
    ticker: str  # "" when the asset names none
    tx_type: str  # key of TX_TYPES
    tx_date: date
    notified_on: date
    amount: str  # range as filed, e.g. "$1,001 - $15,000"
    amount_low: int
    amount_high: int | None  # None for open-ended "Over $X"


@dataclass(frozen=True)
class Fragment:
    """One run of text as pypdf draws it, in page coordinates (y grows upward)."""
    page: int
    x: float
    y: float
    size: float
    text: str


def require_pypdf() -> None:
    """Fail before a run starts, not once per document, when the extra is missing or old."""
    need = "PTR transactions need pypdf 7 or newer: pip install -U -e '.[pdf]'"
    try:
        import pypdf
    except ImportError as e:
        raise RuntimeError(need) from e
    # Older releases report wrong text positions, so filings would be recorded as empty.
    if int(pypdf.__version__.split(".")[0]) < 7:
        raise RuntimeError(need)


def pdf_fragments(pdf: bytes) -> list[Fragment]:
    """Every text run in the PDF with its position and font size."""
    require_pypdf()
    from pypdf import PdfReader

    out: list[Fragment] = []
    for n, page in enumerate(PdfReader(io.BytesIO(pdf)).pages):
        def visit(text, cm, tm, font, size, n=n):
            text = text.replace("\x00", "").strip()
            if text:  # position = text matrix origin mapped through the CTM
                x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
                y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
                out.append(Fragment(n, x, y, size, text))
        page.extract_text(visitor_text=visit)
    return out


def has_text_layer(frags: list[Fragment]) -> bool:
    if any("$200?" in f.text for f in frags):  # last line of the e-filed table header
        return True
    return any(_header([f for f in frags if f.page == n]) for n in {f.page for f in frags})


@dataclass
class _Row:
    cells: dict[str, list[Fragment]] = field(default_factory=dict)

    def add(self, column: str, frag: Fragment) -> None:
        self.cells.setdefault(column, []).append(frag)

    def text(self, column: str) -> str:
        frags = self.cells.get(column, [])
        # Reading order within a cell: top line first, left to right.
        ordered = sorted(frags, key=lambda f: (f.page, -round(f.y / _Y_SLACK), f.x))
        return " ".join(" ".join(f.text for f in ordered).split())


def _header(page_frags: list[Fragment]) -> tuple[list[tuple[float, str]], float] | None:
    """(columns, y rows start below) for the page's table header; None if no table.

    Columns are (left x, column), left to right.
    """
    found: dict[str, Fragment] = {}
    for f in page_frags:
        col = HEADER.get(f.text.lower())
        if col and (col not in found or f.y > found[col].y):
            found[col] = f
    if not _REQUIRED <= found.keys():
        return None
    labels_y = max(f.y for f in found.values())
    # No tail line at all (a header cut short) falls back to the label row itself.
    header_ys = [f.y for f in page_frags
                 if labels_y - _HEADER_DEPTH < f.y <= labels_y + _Y_SLACK
                 and (f.text.lower() in HEADER
                      or any(w in f.text.lower() for w in _HEADER_TAIL))]
    columns = sorted((f.x - _X_SLACK, col) for col, f in found.items())
    return columns, min(header_ys) - _Y_SLACK


def _column_at(columns: list[tuple[float, str]], x: float) -> str | None:
    col = None
    for left, name in columns:
        if x >= left:
            col = name
    return col


def _table_rows(frags: list[Fragment]) -> list[_Row]:
    pages: dict[int, list[Fragment]] = {}
    for f in frags:
        pages.setdefault(f.page, []).append(f)
    tables = []  # (columns, table body, whether the table ends here) per page with a table
    for n in sorted(pages):
        page = pages[n]
        header = _header(page)
        if header is None:
            continue
        columns, top = header
        # Only left-margin text ends the table, so an asset named "I P O..." never does.
        ends = [f.y for f in page if f.y < top and _column_at(columns, f.x) is None
                and " ".join(f.text.split()).lower().startswith(
                    tuple(end.lower() for end in TABLE_END))]
        bottom = max(ends) + _Y_SLACK if ends else float("-inf")
        body = [f for f in page if bottom < f.y < top and not f.text.startswith("Filing ID #")]
        tables.append((columns, body, bool(ends)))
    anchors_by_page = [[f for f in body
                        if _column_at(columns, f.x) == "tx_type"
                        and f.text.lower() in _TX_BY_LOWER]
                       for columns, body, _ in tables]
    sizes = Counter(round(f.size, 1) for anchors in anchors_by_page for f in anchors)
    if not sizes:
        return []
    cell_size = sizes.most_common(1)[0][0]

    rows: list[_Row] = []
    for (columns, body, table_ends), anchors in zip(tables, anchors_by_page, strict=True):
        # A page can hold only the tail of the previous page's last row.
        starts = sorted({round(f.y, 1) for f in anchors}, reverse=True)
        page_rows = [_Row() for _ in starts]
        for f in body:
            if abs(f.size - cell_size) > 0.05:
                continue  # detail lines under each row
            col = _column_at(columns, f.x)
            if col is None:
                continue
            # The row whose baseline is the nearest at or above this line.
            i = next((i for i in range(len(starts) - 1, -1, -1)
                      if f.y <= starts[i] + _Y_SLACK), None)
            if i is not None:
                page_rows[i].add(col, f)
            elif rows:  # wrapped onto a new page above its first row: the previous row's
                rows[-1].add(col, f)
        rows.extend(page_rows)
        if table_ends:
            break  # nothing after the table's end is part of it
    return rows


def _amount_bounds(amount: str) -> tuple[int, int | None]:
    values = [int(v.replace(",", "")) for v in re.findall(r"\$([\d,]+)", amount)]
    if "Over" in amount:
        return values[0] + 1, None
    return values[0], values[-1]


def _ticker(asset: str, asset_type: str) -> str:
    if m := _TICKER.search(asset):
        return m.group(1)
    if asset_type in _TICKER_TYPES and (m := _ANY_CASE_TICKER.search(asset)):
        symbol = m.group(1).upper()
        return "" if symbol == "THE" else symbol  # "Walt Disney Company (The)"
    return ""


def _transaction(doc_id: str, seq: int, row: _Row) -> Transaction | None:
    asset, asset_type = row.text("asset"), ""
    if m := _ASSET_TYPE.match(asset):
        asset, asset_type = m.group(1), m.group(2).upper()
    amount = row.text("amount")
    try:
        low, high = _amount_bounds(amount)
        tx_date = datetime.strptime(row.text("tx_date"), _DAY).date()
        notified = datetime.strptime(row.text("notified_on"), _DAY).date()
    except (ValueError, IndexError):
        return None  # a row missing a date or amount is not a reportable transaction
    owner = row.text("owner").upper()
    tx_type = row.text("tx_type")
    return Transaction(
        doc_id=doc_id,
        seq=seq,
        owner=owner if owner in OWNERS else "",
        asset=asset,
        asset_type=asset_type,
        ticker=_ticker(asset, asset_type),
        tx_type=_TX_BY_LOWER.get(tx_type.lower(), tx_type),
        tx_date=tx_date,
        notified_on=notified,
        amount=amount,
        amount_low=low,
        amount_high=high,
    )


def _parse(doc_id: str, frags: list[Fragment]) -> tuple[list[Transaction], int]:
    """(transactions in filing order, number of table rows that did not parse)."""
    out: list[Transaction] = []
    unparsed = 0
    for row in _table_rows(frags):
        if tx := _transaction(doc_id, len(out), row):
            out.append(tx)
        else:
            unparsed += 1
    return out, unparsed


def parse_fragments(doc_id: str, frags: list[Fragment]) -> list[Transaction]:
    """Transactions in a PTR's positioned text, in filing order."""
    return _parse(doc_id, frags)[0]


def read_pdf(doc_id: str, pdf: bytes) -> tuple[str, list[Transaction]]:
    """(status, transactions) for one PTR PDF.

    Status starts with "ok" only when rows were found. A processed filing is never re-read,
    so rows that did not parse are counted in it, e.g. "ok (1 unparsed row)", to keep the
    loss findable.
    """
    frags = pdf_fragments(pdf)
    if not has_text_layer(frags):
        return NO_TEXT, []
    txs, unparsed = _parse(doc_id, frags)
    status = "ok" if txs else "no transactions"
    if unparsed:
        status += f" ({unparsed} unparsed row{'s' if unparsed > 1 else ''})"
    return status, txs


def fetch_pdf(year: int, doc_id: str) -> bytes:
    return http.get(PDF_URL.format(year=year, doc_id=doc_id))
