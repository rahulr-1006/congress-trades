"""Company matching against facts anyone can look up, not against what the matcher returns.

LISTINGS holds rows from Nasdaq Trader's public symbol files (Dec 2026); the expected
symbol for each company is its real ticker. The module docstring sets the bar: the pre-filter
"favors recall ... misses cost a signal".
"""

import pytest

from congress_trades.market.tickers import Listing, MentionIndex, parse_symbol_file

OTHER = """ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol
BA|Boeing Company (The) Common Stock|N|BA|N|100|N|BA
DE|Deere & Company Common Stock|N|DE|N|40|N|DE
F|Ford Motor Company Common Stock|N|F|N|100|N|F
GS|Goldman Sachs Group, Inc. (The) Common Stock|N|GS|N|40|N|GS
JNJ|Johnson & Johnson Common Stock|N|JNJ|N|40|N|JNJ
KR|Kroger Company (The) Common Stock|N|KR|N|100|N|KR
LLY|Eli Lilly and Company Common Stock|N|LLY|N|10|N|LLY
LOW|Lowe's Companies, Inc. Common Stock|N|LOW|N|100|N|LOW
MRK|Merck & Company, Inc. Common Stock (new)|N|MRK|N|100|N|MRK
PG|Procter & Gamble Company (The) Common Stock|N|PG|N|100|N|PG
T|AT&T Inc.|N|T|N|100|N|T
UPS|United Parcel Service, Inc. Common Stock|N|UPS|N|100|N|UPS
LLYX|Defiance Daily Target 2X Long LLY ETF|P|LLYX|Y|100|N|LLYX
File Creation Time: 1223202621:31||||||
"""
NASDAQ = """Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF
GOOGL|Alphabet Inc. - Class A Common Stock|Q|N|N|40|N
NVDA|NVIDIA Corporation - Common Stock|Q|N|N|100|N
UAL|United Airlines Holdings, Inc. - Common Stock|Q|N|N|100|N
CTBI|Community Trust Bancorp, Inc. - Common Stock|Q|N|N|100|N
"""
LISTINGS = parse_symbol_file(NASDAQ, "Symbol", "Q") + parse_symbol_file(OTHER, "ACT Symbol", None)
IDX = MentionIndex(LISTINGS)


def bug(why):
    return pytest.mark.xfail(strict=True, reason=f"KNOWN BUG: {why}")


def found(name, exclude=()):
    return set(IDX.find(f"We heard from {name} about this yesterday.", exclude))


@pytest.mark.parametrize("name, symbol", [
    ("Boeing", "BA"), ("Kroger", "KR"), ("Lowe's", "LOW"), ("Johnson & Johnson", "JNJ"),
    ("Procter & Gamble", "PG"), ("Nvidia", "NVDA"), ("Ford Motor Company", "F"),
    ("Goldman Sachs", "GS"),
    pytest.param("Nvidia's team", "NVDA", marks=bug("possessives never match")),
    pytest.param("Boeing's engineers", "BA", marks=bug("possessives never match")),
    pytest.param("AT&T", "T", marks=bug("all-caps names are treated as acronyms")),
    pytest.param("Merck", "MRK", marks=bug("'Merck & Company' is indexed as 'merck &'")),
    pytest.param("Deere", "DE", marks=bug("'Deere & Company' is indexed as 'deere &'")),
    pytest.param("Eli Lilly", "LLY", marks=bug("indexed as 'eli lilly and'")),
    pytest.param("United Airlines", "UAL", marks=bug("'unit' in SKIP_WORDS matches 'United'")),
    pytest.param("United Parcel Service", "UPS", marks=bug("'unit' matches 'United'")),
])
def test_well_known_companies_are_found(name, symbol):
    assert found(name) == {symbol}


@bug("SKIP_WORDS are matched as substrings: 'unit' drops United*, Community*, Opportunity*")
def test_only_non_common_securities_are_dropped_from_the_universe():
    symbols = {x.symbol for x in LISTINGS}
    assert "LLYX" not in symbols  # an ETF
    assert {"UPS", "UAL", "CTBI"} <= symbols


def test_units_warrants_rights_and_preferreds_are_dropped():
    header = NASDAQ.splitlines()[0]
    names = ["Foo Corp - Unit", "Foo Corp - Warrants", "Foo Corp - Rights",
             "Foo Corp - 5.25% Series A", "Foo Corp - Preferred Stock", "Foo Corp - Senior Notes"]
    rows = [f"X{i}|{n}|Q|N|N|100|N" for i, n in enumerate(names)]
    assert parse_symbol_file("\n".join([header, *rows]), "Symbol", "Q") == []


def test_exchange_comes_from_the_file_unless_given():
    by = {x.symbol: x for x in LISTINGS}
    assert by["BA"] == Listing("BA", "Boeing Company (The) Common Stock", "N")
    assert by["NVDA"].exchange == "Q"


@pytest.mark.parametrize("text, speakers", [
    pytest.param("I yield to Mr. Goldman.", {"goldman"}, marks=bug(
        "aliases skip the title and speaker-surname checks (Rep. Dan Goldman -> GS)")),
    pytest.param("As Goldman said earlier, no.", {"goldman"}, marks=bug(
        "aliases skip the speaker-surname check")),
    pytest.param("Thank you, Senator Ford.", {"ford"}, marks=bug(
        "aliases skip the title check (-> Ford Motor)")),
    ("Thank you, Mr. Kroger.", set()),
    ("As Kroger said earlier, no.", {"kroger"}),
])
def test_people_are_not_companies(text, speakers):
    assert IDX.find(text, speakers) == {}


def test_real_company_still_found_next_to_people():
    assert IDX.find("Mr. Smith asked Boeing and then Kroger.") == {"BA": "Boeing", "KR": "Kroger"}


def test_matched_text_is_the_first_mention_as_written():
    assert IDX.find("Goldman Sachs met Boeing. Goldman left.") == {"GS": "Goldman Sachs",
                                                                  "BA": "Boeing"}


def test_shorter_symbol_wins_between_share_classes():
    rows = [Listing("ZORVA", "Zorvex Inc. - Class A Common Stock", "Q"),
            Listing("ZORV", "Zorvex Inc. - Common Stock", "Q"),
            Listing("ZORB", "Zorvex Inc. - Class B Common Stock", "Q")]
    assert MentionIndex(rows).find("Ask Zorvex now.") == {"ZORV": "Zorvex"}
    assert MentionIndex(rows[::-1]).find("Ask Zorvex now.") == {"ZORB": "Zorvex"}


@bug("punctuation is ignored, so names in a comma-separated list hide each other")
def test_companies_in_a_list_are_all_found():
    # Real sentence shape from hearings: "companies like X, Y, and Z".
    rows = [Listing("NFLX", "Netflix, Inc. - Common Stock", "Q"),
            Listing("QCOM", "QUALCOMM Incorporated - Common Stock", "Q"),
            Listing("WMT", "Walmart Inc. - Common Stock", "Q")]
    text = "Companies such as Netflix, Qualcomm, and Walmart testified."
    assert MentionIndex(rows).find(text).keys() == {"NFLX", "QCOM", "WMT"}
