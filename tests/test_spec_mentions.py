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


def found(name, exclude=()):
    return set(IDX.find(f"We heard from {name} about this yesterday.", exclude))


@pytest.mark.parametrize("name, symbol", [
    ("Boeing", "BA"), ("Kroger", "KR"), ("Lowe's", "LOW"), ("Johnson & Johnson", "JNJ"),
    ("Procter & Gamble", "PG"), ("Nvidia", "NVDA"), ("Ford Motor Company", "F"),
    ("Goldman Sachs", "GS"),
    ("Nvidia's team", "NVDA"),
    ("Boeing's engineers", "BA"),
    ("AT&T", "T"),
    ("Merck", "MRK"),
    ("Deere", "DE"),
    ("Eli Lilly", "LLY"),
    ("United Airlines", "UAL"),
    ("United Parcel Service", "UPS"),
])
def test_well_known_companies_are_found(name, symbol):
    assert found(name) == {symbol}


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
    ("I yield to Mr. Goldman.", {"goldman"}),
    ("As Goldman said earlier, no.", {"goldman"}),
    ("Thank you, Senator Ford.", {"ford"}),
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


def test_companies_in_a_list_are_all_found():
    # Real sentence shape from hearings: "companies like X, Y, and Z".
    rows = [Listing("NFLX", "Netflix, Inc. - Common Stock", "Q"),
            Listing("QCOM", "QUALCOMM Incorporated - Common Stock", "Q"),
            Listing("WMT", "Walmart Inc. - Common Stock", "Q")]
    text = "Companies such as Netflix, Qualcomm, and Walmart testified."
    assert MentionIndex(rows).find(text).keys() == {"NFLX", "QCOM", "WMT"}


UNIVERSE = MentionIndex([
    Listing("GRMN", "Garmin Ltd. Common Stock", "N"),
    Listing("NFLX", "Netflix, Inc. - Common Stock", "Q"),
    Listing("QCOM", "QUALCOMM Incorporated - Common Stock", "Q"),
    Listing("INTC", "Intel Corporation - Common Stock", "Q"),
    Listing("SJM", "J.M. Smucker Company (The) Common Stock", "N"),
    Listing("DE", "Deere & Company Common Stock", "N")])


@pytest.mark.parametrize("text, symbols", [
    # Punctuation ends a name...
    ("They sued Netflix. Qualcomm settled.", {"NFLX", "QCOM"}),
    ("They named (Netflix) Qualcomm.", {"NFLX", "QCOM"}),
    ("Thank you, Mr. Chairman. Intel is here.", {"INTC"}),
    ("Thank you, Mr. Chairman, Garmin is here.", {"GRMN"}),
    # ...but the period of a title or an initial does not.
    ("We heard Mr. Garmin speak.", set()),
    ("We heard Maxine M. Garmin speak.", set()),
    ("We saw St. Garmin there.", set()),
    ("We buy J.M. Smucker jam.", {"SJM"}),
    # A possessive ends a name too, on either side of it.
    ("We saw Garmin's Kansas plant.", {"GRMN"}),
    ("We saw America's Garmin plant.", {"GRMN"}),
    ("We met Maxine Garmin's staff.", set()),
    ("We rode a John Deere tractor.", {"DE"}),
    ("Our STEM's R&D budget.", set()),
    ("They asked us. Garmin agreed.", {"GRMN"}),
    ("We saw the U.S. Garmin plant.", {"GRMN"}),  # so "J.M. Garmin" matches too
    ("Our Garminia plants grew.", set()),  # only a real possessive is trimmed
    # Titles count from the first word on, but only right before the name.
    ("Mr. Garmin spoke.", set()),
    ("Senator Ford spoke.", set()),
    ("The Chairman and Garmin disagree.", {"GRMN"}),
    # One all-caps word is an acronym unless it is a well-known name; two words are a name.
    ("We saw GARMIN there.", set()),
    ("They asked INTEL.", {"INTC"}),
    ("They asked LOCKHEED MARTIN.", {"LMT"}),
    # Acronyms, lone letters and capitalized linking words don't extend a name.
    ("We read the FCC Garmin order.", {"GRMN"}),
    ("In Part B Garmin appears.", {"GRMN"}),
    ("We agreed. The Garmin team left.", {"GRMN"}),
    ("They Sued Garmin And Qualcomm.", {"QCOM"}),  # "Sued Garmin" could be a person
])
def test_where_names_begin_and_end(text, symbols):
    assert set(UNIVERSE.find(text)) == symbols


def test_matched_text_leaves_out_the_possessive():
    assert UNIVERSE.find("We saw Garmin's plant.") == {"GRMN": "Garmin"}


def test_one_company_has_one_symbol_whatever_the_model_or_the_listing_order():
    rows = [Listing("GOOG", "Alphabet Inc. - Class C Capital Stock", "Q"),
            Listing("GOOGL", "Alphabet Inc. - Class A Common Stock", "Q"),
            Listing("RTX", "RTX Corporation Common Stock", "N"),
            Listing("BRK.A", "Berkshire Hathaway Inc. Common Stock", "N"),
            Listing("BRK.B", "Berkshire Hathaway Inc. New Common Stock", "N"),
            Listing("TGT", "Target Corporation Common Stock", "N"),  # never searched for
            Listing("ZZ", "Garmin Ltd. Common Stock", "N")]
    for listings in (rows, rows[::-1]):
        idx = MentionIndex(listings)
        assert [idx.canonical(s) for s in ("GOOG", "googl", "FB", "RTN", "BRK-B", "BRK.A", "ZZ",
                                           "TGT", "NOPE")] == [
            "GOOGL", "GOOGL", "META", "RTX", "BRK.B", "BRK.B", "ZZ", "TGT", "NOPE"]
        assert set(idx.find("Alphabet owns Google.")) <= {"GOOGL"}
        assert set(idx.find("They asked Berkshire Hathaway.")) == {"BRK.B"}


def test_listings_that_clean_to_everyday_words_are_not_companies():
    idx = MentionIndex([Listing("SGHC", "Super Group (SGHC) Limited Ordinary Shares", "N"),
                        Listing("CIA", "Citizens, Inc. Class A Common Stock ($1.00 Par)", "N"),
                        Listing("INTR", "Inter & Co. Inc. - Class A Common Shares", "Q"),
                        Listing("COHN", "Cohen & Company Inc.", "N"),
                        Listing("FAF", "First American Corporation (New) Common Stock", "N")])
    assert idx.find("Super. We met Citizens for Reform, Inter staff, Reps. Cohen, Garcia, and "
                    "the First American Forest Congress.") == {}
