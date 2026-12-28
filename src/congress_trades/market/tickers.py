"""US-listed ticker universe + fast company-name mention detection.

Source: Nasdaq Trader symbol directory (all Nasdaq + NYSE/NYSE American/Arca listings, no key).
Caveat: this is the *current* listing set, so companies that were later delisted or acquired
are missing (survivorship bias); backtests report how many mentions couldn't be mapped.

Mention detection is a cheap pre-filter that decides which statements are worth spending LLM
time on. It favors recall: false positives just cost an LLM call; misses cost a signal.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from importlib import resources

from .. import http

NASDAQ_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"

TOKEN_RE = re.compile(r"[A-Za-z0-9&]+(?:['.\-][A-Za-z0-9&]+)*")
SUFFIXES = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "companies", "ltd", "limited",
    "plc", "llc", "lp", "l.p", "sa", "s.a", "nv", "n.v", "ag", "se", "holdings", "holding",
    "group", "the", "common", "stock", "shares", "ordinary", "class", "a", "b", "c",
}
# Security types that aren't common stock. Whole words only: "unit" must not match "United".
SKIP_RE = re.compile(
    r"\b(?:warrants?|rights?|units?|preferred|notes?|debentures?|depositary)\b|%", re.IGNORECASE)
# Single-word company names that are also everyday words in hearings.
STOPNAMES = {
    "target", "visa", "ally", "block", "gap", "match", "progressive", "southern", "general",
    "united", "american", "first", "energy", "insight", "unity", "snap", "square", "shift",
    "liberty", "frontier", "national", "republic", "global", "international", "pioneer",
    "public", "service", "trust", "union", "federal", "security", "capital", "community",
    "state", "states", "america", "data", "health", "care", "financial", "realty", "bank",
    "evolution", "progress", "opportunity", "freedom", "patriot", "veterans", "trade",
    "commerce", "chair", "member", "members", "act", "congress", "senate", "house", "china",
    "india", "mexico", "canada", "europe", "texas", "florida", "york", "california", "ohio",
    "u.s", "us", "one", "new", "best", "safety", "vision", "mission", "summit", "pacific",
    "atlantic", "central", "western", "eastern", "northern", "core", "nuclear", "solar",
    "water", "power", "oil", "gas", "steel", "home", "life", "credit", "post", "times",
    "world", "online", "digital", "smart", "clear", "bright", "standard", "focus", "impact",
    # Found in the 2022-23 dev hearings: "joint hearing", the Celsius crypto lender (not
    # Celsius Holdings), place names, and names that are rarely the company in a hearing.
    "joint", "celsius", "duluth", "employers", "grande", "dana", "cato",
    "waters",  # "Waters of the United States" (WOTUS rule), Rep. Maxine Waters
    "travelers", "megan", "alps", "fermi",  # first name, mountains, Fermilab
    # Super Group, Citizens Inc, Inter & Co, Cohen & Company.
    "super", "citizens", "inter", "cohen",
}
# Multi-word names that are generic phrases in hearing language, plus common first names.
GENERIC_PHRASES = {
    "financial institutions", "community bankers", "national security", "first national",
    "american national", "first american", "federal reserve", "capital markets", "public storage",
    "public policy", "american financial", "national bank", "american resources",
    "tennessee valley authority",
    "dave", "john", "mike", "bob", "tom", "jim", "bill", "joe", "steve", "mark",
}
# Lowercase words that may precede a company name without making it part of a longer name.
_LINKING = {"the", "a", "an", "and", "or", "but", "of", "to", "in", "on", "at", "by", "for",
            "from", "with", "as", "like", "about", "than", "said", "says", "versus", "vs"}
ALIASES = {
    "google": "GOOGL", "youtube": "GOOGL", "facebook": "META", "instagram": "META",
    "whatsapp": "META", "jpmorgan": "JPM", "jp morgan": "JPM", "goldman sachs": "GS",
    "goldman": "GS", "morgan stanley": "MS", "citi": "C", "citigroup": "C", "citibank": "C",
    "bank of america": "BAC", "wells fargo": "WFC", "exxon": "XOM", "exxonmobil": "XOM",
    "lockheed": "LMT", "lockheed martin": "LMT", "raytheon": "RTX", "northrop": "NOC",
    "general dynamics": "GD", "boeing": "BA", "nvidia": "NVDA", "microsoft": "MSFT",
    "apple": "AAPL", "amazon": "AMZN", "tesla": "TSLA", "intel": "INTC", "micron": "MU",
    "tsmc": "TSM", "pfizer": "PFE", "moderna": "MRNA", "unitedhealth": "UNH",
    "berkshire": "BRK.B", "chevron": "CVX", "palantir": "PLTR", "coinbase": "COIN",
    "oracle": "ORCL", "ford": "F", "caterpillar": "CAT", "honeywell": "HON",
    "john deere": "DE",
}
# Symbols that models still write for a listing now known by another one.
FORMER_SYMBOLS = {"FB": "META", "RTN": "RTX", "BRK.A": "BRK.B"}


@cache
def common_words() -> frozenset[str]:
    """Single-word company names that are also dictionary words (see common_words.txt)."""
    text = resources.files(__package__).joinpath("common_words.txt").read_text()
    return frozenset(ln for ln in text.splitlines() if ln and not ln.startswith("#"))


TITLES = {"mr", "ms", "mrs", "dr", "chairman", "chairwoman", "chair", "senator", "sen",
          "representative", "rep", "congressman", "congresswoman", "secretary", "general",
          "admiral", "ambassador", "judge", "governor", "member", "leader", "director"}
# A period after one of these, or after an initial, doesn't end a sentence.
_ABBREVIATIONS = {"mr", "ms", "mrs", "dr", "sen", "rep", "gen", "gov", "lt", "col", "hon",
                  "prof", "st"}


@dataclass(frozen=True)
class Listing:
    symbol: str
    name: str
    exchange: str


def _tokens(text: str) -> list[str]:
    return TOKEN_RE.findall(text)


def clean_name(security_name: str) -> str:
    """'NVIDIA Corporation - Common Stock' -> 'nvidia'; 'Merck & Company, Inc. (new)' -> 'merck'."""
    base = re.sub(r"\([^)]*\)", " ", security_name).split(" - ")[0]
    toks = [t.lower().strip(".,") for t in _tokens(base)]
    while toks and (toks[-1] in SUFFIXES or toks[-1] in ("&", "and")):
        toks.pop()
    # "The Joint Corp." must index as "joint" so the single-word stoplist applies to it.
    while toks and toks[0] == "the":
        toks.pop(0)
    return " ".join(toks)


def parse_symbol_file(text: str, symbol_col: str, exchange: str | None) -> list[Listing]:
    lines = [ln for ln in text.splitlines() if ln and not ln.startswith("File Creation Time")]
    header = lines[0].split("|")
    out = []
    for ln in lines[1:]:
        row = dict(zip(header, ln.split("|"), strict=False))
        name = row.get("Security Name", "")
        if row.get("ETF") == "Y" or row.get("Test Issue") == "Y":
            continue
        if SKIP_RE.search(name):
            continue
        out.append(Listing(row[symbol_col], name, exchange or row.get("Exchange", "")))
    return out


def fetch_listings() -> list[Listing]:
    nasdaq = parse_symbol_file(http.get(NASDAQ_URL).decode(), "Symbol", "Q")
    other = parse_symbol_file(http.get(OTHER_URL).decode(), "ACT Symbol", None)
    return nasdaq + other


class MentionIndex:
    """n-gram lookup from cleaned company names to tickers. O(tokens) per statement."""

    MAX_N = 5

    def __init__(self, listings: Iterable[Listing]):
        self.index: dict[tuple[str, ...], str] = {}
        share_classes: dict[str, list[str]] = {}  # company name -> its symbols
        for lst in listings:
            name = clean_name(lst.name)
            share_classes.setdefault(name, []).append(lst.symbol)
            key = tuple(name.split())
            if not key or len(name) < 4 or len(key) > self.MAX_N:
                continue
            if len(key) == 1 and (key[0] in STOPNAMES or key[0] in common_words()):
                continue
            if name in GENERIC_PHRASES:
                continue
            # Prefer the first listing seen (e.g. GOOGL before GOOG) and shortest symbols.
            if key not in self.index or len(lst.symbol) < len(self.index[key]):
                self.index[key] = lst.symbol
        self.aliases = {tuple(a.split()) for a in ALIASES}
        for alias, sym in ALIASES.items():
            self.index[tuple(alias.split())] = sym
        # Symbol -> the one symbol ``find`` reports for that company.
        self._canonical: dict[str, str] = {}
        reported = set(ALIASES.values())
        for name, symbols in share_classes.items():
            main = next((s for s in symbols if s in reported), self.index.get(tuple(name.split())))
            if name and main:
                self._canonical.update(dict.fromkeys(symbols, main))
        self._canonical.update(FORMER_SYMBOLS)
        self.index = {k: self._canonical.get(s, s) for k, s in self.index.items()}

    def canonical(self, symbol: str) -> str:
        """The symbol ``find`` uses for the same company: GOOG -> GOOGL, FB -> META."""
        symbol = symbol.upper().replace("-", ".")  # BRK-B is Yahoo's spelling of BRK.B
        return self._canonical.get(symbol, symbol)

    def find(self, text: str, exclude: Iterable[str] = ()) -> dict[str, str]:
        """Return {ticker: matched text} for company names mentioned in ``text``.

        ``exclude``: lowercase single words to ignore, e.g. the surnames of the hearing's
        speakers (so "Rogers" the chairman isn't read as Rogers Corp).
        """
        excluded = set(exclude)
        spans = list(TOKEN_RE.finditer(text))
        toks = [m.group() for m in spans]
        low = [t.lower().strip(".") for t in toks]
        # breaks[j]: a name can't run on from token j - 1 to token j.
        breaks = [True, *(self._breaks_name(a.group(), text[a.end():b.start()])
                          for a, b in zip(spans, spans[1:], strict=False)), True]
        initials = {j for j, m in enumerate(spans)  # "Maxine M. Garmin"
                    if len(m.group()) == 1 and text[m.end() : m.end() + 1] == "."}
        hits: dict[str, str] = {}
        i = 0
        while i < len(toks):
            for n in range(min(self.MAX_N, len(toks) - i), 0, -1):
                key = tuple(low[i : i + n])
                matched = " ".join(toks[i : i + n])
                if key not in self.index and key[-1].endswith("'s"):  # "Boeing's", not "Lowe's"
                    key, matched = (*key[:-1], key[-1][:-2]), matched[:-2]
                # Single all-caps words are usually acronyms (STEM, CHIPS), not companies.
                single = n == 1 and key not in self.aliases
                acronym = single and matched.isupper() and "&" not in matched  # but AT&T is one
                titled = i > 0 and low[i - 1] in TITLES and not breaks[i]
                person = n == 1 and (key[0] in excluded or titled)
                longer = single and self._inside_longer_name(toks, low, breaks, initials, i)
                if (key in self.index and toks[i][:1].isupper() and not acronym and not person
                        and not longer):
                    hits.setdefault(self.index[key], matched)
                    i += n
                    break
            else:
                i += 1
        return hits

    @staticmethod
    def _breaks_name(before: str, between: str) -> bool:
        """Does a name have to end at ``before``, given the text up to the next word?"""
        if before.lower().endswith("'s"):
            return True
        if between.strip() == ".":  # "Mr. Ford" and "J. Garmin" carry on; "at Walmart. We" ends
            return len(before) > 1 and "." not in before and before.lower() not in _ABBREVIATIONS
        return bool(between.strip())

    @staticmethod
    def _inside_longer_name(
        toks: list[str], low: list[str], breaks: list[bool], initials: set[int], i: int
    ) -> bool:
        """A one-word match touching another capitalized word is usually part of a longer
        proper noun: "Maxine Waters", "Cato Institute", "Rio Grande", "Celsius Network".
        Corporate suffixes ("Microvast Holdings") and linking words ("The Microvast") don't
        count, nor do words on the other side of punctuation ("Netflix, Qualcomm, and Walmart").
        Statement-initial words are capitalized anyway, so they don't count either.
        """
        def capitalized(j: int) -> bool:
            return toks[j][:1].isupper() and (not toks[j].isupper() or j in initials)

        prev_is_name = (i > 1 and not breaks[i] and capitalized(i - 1)
                        and low[i - 1] not in _LINKING)
        next_is_name = (not breaks[i + 1] and capitalized(i + 1)
                        and low[i + 1] not in SUFFIXES and low[i + 1] not in _LINKING)
        return prev_is_name or next_is_name


class NameResolver:
    """Whole company name -> ticker, for names a model wrote out ("The Coca-Cola Company").

    Unlike ``MentionIndex`` it never searches running text, so everyday words that are also
    companies (Target, Visa) are safe to resolve. Spacing and corporate suffixes are ignored
    ("JPMorgan Chase & Co." = "JP Morgan Chase"), and a trailing descriptor may be left off
    ("Mondelez" = "Mondelez International") when only one listing fits. Anything else that is
    not a current listing resolves to None, which drops invented companies.
    """

    DESCRIPTORS = ("international", "technologies", "industries", "brands", "laboratories",
                   "pharmaceuticals", "motor", "motors", "platforms", "de nemours")
    ALIASES = {**ALIASES, "alphabet": "GOOGL",
               # Former names that models still use.
               "raytheon technologies": "RTX", "westlake chemical": "WLK"}

    def __init__(self, listings: Iterable[Listing]):
        self.index: dict[str, str] = {}
        short: dict[str, set[str]] = {}  # name without its descriptor -> full keys
        for lst in listings:
            name = self.clean(lst.name)
            key = self._squash(name)
            if not key:
                continue
            if key not in self.index or len(lst.symbol) < len(self.index[key]):
                self.index[key] = lst.symbol
            for d in self.DESCRIPTORS:
                if name.endswith(f" {d}"):
                    short.setdefault(self._squash(name.removesuffix(d)), set()).add(key)
        for key, full in short.items():
            if len(full) == 1:
                self.index.setdefault(key, self.index[next(iter(full))])
        self.index.update({self._squash(a): sym for a, sym in self.ALIASES.items()})

    clean = staticmethod(clean_name)

    @staticmethod
    def _squash(name: str) -> str:
        # The word "and" goes too: listings write "Procter & Gamble", models often don't.
        return re.sub(r"\band\b|[^a-z0-9]", "", name)

    def find(self, company: str) -> str | None:
        return self.index.get(self._squash(self.clean(company)))


def speaker_surnames(speakers: Iterable[str]) -> set[str]:
    """'Mr. Rogers', 'Chairman Rogers' -> {'rogers'}."""
    return {sp.split()[-1].lower() for sp in speakers if sp}
