"""Checks on the stored tables. Each returns the problems it found, naming the rows.

STOP: results computed on this data could be wrong, so a run must not start.
WARN: known or tolerable; the rows to exclude or the coverage to report are listed.

Checks only read. They use plain SQL and literal rules instead of the project's own parsers, so
that they can disagree with them. ``speakers`` is the one exception.
"""

from __future__ import annotations

import bisect
import json
import re
import sqlite3
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date

from ..ingest.people import Participant, resolve_speakers
from . import golden
from .nyse import trading_days

STOP, WARN = "STOP", "WARN"
BENCHMARK = "SPY"


@dataclass(frozen=True)
class Check:
    name: str
    severity: str
    why: str
    run: Callable[[sqlite3.Connection], list[str]]


CHECKS: dict[str, Check] = {}


def check(severity: str, why: str):
    def register(fn):
        CHECKS[fn.__name__] = Check(fn.__name__, severity, why, fn)
        return fn
    return register


def run_checks(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Problems by check name. The other checks need every column, so a broken schema ends it."""
    if broken := CHECKS["schema"].run(conn):
        return {"schema": broken}
    return {name: c.run(conn) for name, c in CHECKS.items()}


def _rows(conn, sql: str, *args) -> list[tuple]:
    return [tuple(r) for r in conn.execute(sql, args)]


# ---------------------------------------------------------------- structure
# table -> (columns, unique key). Written out here so a schema change is noticed.
TABLES = {
    "hearings": ("package_id title committee chamber congress held_on raw_text published_on "
                 "committee_id", "package_id"),
    "skipped_packages": ("package_id reason", "package_id"),
    "statements": ("package_id seq speaker text", "package_id, seq"),
    "model_outputs": ("id package_id seq task model output created_at latency_ms prompt_tokens "
                      "completion_tokens", "package_id, seq, task, model"),
    "tickers": ("symbol name exchange", "symbol"),
    "prices": ("symbol day adj_close", "symbol, day"),
    "price_coverage": ("symbol start end", "symbol"),
    "participants": ("package_id name role bioguide_id party state chamber description",
                     "package_id, role, name"),
    "filings": ("doc_id first last state_district year filing_date", "doc_id"),
    "ptr_documents": ("doc_id status transactions", "doc_id"),
    "ptr_transactions": ("doc_id seq owner asset asset_type ticker tx_type tx_date notified_on "
                         "amount amount_low amount_high", "doc_id, seq"),
}


@check(STOP, "A missing or renamed column breaks later joins.")
def schema(conn):
    out = []
    for table, (cols, _) in TABLES.items():
        have = {r[1] for r in _rows(conn, f"PRAGMA table_info({table})")}
        if missing := set(cols.split()) - have:
            out.append(f"{table}: missing {', '.join(sorted(missing))}")
    return out


@check(STOP, "Duplicate keys double-count rows in every join.")
def unique_keys(conn):
    return [f"{table}: {n} rows for {key} = {row}"
            for table, (_, key) in TABLES.items()
            for *row, n in _rows(conn, f"SELECT {key}, COUNT(*) FROM {table} GROUP BY {key} "
                                       "HAVING COUNT(*) > 1")]


# Columns that must hold real text. Blank tickers and party fields are legitimate.
REQUIRED = {"hearings": "package_id title committee held_on published_on raw_text",
            "statements": "package_id speaker text", "tickers": "symbol name",
            "filings": "doc_id last state_district filing_date",
            "ptr_transactions": "doc_id asset tx_type tx_date notified_on amount",
            "participants": "package_id name role", "model_outputs": "package_id task model output"}
# Text that a failed conversion leaves behind. NAN in capitals is a real symbol (a Nuveen fund).
PLACEHOLDERS = "('none', 'null', 'nan', 'n/a')"


@check(STOP, "Empty or placeholder values pass for data.")
def required_values(conn):
    out = []
    for table, cols in REQUIRED.items():
        for c in cols.split():
            for rowid, v in _rows(conn, f"SELECT rowid, {c} FROM {table} WHERE {c} IS NULL OR "
                                        f"length({c}) <= 4 AND (trim({c}) = '' OR "
                                        f"lower(trim({c})) IN {PLACEHOLDERS} AND {c} <> 'NAN')"):
                out.append(f"{table}.{c}: row {rowid} is {v!r}")
    for rowid, v in _rows(conn, "SELECT rowid, ticker FROM ptr_transactions WHERE ticker IS NULL "
                                "OR ticker <> upper(ticker) OR ticker IN ('NONE', 'NULL', 'N/A')"):
        out.append(f"ptr_transactions.ticker: row {rowid} is {v!r}")
    return out


ALLOWED = {
    ("hearings", "chamber"): ("HOUSE", "SENATE", "JOINT"),
    ("participants", "role"): ("member", "witness"),
    ("ptr_transactions", "tx_type"): ("P", "S", "S (partial)", "E"),
    ("ptr_transactions", "owner"): ("", "SP", "JT", "DC"),
    ("ptr_documents", "status"): ("ok", "no text layer", "no transactions", "http 404"),
}
NUMBERS = {("prices", "adj_close"): "real", ("ptr_transactions", "amount_low"): "integer",
           ("statements", "seq"): "integer", ("hearings", "congress"): "integer"}


@check(STOP, "An unknown code is silently dropped or misread by scoring.")
def allowed_values(conn):
    out = []
    for (table, col), ok in ALLOWED.items():
        marks = ",".join("?" * len(ok))
        out += [f"{table}.{col}: {n} rows are {v!r}" for v, n in _rows(
            conn, f"SELECT {col}, COUNT(*) FROM {table} WHERE {col} IS NULL OR {col} NOT IN "
                  f"({marks}) GROUP BY 1", *ok)]
    for (table, col), kind in NUMBERS.items():
        out += [f"{table}.{col}: {n} rows are {t}, not {kind}" for t, n in _rows(
            conn, f"SELECT typeof({col}), COUNT(*) FROM {table} WHERE typeof({col}) <> ? "
                  "GROUP BY 1", kind)]
    return out


DATES = [("hearings", "held_on"), ("hearings", "published_on"), ("filings", "filing_date"),
         ("ptr_transactions", "tx_date"), ("ptr_transactions", "notified_on"), ("prices", "day"),
         ("price_coverage", "start"), ("price_coverage", "end")]


@check(STOP, "A date in another format sorts and compares wrongly.")
def date_format(conn):
    return [f"{t}.{c}: {n} rows like {v!r}" for t, c in DATES for v, n in _rows(
        conn, f"SELECT min({c}), COUNT(*) FROM {t} WHERE {c} IS NOT NULL "
              f"AND ({c} IS NOT date({c}) OR length({c}) <> 10)") if n]


JOINS = [("statements", "package_id", "hearings"), ("participants", "package_id", "hearings"),
         ("ptr_documents", "doc_id", "filings"), ("ptr_transactions", "doc_id", "filings"),
         ("filings", "doc_id", "ptr_documents"), ("hearings", "package_id", "statements"),
         ("prices", "symbol", "price_coverage")]


@check(STOP, "Orphan rows vanish from joins without a word.")
def joins(conn):
    out = [f"{t}: {k} {v} is not in {parent}" for t, k, parent in JOINS for v, in _rows(
        conn, f"SELECT DISTINCT {k} FROM {t} WHERE {k} NOT IN (SELECT {k} FROM {parent})")]
    out += [f"model_outputs: {p}#{s} has no statement" for p, s in _rows(
        conn, "SELECT DISTINCT package_id, seq FROM model_outputs EXCEPT "
              "SELECT package_id, seq FROM statements")]
    return out + [f"ptr_documents: {d} says {n} trades, {m} stored" for d, n, m in _rows(
        conn, "SELECT d.doc_id, d.transactions, COUNT(t.doc_id) FROM ptr_documents d LEFT JOIN "
              "ptr_transactions t USING (doc_id) GROUP BY 1 "
              "HAVING d.transactions <> COUNT(t.doc_id)")]


# ---------------------------------------------------------------- hearings
@check(STOP, "Every statement and event in these hearings would count twice.")
def duplicate_hearings(conn):
    """Compares the words, so a reprint under a new package id is found too."""
    text: dict[str, list[str]] = defaultdict(list)
    for p, t in conn.execute("SELECT package_id, text FROM statements ORDER BY package_id, seq"):
        text[p].append(t)
    same = defaultdict(list)
    for p, turns in text.items():
        same[hash(tuple(turns))].append(p)
    return [f"{', '.join(ps)}: the same {len(text[ps[0]])} statements" for ps in same.values()
            if len(ps) > 1]


@check(STOP, "A gap means a turn was lost, or outputs point at the wrong statement.")
def statement_numbering(conn):
    return [f"{p}: {n} statements numbered {lo} to {hi}" for p, n, lo, hi in _rows(
        conn, "SELECT package_id, COUNT(*), MIN(seq), MAX(seq) FROM statements GROUP BY 1 "
              "HAVING MIN(seq) <> 0 OR MAX(seq) <> COUNT(*) - 1")]


SHARED_DATE = 0.05  # real data: the busiest publication day has under 1% of hearings


@check(STOP, "Trading on a transcript before it was public is lookahead.")
def publication_date(conn):
    """LIVE- hearings are public the day they are held; GovInfo never publishes that fast."""
    out = [f"{p}: held {h}, published {d}" for p, h, d in _rows(
        conn, "SELECT package_id, held_on, published_on FROM hearings WHERE published_on < held_on "
              "OR published_on = held_on AND package_id NOT LIKE 'LIVE-%'")]
    n = _rows(conn, "SELECT COUNT(*) FROM hearings")[0][0]
    out += [f"{k} of {n} hearings share the publication date {d}" for d, k in _rows(
        conn, "SELECT published_on, COUNT(*) FROM hearings GROUP BY 1")
        if k > max(3, SHARED_DATE * n)]
    return out


MAX_EMPTY_HEARINGS = 0.01  # GovInfo itself lists nobody for 1 of 1,146 hearings


@check(WARN, "Party, role and member features are empty for these hearings.")
def hearings_without_people(conn):
    """``people_present`` stops a run when this is widespread."""
    return [f"{p}: nobody listed" for p, in _rows(
        conn, "SELECT package_id FROM hearings WHERE package_id NOT LIKE 'LIVE-%' AND package_id "
              "NOT IN (SELECT package_id FROM participants)")]


@check(STOP, "Speaker details were not downloaded for these hearings.")
def people_present(conn):
    bad = len(hearings_without_people(conn))
    n = _rows(conn, "SELECT COUNT(*) FROM hearings")[0][0]
    return [f"{bad} of {n} hearings list nobody"] if bad > MAX_EMPTY_HEARINGS * n else []


MIN_KNOWN_TURNS = 0.5


@check(WARN, "Speaker features are unreliable where most turns match nobody.")
def speakers(conn):
    people, turns = defaultdict(list), defaultdict(dict)
    for p, *rest in _rows(conn, "SELECT package_id, name, role, bioguide_id, party, state, "
                                "chamber, description FROM participants"):
        people[p].append(Participant(*rest))
    for p, s, n in _rows(conn, "SELECT package_id, speaker, COUNT(*) FROM statements "
                               "GROUP BY 1, 2"):
        turns[p][s] = n
    out = []
    for p in people:
        known = resolve_speakers(turns[p], people[p])
        n, total = sum(turns[p][s] for s in known), sum(turns[p].values())
        if n < MIN_KNOWN_TURNS * total:
            out.append(f"{p}: {n} of {total} turns match a listed person")
    return out


LONG_STATEMENT = 20_000  # characters; about 20 minutes of speech


@check(WARN, "Likely an appended document credited to a speaker. Leave out of speech features.")
def long_statements(conn):
    return [f"{p}#{s} ({who}): {n:,} characters" for p, s, who, n in _rows(
        conn, "SELECT package_id, seq, speaker, length(text) FROM statements "
              "WHERE length(text) > ? ORDER BY 4 DESC", LONG_STATEMENT)]


# ---------------------------------------------------------------- model outputs
MIN_OWN_SHARE = 0.9  # real data: 97-99% of named companies are in their own statement


def _names(output: str) -> list[str]:
    found = json.loads(output).get("companies") or []
    if not isinstance(found, list):
        raise ValueError("companies is not a list")
    names = [str(c).lower().split(",")[0].strip() for c in found]
    return [n for n in names if len(n) >= 4 and n != "none"]


def _alignment(conn) -> tuple[list[str], list[str]]:
    """Outputs carry no copy of their input, so compare the companies they name with the text.

    Returns (answers that look misplaced, hearings where every named company is invented).
    """
    misplaced, invented, by_hearing = [], [], defaultdict(list)
    for p, s, model, o in _rows(conn, "SELECT package_id, seq, model, output FROM model_outputs "
                                      "WHERE task = 'combined'"):
        try:
            by_hearing[p].append((s, model, _names(o)))
        except (ValueError, AttributeError):
            misplaced.append(f"{p}#{s} {model}: output is not an object with a company list")
    total, own = Counter(), Counter()
    for p, items in by_hearing.items():
        text = dict(_rows(conn, "SELECT seq, lower(text) FROM statements WHERE package_id = ?", p))
        hits, n = Counter(), sum(len(names) for _, _, names in items)
        for s, model, names in items:
            total[model] += len(names)
            own[model] += sum(name in text.get(s, "") for name in names)
            for k in (-1, 0, 1):
                hits[k] += sum(name in text.get(s + k, "") for name in names)
        k = max((-1, 1), key=lambda k: hits[k])
        if n >= 2 and hits[k] > hits[0]:
            misplaced.append(f"{p}: {hits[k]} of {n} companies fit the statement at {k:+d}, "
                             f"{hits[0]} fit their own")
        elif n and not any(name in t for t in text.values() for _, _, ns in items for name in ns):
            invented.append(f"{p}: none of {n} companies appear anywhere in the hearing")
    misplaced += [f"{m}: only {own[m] / total[m]:.0%} of companies are in their statement"
                  for m in total if own[m] < MIN_OWN_SHARE * total[m]]
    return misplaced, invented


@check(STOP, "Answers attached to the wrong statement look normal but mean nothing.")
def output_alignment(conn):
    return _alignment(conn)[0]


@check(WARN, "The model made these up, or the answers belong to another hearing.")
def invented_companies(conn):
    return _alignment(conn)[1]


MODEL_SEES = 6_000  # llm.tasks.MAX_STATEMENT_CHARS; a test keeps the two equal


@check(WARN, "The answer covers only the start of the statement.")
def truncated_outputs(conn):
    return [f"{p}#{s} {m}: saw {MODEL_SEES:,} of {n:,} characters" for p, s, m, n in _rows(
        conn, "SELECT package_id, seq, model, length(text) FROM model_outputs JOIN statements "
              "USING (package_id, seq) WHERE length(text) > ?", MODEL_SEES)]


# ---------------------------------------------------------------- companies
# Large companies listed throughout 2022-26. If one is missing, the listing step is broken.
# Each symbol with a word from its name, so names attached to the wrong symbol are noticed.
EXPECTED = dict(x.split(":") for x in (
    "AAPL:apple MSFT:microsoft AMZN:amazon GOOGL:alphabet META:meta NVDA:nvidia TSLA:tesla "
    "INTC:intel JPM:morgan BAC:america WFC:wells C:citigroup GS:goldman XOM:exxon CVX:chevron "
    "BA:boeing LMT:lockheed F:ford GM:general WMT:walmart KO:coca PEP:pepsi PG:procter JNJ:johnson "
    "PFE:pfizer HD:depot CAT:caterpillar DE:deere T:at&t VZ:verizon DIS:disney UNH:unitedhealth "
    "UPS:parcel UAL:airlines URI:rentals").split())
# Listed for part of 2022-26 and often discussed in hearings. By name: SI is another company now.
FORMER = ["Silicon Valley Bank|SVB Financial", "Signature Bank", "First Republic Bank", "Twitter",
          "Silvergate", "Credit Suisse", "Activision", "Pioneer Natural"]


@check(STOP, "Hearings about these companies can't produce an event.")
def expected_listings(conn):
    have = dict(_rows(conn, "SELECT symbol, name FROM tickers"))
    return [f"{s} is not in tickers" if s not in have else f"{s} is named {have[s]!r}"
            for s, word in EXPECTED.items() if word not in have.get(s, "").lower()]


@check(WARN, "Results leave out companies that failed, merged or were renamed.")
def former_listings(conn):
    names = [n.lower() for n, in _rows(conn, "SELECT name FROM tickers")]
    return [f"{f.split('|')[0]} is not in tickers" for f in FORMER
            if not any(alt.lower() in n for alt in f.split("|") for n in names)]


_GENERIC = set("inc corp corporation co company companies ltd limited plc common stock class the "
               "group holdings holding ordinary shares share new series capital trust and of each "
               "representing american depositary units llc".split())


def _words(name: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", name.lower()) if w not in _GENERIC and len(w) > 1}


def _same_company(a: str, b: str) -> bool:
    squash = ["".join(re.findall(r"[a-z0-9]", s.lower())) for s in (a, b)]
    return bool(_words(a) & _words(b)) or squash[0][:4] == squash[1][:4]


@check(WARN, "The symbol belongs to another company now, or was renamed. Don't join on it alone.")
def reused_tickers(conn):
    return [f"{t}: traded as {a!r}, now {b!r}" for t, a, b in _rows(
        conn, "SELECT DISTINCT ticker, asset, name FROM ptr_transactions JOIN tickers "
              "ON symbol = ticker WHERE asset_type = 'ST'")
        if not _same_company(re.sub(r"\([^)]*\)", "", a), b)]


@check(WARN, "These trades drop out of any join to listings.")
def unlisted_tickers(conn):
    return [f"{t}: {n} stock trades" for t, n in _rows(
        conn, "SELECT ticker, COUNT(*) FROM ptr_transactions WHERE asset_type = 'ST' AND "
              "ticker <> '' AND ticker NOT IN (SELECT symbol FROM tickers) GROUP BY 1 "
              "ORDER BY 2 DESC")]


# ---------------------------------------------------------------- trades
MAX_BAD_DATES = 0.01  # filers make typos (0.5% of rows today); more than this is a parser fault


@check(WARN, "Exclude these rows; the true date is unknown.")
def trade_dates(conn):
    """traded <= notified <= filed. ``trade_dates_share`` stops a run when this is widespread."""
    return [f"{d}#{s}: traded {t}, notified {n}, filed {f}" for d, s, t, n, f in _rows(
        conn, "SELECT doc_id, t.seq, tx_date, notified_on, filing_date FROM ptr_transactions t "
              "JOIN filings USING (doc_id) WHERE tx_date > filing_date OR notified_on < tx_date "
              "OR notified_on > filing_date OR tx_date < '2012-04-04'")]


@check(STOP, "Too many impossible dates to be filers' typos.")
def trade_dates_share(conn):
    bad, n = len(trade_dates(conn)), _rows(conn, "SELECT COUNT(*) FROM ptr_transactions")[0][0]
    return [f"{bad} of {n} trades have impossible dates"] if bad > MAX_BAD_DATES * n else []


# The House form's fixed brackets. Exact dollar amounts are also allowed.
BRACKETS = {
    "$1,001 - $15,000": (1001, 15000), "$15,001 - $50,000": (15001, 50000),
    "$50,001 - $100,000": (50001, 100000), "$100,001 - $250,000": (100001, 250000),
    "$250,001 - $500,000": (250001, 500000), "$500,001 - $1,000,000": (500001, 1000000),
    "$1,000,001 - $5,000,000": (1000001, 5000000), "$5,000,001 - $25,000,000": (5000001, 25000000),
    "$25,000,001 - $50,000,000": (25000001, 50000000), "Over $50,000,000": (50000001, None),
    "Spouse/DC Over $1,000,000": (1000001, None),
}


@check(STOP, "Trade sizes would be wrong.")
def trade_amounts(conn):
    out = []
    for amount, lo, hi, n in _rows(conn, "SELECT amount, amount_low, amount_high, COUNT(*) FROM "
                                         "ptr_transactions GROUP BY 1, 2, 3"):
        want = BRACKETS.get(amount)
        if want is None and re.fullmatch(r"\$[\d,]+(\.\d\d)?", amount):
            want = (int(amount[1:].replace(",", "").split(".")[0]),) * 2
        if want != (lo, hi):
            out.append(f"{n} rows say {amount!r} but are stored as {lo} to {hi}")
    return out


@check(WARN, "The filing names a ticker that was not read.")
def garbled_tickers(conn):
    return [f"{d}#{s}: {a}" for d, s, a in _rows(
        conn, "SELECT doc_id, seq, asset FROM ptr_transactions WHERE asset_type = 'ST' AND "
              "ticker = ''") if re.search(r"\(\s*[A-Za-z][A-Za-z. ]{0,6}\)\s*$", a)]


@check(WARN, "Trades in these filings are missing, mostly from the same few members.")
def unread_filings(conn):
    return [f"{last} ({sd}): {bad} of {n} filings unread" for last, sd, bad, n in _rows(
        conn, "SELECT last, state_district, SUM(status <> 'ok'), COUNT(*) FROM filings JOIN "
              "ptr_documents USING (doc_id) GROUP BY 1, 2 HAVING SUM(status <> 'ok') > 0 "
              "ORDER BY 3 DESC")]


@check(WARN, "The same trades would count twice.")
def duplicate_filings(conn):
    rows = defaultdict(list)
    for d, *r in _rows(conn, "SELECT doc_id, last, state_district, owner, asset, tx_type, tx_date, "
                             "amount FROM ptr_transactions JOIN filings USING (doc_id)"):
        rows[d].append(tuple(r))
    same = defaultdict(list)
    for d, r in rows.items():
        same[tuple(sorted(r))].append(d)
    return [f"{', '.join(sorted(ds))}: the same {len(r)} trades" for r, ds in same.items()
            if len(ds) > 1]


# ---------------------------------------------------------------- prices
def _prices(conn) -> dict[str, dict[str, float]]:
    """Usable prices only. ``price_values`` and ``date_format`` report the rest."""
    out: dict[str, dict[str, float]] = defaultdict(dict)
    for s, d, p in conn.execute("SELECT symbol, day, adj_close FROM prices WHERE "
                                "typeof(adj_close) IN ('real', 'integer') AND adj_close > 0 "
                                "AND day IS date(day) AND length(day) = 10 "
                                "ORDER BY symbol, day"):
        out[s][d] = p
    return out


def _calendar(px: dict[str, dict[str, float]]) -> list[str]:
    days = [d for series in px.values() for d in (min(series), max(series))]
    if not days:
        return []
    return [d.isoformat() for d in
            trading_days(date.fromisoformat(min(days)), date.fromisoformat(max(days)))]


MAX_MISSING_DAYS = 2  # a trading halt; a longer hole makes holding periods wrong


@check(STOP, "Holding periods are counted in trading days.")
def price_calendar(conn):
    px = _prices(conn)
    cal = _calendar(px)
    known, out = set(cal), []
    for s, series in px.items():
        if extra := sorted(set(series) - known):
            out.append(f"{s}: {len(extra)} prices on days the NYSE was closed, first {extra[0]}")
        span = cal[bisect.bisect_left(cal, min(series)):bisect.bisect_right(cal, max(series))]
        missing = [d for d in span if d not in series]
        if len(missing) > (0 if s == BENCHMARK else MAX_MISSING_DAYS):
            out.append(f"{s}: {len(missing)} trading days missing, first {missing[0]}")
    if px and BENCHMARK not in px:
        out.append(f"{BENCHMARK} has no prices")
    elif px and max(px[BENCHMARK]) < cal[-1]:
        out.append(f"{BENCHMARK} stops on {max(px[BENCHMARK])}, others run to {cal[-1]}")
    return out


@check(WARN, "Delisted, or a download that stopped early. Later events in it are lost.")
def price_ends(conn):
    """Against the last price of any company, and the range the coverage table claims."""
    px = _prices(conn)
    if not px:
        return []
    last = max(max(v) for v in px.values())
    out = []
    for s, end in _rows(conn, "SELECT symbol, end FROM price_coverage "
                                  "WHERE end IS date(end) ORDER BY symbol"):
        if s not in px:
            out.append(f"{s}: no prices, though marked as downloaded")
        elif (date.fromisoformat(min(end, last)) - date.fromisoformat(max(px[s]))).days > 7:
            out.append(f"{s}: last price {max(px[s])}, marked as downloaded to {end}")
    return out


SPIKE = 2  # real data: the largest is x1.53 (QUBT, 2024-12-18), a genuine news spike


@check(STOP, "A single wrong price creates a false gain and a false loss.")
def price_spikes(conn):
    """A large one-day move that is undone the next day, such as a price in cents."""
    out = []
    for s, series in _prices(conn).items():
        days = list(series)
        for a, b, c in zip(days, days[1:], days[2:], strict=False):
            up = series[b] / series[a]
            if not 1 / SPIKE < up < SPIKE and abs(series[c] / series[a] - 1) < 0.1:
                out.append(f"{s} {b}: x{up:.2f} for one day")
    return out


@check(STOP, "A price must be a positive number.")
def price_values(conn):
    return [f"{s} {d}: {p!r}" for s, d, p in _rows(
        conn, "SELECT symbol, day, adj_close FROM prices WHERE typeof(adj_close) NOT IN "
              "('real', 'integer') OR adj_close <= 0 OR adj_close > 1e9")]


@check(STOP, "One company's prices are stored under two symbols.")
def price_identity(conn):
    pairs, days = Counter(), Counter()
    at = defaultdict(list)
    for s, d, p in conn.execute("SELECT symbol, day, adj_close FROM prices"):
        at[d, p].append(s)
        days[s] += 1
    for symbols in at.values():
        if len(symbols) > 1:
            symbols.sort()
            pairs.update((a, b) for i, a in enumerate(symbols) for b in symbols[i + 1:])
    return [f"{a} and {b}: same price on {n} days" for (a, b), n in pairs.items()
            if n >= 10 and n > 0.5 * min(days[a], days[b])]


@check(STOP, "Prices shifted by a day let a backtest trade on tomorrow's close.")
def price_shift(conn):
    """Stocks move with the market the same day. Can't see a shift in a stock that ignores it."""
    px = _prices(conn)
    if BENCHMARK not in px:
        return []
    cal, out = _calendar(px), []

    def returns(s):
        v = px[s]
        return {i: v[b] / v[a] - 1 for i, (a, b) in enumerate(zip(cal, cal[1:], strict=False))
                if a in v and b in v}

    market = returns(BENCHMARK)
    for s in px:
        r = returns(s)
        if s == BENCHMARK or len(r) < 40:
            continue
        corr = {}
        for lag in (-1, 0, 1):
            pairs = [(x, market[i + lag]) for i, x in r.items() if i + lag in market]
            xs, ys = zip(*pairs, strict=True)
            flat = min(statistics.pstdev(xs), statistics.pstdev(ys)) == 0
            corr[lag] = 0.0 if flat else statistics.correlation(xs, ys)
        lag = max((-1, 1), key=corr.get)
        if corr[lag] > 0.2 and corr[lag] > corr[0] + 0.15:
            out.append(f"{s}: follows {BENCHMARK} at {lag:+d} day ({corr[lag]:.2f}) better than "
                       f"the same day ({corr[0]:.2f})")
    return out


SPLITS = (1.5, 2, 3, 4, 5, 6, 7, 8, 10, 15, 20, 25, 30, 50)  # O'Reilly 15, Chipotle 50


@check(WARN, "May be an unadjusted split. Confirm with a second source before using.")
def price_jumps(conn):
    """One-day falls near 1/split, and rises near a reverse split. Most are real news."""
    out = []
    for s, series in _prices(conn).items():
        days = list(series)
        for a, b in zip(days, days[1:], strict=False):
            ratio = series[b] / series[a]
            near = [k for k in SPLITS for want in (k, 1 / k) if abs(ratio / want - 1) < 0.05]
            if near and not 0.72 < ratio < 1.4:
                out.append(f"{s} {b}: x{ratio:.2f}, close to a {near[0]:g}-for-1 split")
    return out


# ---------------------------------------------------------------- need more than the tables
# Same rule as backtest.event_study.MAX_ENTRY_WAIT on branch matching-fixes. Import it from there
# once the branches are combined, so there is one definition.
MAX_ENTRY_WAIT = 7  # calendar days


def late_entries(conn: sqlite3.Connection, events: Iterable[tuple[str, str]]) -> list[str]:
    """STOP. ``events``: (ticker, decision date). The first price after the decision must come
    within ``MAX_ENTRY_WAIT`` days, or the backtest buys a stock that wasn't trading yet."""
    px, out = {s: list(v) for s, v in _prices(conn).items()}, []
    for ticker, decided in events:
        days = px.get(ticker, [])
        i = bisect.bisect_right(days, decided)
        # With no later price the backtest already skips the event and reports it.
        if i < len(days) and (date.fromisoformat(days[i])
                              - date.fromisoformat(decided)).days > MAX_ENTRY_WAIT:
            out.append(f"{ticker}: decided {decided}, first price {days[i]}")
    return out


def golden_records(conn: sqlite3.Connection, src=golden) -> list[str]:
    """STOP. Stored rows must equal the values typed in from the source documents."""
    out = []
    for s, day, move in src.MOVES:
        got = _rows(conn, "SELECT adj_close FROM prices WHERE symbol = ? AND day <= ? "
                          "ORDER BY day DESC LIMIT 2", s, day)
        real = got[0][0] / got[1][0] - 1 if len(got) == 2 else None
        if real is None or abs(real - move) > 0.01:
            out.append(f"{s} moved {move:+.1%} on {day}; stored {real}")
    for doc, n in src.FILING_ROWS.items():
        have = _rows(conn, "SELECT COUNT(*) FROM ptr_transactions WHERE doc_id = ?", doc)[0][0]
        if have != n:
            out.append(f"{doc}: the PDF has {n} trades, {have} stored")
    for t in src.TRADES:
        if not _rows(conn, "SELECT 1 FROM ptr_transactions WHERE doc_id = ? AND owner = ? AND "
                           "ticker = ? AND tx_type = ? AND tx_date = ? AND notified_on = ? AND "
                           "amount = ?", *t):
            out.append(f"trade not stored as printed: {t}")
    for pid, held, published in src.HEARINGS:
        got = _rows(conn, "SELECT held_on, published_on FROM hearings WHERE package_id = ?", pid)
        if got != [(held, published)]:
            out.append(f"{pid}: source says {held}, {published}; stored {got}")
    for pid, seq, who, start in src.STATEMENTS:
        got = _rows(conn, "SELECT speaker, substr(text, 1, ?) FROM statements WHERE package_id = ? "
                          "AND seq = ?", len(start), pid, seq)
        if got != [(who, start)]:
            out.append(f"{pid}#{seq}: source says {who}: {start!r}; stored {got}")
    return out

