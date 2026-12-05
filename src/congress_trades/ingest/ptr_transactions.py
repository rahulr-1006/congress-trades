"""Transactions from House Periodic Transaction Report (PTR) PDFs.

E-filed PTRs (doc IDs ``2xxxxxxx``) are generated PDFs with a text layer. They are
RC4-encrypted with an empty user password, and their fonts map glyph IDs through ToUnicode
CMaps, so reading them needs a real PDF library: ``pypdf``, the optional ``pdf`` extra.
Paper filings (``8xxxxxx``/``9xxxxxx``, ~13% in 2025) are scanned images with no text layer
and are reported as such rather than OCR'd.

pypdf's plain text for one transaction row looks like::

    SP AbbVie Inc. Common Stock (ABBV)
    [ST]
    S (partial) 07/22/2025 08/13/2025 $1,001 - $15,000
    F S: New
    S O: Charles Schwab Brokerage Account 924

Labels such as "Filing Status" come out as their first letter only (the rest of each word
is set in a font without a text mapping), which is why detail lines read ``F S:``. Rows
wrap at arbitrary points, so parsing joins the table body into one string and matches rows
by their fixed tail: ``[asset type] tx-type date date amount``.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import date, datetime

from .. import http

PDF_URL = "https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/{year}/{doc_id}.pdf"
NO_TEXT = "no text layer"  # scanned paper filing

TX_TYPES = {"P": "purchase", "S": "sale", "S (partial)": "partial sale", "E": "exchange"}
OWNERS = {"SP": "spouse", "JT": "joint", "DC": "dependent child"}

_TABLE_HEADER = {"ID Owner Asset Transaction", "Type", "Date Notification", "Date",
                 "Amount Cap.", "Gains >", "$200?"}
# Per-row detail lines (Filing Status, Subholding Of, Description, Comments, Location).
_DETAIL = re.compile(r"^(?:F S|S O|D|C|L):")
# Everything after the transactions table: footnote, investment vehicles, certification.
_TABLE_END = re.compile(r"^(?:\* For the complete list|I V D$|I P O$|C S$)")
_FILING_ID = re.compile(r"^Filing ID #\d+$")

_DATE = r"\d\d/\d\d/\d{4}"
_MONEY = r"\$[\d,]+"
# The fixed columns that end every row; the asset cell before them wraps freely.
TAIL_RE = re.compile(
    r"(?<!\S)(?P<tx>S \(partial\)|P|S|E)\s+"
    rf"(?P<date>{_DATE})\s+(?P<notified>{_DATE})\s+"
    rf"(?P<amount>{_MONEY}\s*-\s*{_MONEY}|(?:Spouse/DC )?Over {_MONEY}|{_MONEY})"
)
_ASSET_TYPE = re.compile(r"\s*\[([A-Z]{2})\]")
_OWNER = re.compile(r"^(SP|JT|DC)\s+")
_TICKER = re.compile(r"\(([A-Z][A-Z0-9.\-]{0,9})\)\s*$")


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


def pdf_text(pdf: bytes) -> str:
    """Text of every page, in order. Needs pypdf (``pip install -e '.[pdf]'``)."""
    try:
        from pypdf import PdfReader
    except ImportError as e:  # stdlib-only installs still ingest the PTR index
        raise RuntimeError("PTR transactions need pypdf: pip install -e '.[pdf]'") from e
    reader = PdfReader(io.BytesIO(pdf))
    return "\n".join(page.extract_text() or "" for page in reader.pages).replace("\x00", "")


def require_pypdf() -> None:
    """Fail before a run starts, not once per document, when the extra is missing."""
    try:
        import pypdf  # noqa: F401
    except ImportError as e:
        raise RuntimeError("PTR transactions need pypdf: pip install -e '.[pdf]'") from e


def has_text_layer(text: str) -> bool:
    return "$200?" in text  # last line of the e-filed table header


def _table_body(text: str) -> str:
    lines, in_table = [], False
    for raw in text.splitlines():
        line = raw.strip()
        if line == "$200?":
            in_table = True  # the header repeats on every page
            continue
        if not in_table or line in _TABLE_HEADER or _FILING_ID.match(line):
            continue
        if _TABLE_END.match(line):
            break
        if line and not _DETAIL.match(line):
            lines.append(line)
    return " ".join(lines)


def _day(s: str) -> date:
    return datetime.strptime(s, "%m/%d/%Y").date()


def _amount_bounds(amount: str) -> tuple[int, int | None]:
    values = [int(v.replace(",", "")) for v in re.findall(r"\$([\d,]+)", amount)]
    if "Over" in amount:
        return values[0] + 1, None
    return values[0], values[-1]


def _asset_cells(body: str, tails: list[re.Match]) -> list[str]:
    """Asset text for each row, given the row tails found in the table body.

    pypdf emits the tail columns at the height of the asset cell's middle line, so a
    wrapped asset can straddle its own tail: "SP Autodesk, Inc. - Common Stock P 06/17/2025
    08/13/2025 $1,001 - $15,000 (ADSK) [ST]". A row whose text before the tail has no
    "[XX]" asset-type code takes the text after it, up to the code, as its continuation.
    """
    bounds = [0, *(x for t in tails for x in t.span()), len(body)]
    segments = [body[bounds[i]:bounds[i + 1]] for i in range(0, len(bounds), 2)]
    cells = []
    for i in range(len(tails)):
        cell = segments[i]
        if not _ASSET_TYPE.search(cell) and (code := _ASSET_TYPE.search(segments[i + 1])):
            cell += " " + segments[i + 1][:code.end()]
            segments[i + 1] = segments[i + 1][code.end():]
        cells.append(" ".join(cell.split()))
    return cells


def parse_transactions(doc_id: str, text: str) -> list[Transaction]:
    """Transactions in a PTR's extracted text, in filing order."""
    body = _table_body(text)
    tails = list(TAIL_RE.finditer(body))
    out: list[Transaction] = []
    for tail, cell in zip(tails, _asset_cells(body, tails), strict=True):
        owner = ""
        if o := _OWNER.match(cell):
            owner, cell = o.group(1), cell[o.end():]
        code = _ASSET_TYPE.search(cell)
        asset = cell[:code.start()] if code else cell
        ticker = _TICKER.search(asset)
        low, high = _amount_bounds(tail.group("amount"))
        out.append(Transaction(
            doc_id=doc_id,
            seq=len(out),
            owner=owner,
            asset=asset.strip(),
            asset_type=code.group(1) if code else "",
            ticker=ticker.group(1) if ticker else "",
            tx_type=tail.group("tx"),
            tx_date=_day(tail.group("date")),
            notified_on=_day(tail.group("notified")),
            amount=" ".join(tail.group("amount").split()),
            amount_low=low,
            amount_high=high,
        ))
    return out


def read_pdf(doc_id: str, pdf: bytes) -> tuple[str, list[Transaction]]:
    """(status, transactions) for one PTR PDF; status is "ok" only when rows were found."""
    text = pdf_text(pdf)
    if not has_text_layer(text):
        return NO_TEXT, []
    txs = parse_transactions(doc_id, text)
    return ("ok" if txs else "no transactions"), txs


def fetch_pdf(year: int, doc_id: str) -> bytes:
    return http.get(PDF_URL.format(year=year, doc_id=doc_id))
