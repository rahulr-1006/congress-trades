"""Match reported parent-company names to U.S.-listed tickers.

Precision first: a match needs the whole normalized name to agree (or a hand-written alias in
``parents.py``). Names that only partly agree are left unmatched, never guessed.

``market/tickers.py`` answers a different question (which companies does this sentence
mention?) and skips ADRs and partnership units, which matter here (Rio Tinto, BHP, Energy
Transfer), so listings are parsed separately.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache

from ..market.tickers import GENERIC_PHRASES, STOPNAMES, Listing, common_words
from .parents import ALIASES, NOT_LISTED

_SECURITY_RE = re.compile(
    r"\s(?:-\s|(?:new\s)?(?:class\s[a-z]\s|series\s[a-z]\s)?(?:(?:subordinate|non)[ -]?voting\s|"
    r"limited\svoting\s)?(?:common|ordinary|capital\sstock|registered|"
    r"(?:ny|new\syork)\sregist\w+|sponsored|"  # not "Bank of New York Mellon"
    r"american\sdeposit[ao]ry|ads|adr|depositary|subordinate)\b).*$",
    re.I,
)
_NOT_EQUITY_RE = re.compile(
    r"\b(?:warrants?|rights?|preferred|preference|notes?|debentures?|bonds?|etf|etn|fund)\b|%", re.I
)
_UNITS_RE = re.compile(r"\bunits?\b", re.I)
_COMMON_UNITS_RE = re.compile(r"\b(?:common|partnership|partner|depositary)\b", re.I)

_ABBREV = {
    "intl": "international", "mfg": "manufacturing", "inds": "industries", "natl": "national",
    "chem": "chemical", "chems": "chemicals", "svcs": "services", "tech": "technologies",
    "technology": "technologies", "labs": "laboratories", "bros": "brothers", "amer": "american",
    "pharma": "pharmaceuticals", "grp": "group", "prods": "products", "matls": "materials",
}
_LEGAL = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "companies", "ltd", "limited",
    "plc", "llc", "lp", "llp", "lllp", "sa", "se", "ag", "nv", "bv", "spa", "ab", "as", "asa",
    "oyj", "gmbh", "kg", "kgaa", "kk", "pbc", "holdings", "holding", "hldgs", "group", "the",
    "and", "sab", "cv", "de", "srl", "public",
}
# Same legal form, different spelling. Used when the whole name, suffix included, must agree.
_LEGAL_FORM = {
    "corp": "corporation", "co": "company", "cos": "companies", "inc": "incorporated",
    "ltd": "limited", "hldgs": "holdings",
}
_ABBREV |= _LEGAL_FORM
_LEGAL |= set(_LEGAL_FORM)
# German forms that never belong to a U.S.-listed namesake: Merck KGaA is not Merck & Co.
_FOREIGN_FORM = {"kgaa", "gmbh"}
_REGION = {"usa", "us", "america", "americas", "north", "na"}


@dataclass(frozen=True)
class Match:
    ticker: str
    tier: str  # "exact" | "alias" | "regional" | "alt"
    listing: str  # security name matched, for auditing


def tokens(name: str, *, expand: bool = True) -> tuple[str, ...]:
    """'The Sherwin-Williams Co.' -> ('sherwin', 'williams', 'company').

    ``expand=False`` keeps abbreviations as written, which tells Tetra Tech from Tetra Technologies.
    Legal forms are expanded either way: "Corp" or "Corporation" is the reporter's spelling, not
    evidence of which Independent Bank Corp. (INDB, IBCP) is meant.
    """
    s = name.lower().replace("&", " and ")
    s = re.sub(r"\([^)]*\)|\bd/b/a\b", " ", s)
    s = re.sub(r"['\u2019`]", "", s)
    # "S.A.B. de C.V." -> "sab de cv"
    s = re.sub(r"\b((?:[a-z]\s?\.\s?)+[a-z]?)(?=\W|$)",
               lambda m: re.sub(r"[\s.]", "", m[1]) + " ", s)
    toks = re.findall(r"[a-z0-9]+", s)
    spelled_out = _ABBREV if expand else _LEGAL_FORM
    toks = [spelled_out.get(t, t) for t in toks]
    # "S A", "L P", "N V", "P L C": join trailing single letters so they read as a legal suffix.
    tail: list[str] = []
    while toks and len(toks[-1]) == 1 and toks[-1].isalpha():
        tail.insert(0, toks.pop())
    if tail:
        toks.append("".join(tail))
    toks = [t for t in toks if t != "and"]
    while len(toks) > 1 and toks[0] == "the":
        toks.pop(0)
    return tuple(toks)


def normalize(name: str) -> tuple[str, ...]:
    """``tokens`` without the legal suffix: ('sherwin', 'williams')."""
    toks = list(tokens(name))
    while len(toks) > 1 and toks[-1] in _LEGAL:
        toks.pop()
    return tuple(toks)


def _key(toks: Iterable[str]) -> str:
    return "".join(toks)  # "Exxon Mobil" == "ExxonMobil"


def parse_listings(nasdaq: str, other: str) -> list[Listing]:
    """Operating companies' common equity, ADRs and partnership units; no ETFs or derivatives."""
    out = []
    for text, sym, exchange in ((nasdaq, "Symbol", "Q"), (other, "ACT Symbol", "")):
        lines = [ln for ln in text.splitlines() if ln and not ln.startswith("File Creation")]
        header = lines[0].split("|")
        for ln in lines[1:]:
            row = dict(zip(header, ln.split("|"), strict=False))
            name = row.get("Security Name", "").strip()
            if row.get("ETF") == "Y" or row.get("Test Issue") == "Y":
                continue
            if _NOT_EQUITY_RE.search(name):
                continue
            if _UNITS_RE.search(name) and not _COMMON_UNITS_RE.search(name):
                continue  # SPAC units
            out.append(Listing(row[sym], name, exchange or row.get("Exchange", "")))
    return out


def _same_company(a: Listing, b: Listing) -> bool:
    """Share classes of one company (UA/UAA, LBRDA/LBRDK) rather than two namesakes.

    First Bancorp (FBNC) and First BanCorp. (FBP) have the same name, so symbols decide.
    """
    x, y = sorted((re.sub(r"\W", "", s.symbol) for s in (a, b)), key=len)
    names = {_key(tokens(_company_part(s.name), expand=False)) for s in (a, b)}
    return len(names) == 1 and (y.startswith(x) or (len(x) == len(y) and x[:-1] == y[:-1]))


def _company_part(security: str) -> str:
    return _SECURITY_RE.sub("", re.sub(r"\([^)]*\)", " ", security))


def _index(listings: Iterable[Listing], key: Callable[[str], str]) -> dict[str, Listing]:
    """Key -> listing, shortest symbol first. Keys shared by different companies are left out."""
    groups: dict[str, list[Listing]] = defaultdict(list)
    for lst in listings:
        groups[key(_company_part(lst.name))].append(lst)
    out = {}
    for k, group in groups.items():
        best = min(group, key=lambda x: len(x.symbol))
        if k and all(_same_company(best, x) for x in group):
            out[k] = best
    return out


class TickerMatcher:
    def __init__(self, listings: Iterable[Listing]):
        listings = list(listings)
        self.by_symbol = {lst.symbol: lst for lst in listings}
        self.by_raw = _index(listings, lambda n: _key(tokens(n, expand=False)))  # as written
        self.by_full = _index(listings, lambda n: _key(tokens(n)))  # abbreviations expanded
        self.by_key = _index(listings, lambda n: _key(normalize(n)))  # legal suffix removed
        # An alias to a ticker that is no longer listed is dropped, not trusted.
        self.aliases = {
            _key(normalize(name)): self.by_symbol[sym]
            for name, sym in ALIASES.items()
            if sym in self.by_symbol
        }
        self.stale_aliases = sorted(n for n, sym in ALIASES.items() if sym not in self.by_symbol)
        # Keyed on the full name so "Merck KGaA" is excluded without excluding "Merck & Co".
        self.not_listed = {_key(tokens(n)): why for n, why in NOT_LISTED.items()}
        self.match = lru_cache(maxsize=None)(self._match)

    def _match(self, name: str) -> Match | None:
        toks = normalize(name)
        key, full = _key(toks), _key(tokens(name))
        if not key or full in self.not_listed or set(tokens(name)) & _FOREIGN_FORM:
            return None
        if key in self.aliases:
            lst = self.aliases[key]
            return Match(lst.symbol, "alias", lst.name)
        lst = self.by_raw.get(_key(tokens(name, expand=False))) or self.by_full.get(full)
        if lst:
            return Match(lst.symbol, "exact", lst.name)
        if self._generic(toks):
            return None
        if key in self.by_key:
            lst = self.by_key[key]
            return Match(lst.symbol, "exact", lst.name)
        core = list(toks)
        while len(core) > 1 and (core[-1] in _REGION or core[-1] in _LEGAL):
            core.pop()
        if len(core) < len(toks) and not self._generic(core):
            lst = self.by_key.get(_key(core))
            if lst:
                return Match(lst.symbol, "regional", lst.name)
        return None

    @staticmethod
    def _generic(toks: Iterable[str]) -> bool:
        """Names too common to trust unless the legal form agrees too ("Pioneer", "Summit")."""
        toks = tuple(toks)
        if len(toks) == 1:
            return len(toks[0]) < 3 or toks[0] in STOPNAMES or toks[0] in common_words()
        return " ".join(toks) in GENERIC_PHRASES

    def resolve(self, company: str, alt_company: str = "") -> Match | None:
        """Try the main company name, then the other parent level (e.g. the foreign parent)."""
        m = self.match(company) if company else None
        if m is None and alt_company and not self.why_unlisted(company):
            alt = self.match(alt_company)
            if alt:
                return Match(alt.ticker, "alt", alt.listing)
        return m

    def why_unlisted(self, company: str) -> str:
        """Reason recorded in ``parents.NOT_LISTED``, or "" if nobody has looked."""
        return self.not_listed.get(_key(tokens(company)), "")
