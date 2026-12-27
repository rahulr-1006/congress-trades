"""Company <-> chemical lookup: parsers, name matching and queries. No network, no big files."""

import csv
import io
import zipfile

import pytest

from congress_trades.chemicals import lookup, pesticides, sources
from congress_trades.chemicals.match import (
    TickerMatcher,
    _same_company,
    normalize,
    parse_listings,
)
from congress_trades.chemicals.parents import ALIASES, NOT_LISTED, SUCCESSORS
from congress_trades.market.tickers import Listing

NASDAQ = """\
Symbol|Security Name|Market Category|Test Issue|Financial Status|Lot|ETF|NextShares
STLD|Steel Dynamics, Inc. - Common Stock|Q|N|N|100|N|N
MP|MP Materials Corp. - Common Stock|Q|N|N|100|N|N
ZZZU|Example Acquisition Corp. - Units|Q|N|N|100|N|N
LITP|Example Lithium Miners ETF|G|N|N|100|Y|N
File Creation Time: 1218202617:03|||||||
"""
OTHER = """ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol
ALB|Albemarle Corporation Common Stock|N|ALB|N|100|N|ALB
ALB$A|Albemarle Corporation Depositary Shares 7.25% Series A Preferred Stock|N|A|N|100|N|A
BALL|Ball Corporation Common Stock|N|BALL|N|100|N|BALL
BRK.B|Berkshire Hathaway Inc. Class B Common Stock|N|BRK.B|N|100|N|BRK.B
ET|Energy Transfer LP Common Units|N|ET|N|100|N|ET
ANDG|Andersen Group Inc. Class A Common Stock|N|ANDG|N|100|N|ANDG
MRK|Merck & Company, Inc. Common Stock (new)|N|MRK|N|100|N|MRK
CTVA|Corteva, Inc. Common Stock |N|CTVA|N|100|N|CTVA
ECL|Ecolab Inc. Common Stock|N|ECL|N|100|N|ECL
MATX|Matson, Inc. Common Stock|N|MATX|N|100|N|MATX
PKG|Packaging Corporation of America Common Stock|N|PKG|N|100|N|PKG
RIO|Rio Tinto Plc Common Stock|N|RIO|N|100|N|RIO
SACH|Sachem Capital Corp. Common Shares|A|SACH|N|100|N|SACH
SHEL|Shell PLC American Depositary Shares (each representing two (2))|N|SHEL|N|100|N|SHEL
TVC|Tennessee Valley Authority Common Stock|N|TVC|N|100|N|TVC
XOM|ExxonMobil Holdings Corporation Common Stock|N|XOM|N|100|N|XOM
"""


@pytest.fixture(scope="module")
def matcher():
    return TickerMatcher(parse_listings(NASDAQ, OTHER))


def test_listings_keep_adrs_and_partnerships_but_not_derivatives():
    symbols = {x.symbol for x in parse_listings(NASDAQ, OTHER)}
    assert {"SHEL", "ET", "RIO"} <= symbols
    assert not symbols & {"ZZZU", "LITP", "ALB$A"}


@pytest.mark.parametrize("name, expected", [
    ("The Sherwin-Williams Co.", ("sherwin", "williams")),
    ("SOCIEDAD QUIMICA Y MINERA S A", ("sociedad", "quimica", "y", "minera")),
    ("PLAINS ALL AMERICAN PIPELINE L P", ("plains", "all", "american", "pipeline")),
    ("Cemex, S.A.B. de C.V.", ("cemex",)),
])
def test_normalize_drops_legal_suffixes(name, expected):
    assert normalize(name) == expected


@pytest.mark.parametrize("name, ticker, tier", [
    ("ALBEMARLE CORP", "ALB", "exact"),
    ("EXXON MOBIL CORP", "XOM", "exact"),  # spacing differs
    ("PACKAGING CORP OF AMERICA", "PKG", "exact"),  # abbreviation mid-name
    ("BALL CORP", "BALL", "exact"),  # everyday word, but the legal form agrees
    ("RIO TINTO AMERICA INC", "RIO", "regional"),
    ("U.S. Borax", "RIO", "alias"),
    ("BERKSHIRE HATHAWAY INC", "BRK.B", "alias"),
])
def test_match(matcher, name, ticker, tier):
    m = matcher.match(name)
    assert (m.ticker, m.tier) == (ticker, tier)


@pytest.mark.parametrize("name", [
    "MERCK KGAA",  # German Merck, not Merck & Co
    "ANDERSEN CORP",  # window maker, not the listed tax firm
    "SACHEM INC",  # chemical maker, not Sachem Capital
    "BALL",  # everyday word with nothing to confirm it
    "TENNESSEE VALLEY AUTHORITY",  # TVC is a bond, whatever the exchange file calls it
    "ALBEMARLE PAVING CO",  # partial overlap is never enough
    "",
])
def test_no_match(matcher, name):
    assert matcher.match(name) is None


def test_foreign_parent_is_the_fallback_but_not_for_known_unlisted(matcher):
    m = matcher.resolve("SHELL PETROLEUM INC", "SHELL PLC")
    assert (m.ticker, m.tier) == ("SHEL", "alt")
    assert matcher.resolve("CARGILL INC", "SHELL PLC") is None
    assert matcher.why_unlisted("CARGILL INC") == "private or cooperative"


def test_alias_to_a_delisted_ticker_is_dropped(matcher):
    assert "HALLIBURTON ENERGY SERVICES INC" in matcher.stale_aliases  # HAL not in the fixture
    assert matcher.match("HALLIBURTON ENERGY SERVICES INC") is None


def test_no_name_is_both_alias_and_not_listed():
    assert not set(ALIASES) & set(NOT_LISTED)


TRI_COLS = ["YEAR", "TRIFD", "FACILITY NAME", "ST", "PARENT CO NAME", "STANDARD PARENT CO NAME",
            "STANDARD FOREIGN PARENT CO NAME", "CHEMICAL", "CAS#", "INDUSTRY SECTOR"]


def _csv(header, rows):
    buf = io.StringIO()
    csv.writer(buf).writerows([header, *rows])
    return buf.getvalue()


def _tri():
    header = [f"{i}. {c}" for i, c in enumerate(TRI_COLS, 1)]
    return _csv(header, [
        ["2025", "F1", "SILVER PEAK", "NV", "ALBEMARLE", "ALBEMARLE CORP", "NA",
         "Lithium carbonate", "554-13-2", "Chemicals"],
        ["2025", "F2", "LONE PLANT INC", "OH", "NA", "NA", "NA", "Lead", "7439-92-1",
         "Hazardous Waste"],
        ["truncated"],
    ]).encode()


def test_parse_tri_uses_facility_name_when_no_parent():
    a, b = sources.parse_tri(_tri())
    assert (a.company, a.relation, a.alt_company, a.cas) == ("ALBEMARLE CORP", "parent", "",
                                                             "554-13-2")
    assert (b.company, b.relation) == ("LONE PLANT INC", "facility")
    assert (a.role, b.role) == ("reports", "waste site")


def _cdr():
    header = ["CHEMICAL NAME", "CHEMICAL ID", "STANDARDIZED PARENT COMPANY NAME",
              "DOMESTIC PARENT COMPANY NAME", "SITE NAME", "SITE STATE",
              "EPA FACILITY REGISTRY ID", "ACTIVITY"]
    text = _csv(header, [
        ["Cerium oxide (CeO2)", "1306-38-3", "SHELL PLC", "Shell Petroleum Inc.", "S", "TX", "1",
         "Import"],
        ["Cerium oxide (CeO2)", "1306-38-3", "CBI", "CBI", "CBI", "CBI", "", "CBI"],
    ])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("2024 CDR Manufacture-Import Information.csv", b"\xef\xbb\xbf" + text.encode())
    return buf.getvalue()


def test_parse_cdr_marks_confidential_parents():
    a, b = sources.parse_cdr(_cdr())
    assert (a.company, a.alt_company, a.role) == ("SHELL PLC", "Shell Petroleum Inc.", "import")
    assert (b.company, b.facility, b.role) == ("", "", "withheld")


def _col(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _xlsx(rows):
    """Smallest workbook ``read_xlsx`` accepts; blank cells are left out, as Excel does."""
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    strings, body = [], ""
    for n, row in enumerate(rows, 1):
        cells = ""
        for i, v in enumerate(row):
            if v:
                cells += f'<c r="{_col(i)}{n}" t="s"><v>{len(strings)}</v></c>'
                strings.append(v)
        body += f"<row>{cells}</row>"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        items = "".join(f"<si><t>{s}</t></si>" for s in strings)
        zf.writestr("xl/sharedStrings.xml", f"<sst {ns}>{items}</sst>")
        zf.writestr("xl/worksheets/sheet1.xml",
                    f"<worksheet {ns}><sheetData>{body}</sheetData></worksheet>")
    return buf.getvalue()


def _usgs():
    owners = [c for i in range(1, 10) for c in (f"Equity Owner {i}", f"Share of Equity Owner {i}")]
    header = ["Published Year", "USGS Facility ID", "Facility Name", "Feature Type",
              "Level 2 (Commodity)", "Level 3 (Type)", "Facility Status",
              "First-Level Administrative Division name", "Major Operating Company", *owners]
    return _xlsx([
        header,
        ["2026", "USA1", "Boron Mine", "Mines and Quarries", "Lithium  ", "", "Assumed active",
         "California", "U.S. Borax", "Rio Tinto Group", "100"],
        ["2026", "USA2", "Mountain Pass", "Mines and Quarries", "Rare earths", "Mine",
         "Assumed active", "California", "", "MP Materials Corp.", "60", "Someone Else", ""],
    ])


def test_parse_usgs_emits_owners_and_separate_operator():
    links = list(sources.parse_usgs(_usgs()))
    assert [(x.company, x.relation, x.share) for x in links] == [
        ("Rio Tinto Group", "owner", 100.0),
        ("U.S. Borax", "operator", None),
        ("MP Materials Corp.", "owner", 60.0),
        ("Someone Else", "owner", None),
    ]
    assert links[0].substance == "Lithium" and links[0].role == "mines and quarries"


@pytest.mark.parametrize("substance, expected", [
    ("Cerium oxide (CeO2)", {"cerium", "rare earths"}),
    ("Rare earths", {"rare earths"}),
    ("Lithium carbonate", {"lithium"}),
    ("Lead compounds", {"lead"}),
    ("Tinuvin leaded blend", set()),  # whole words only
    ("Toluene", set()),
])
def test_minerals_in(substance, expected):
    assert sources.minerals_in(substance) == expected



def test_official_list_has_60_minerals():
    assert len(sources.CRITICAL_MINERALS) == 60


@pytest.fixture(scope="module")
def rows(matcher):
    return lookup.resolve(
        [*sources.parse_tri(_tri()), *sources.parse_cdr(_cdr()), *sources.parse_usgs(_usgs())],
        matcher,
    )


def test_find_by_mineral_ticker_company_and_cas(rows):
    assert {r.ticker for r in lookup.find(rows, substance="lithium")} == {"ALB", "RIO"}
    assert {r.ticker for r in lookup.find(rows, substance="rare earths")} == {"MP", "SHEL", ""}
    assert {r.link.source for r in lookup.find(rows, ticker="alb")} == {"tri"}
    assert len(lookup.find(rows, company="borax")) == 1
    assert len(lookup.find(rows, substance="554-13-2")) == 1


def test_coverage_accounts_for_every_row(rows):
    for stats in lookup.coverage(rows).values():
        assert stats["rows"] == sum(
            stats[k] for k in ("rows_matched", "rows_not_listed", "rows_unresolved",
                               "rows_withheld"))


def test_csv_round_trip_and_sample_is_reproducible(rows, tmp_path):
    path = tmp_path / "links.csv"
    lookup.write_csv(rows, path)
    assert lookup.read_csv(path) == rows
    first = lookup.sample_pairs(rows, 3, seed=1)
    assert first == lookup.sample_pairs(rows, 3, seed=1)
    assert len({(r.link.company, r.ticker) for r in first}) == 3


# --- Pesticide registrations (PPIS) ------------------------------------------------------


def _zip(*lines):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("f.txt", "\n".join(lines).encode("cp1252") + b"\n")
    return buf.getvalue()


def _reg(company, number):
    return f"{company:06d}{number:05d}"


def _product(reg, name, approved="19990604", cancelled="00000000", reason="  ", rup="F"):
    return f"{reg}123{approved}{cancelled}{reason}{name:<70}{rup}25N"


def _company(number, name, note=""):
    return f"{number:06d}{name:<60}{note:<60}{'':<167}"


def _chem(code, kind, name, display="N"):
    return f"{code}{kind:<20}{name:<270}{display}"


@pytest.fixture(scope="module")
def ppis(matcher):
    raw = {
        "company": _zip(
            _company(62719, "CORTEVA AGRISCIENCE, LLC"),
            _company(1706, "NALCO COMPANY, LLC", "A SUBSIDIARY OF ECOLAB, INC."),
            _company(8119, "MATSON, LLC"),
            _company(100, "SYNGENTA CROP PROTECTION, LLC"),
            # EPA has records split by a stray control character; they must not break parsing.
            _company(9, "HE\x0bZE CHEMICAL"),
        ),
        "product": _zip(
            _product(_reg(62719, 72), "DURSBAN 50W", "19850101", "20240605", "02"),
            _product(_reg(62719, 324), "GLYPRO"),
            _product(_reg(1706, 5), "SLIME KILLER"),
            _product(_reg(8119, 1), "WEED STOP"),
            _product(_reg(100, 497), "AATREX 4L", rup="T"),
        ),
        "formula": _zip(*(f"{r}{c}0100000" for r, c in [
            (_reg(62719, 72), "059101"), (_reg(62719, 324), "103601"),
            (_reg(1706, 5), "069105"), (_reg(8119, 1), "030001"), (_reg(100, 497), "080803"),
        ])),
        "chemname": _zip(
            _chem("059101", "ISO", "Chlorpyrifos", "Y"),
            _chem("103601", "ISO", "Glyphosate-isopropylammonium"),
            _chem("103601", "Other Common", "Glyphosate, isopropylamine salt", "Y"),
            _chem("103601", "Trade", "Roundup"),
            _chem("069105", "Other Common", "Quat", "Y"),
            _chem("030001", "Other Common", "2,4-D", "Y"),
            _chem("080803", "ANSI", "Atrazine", "Y"),
            _chem("080803", "Other Systematic", "2,4-D something systematic"),
        ),
        "chemcas": _zip("0591010002921882", "0808030001912249"),
        "typename": _zip("39HERBICIDE TERRESTRIAL", "43INSECTICIDE", "41SLIMACIDE"),
        "prodtype": _zip(_reg(62719, 72) + "43", _reg(62719, 324) + "39", _reg(1706, 5) + "41",
                         _reg(8119, 1) + "39", _reg(100, 497) + "39"),
        "ctreason": _zip("02Company Request"),
        "prodxfer": _zip(
            _reg(100, 9) + _reg(62719, 324) + "1120010101",
            _reg(62719, 8) + _reg(62719, 324) + "1120200101",  # renumbered, same company
        ),
    }
    data = pesticides.parse(raw)
    return pesticides.Pesticides(pesticides.resolve(data.registrations, matcher),
                                 data.ingredients)


def _found(ppis, term, **kw):
    kind, regs = pesticides.search(ppis, term, **kw)
    return kind, {r.reg_no for r in regs}


def test_ppis_status_dates_and_transfer(ppis):
    by_no = {r.reg_no: r for r in ppis.registrations}
    old = by_no["62719-72"]
    assert (old.status, old.approved, old.cancelled, old.reason) == (
        "cancelled", "1985-01-01", "2024-06-05", "Company Request")
    live = by_no["62719-324"]
    assert (live.status, live.cancelled, live.reason) == ("registered", "", "")
    assert (live.transferred, live.transferred_from) == (
        "2001-01-01", "SYNGENTA CROP PROTECTION, LLC")
    assert by_no["100-497"].restricted and not live.restricted
    assert ppis.ingredients["059101"].cas == ("2921-88-2",)


def test_registrant_tickers(ppis):
    got = {r.registrant: (r.ticker, r.tier) for r in ppis.registrations}
    assert got["CORTEVA AGRISCIENCE, LLC"] == ("CTVA", "alias")
    assert got["NALCO COMPANY, LLC"] == ("ECL", "alt")  # parent named on the second line
    assert got["MATSON, LLC"][0] == ""  # not the shipping line
    assert got["SYNGENTA CROP PROTECTION, LLC"] == ("", "not listed: no U.S. exchange listing")


@pytest.mark.parametrize("term, kind, expected", [
    ("pesticides", "all", {"62719-324", "8119-1", "100-497"}),  # slime killer left out
    ("Herbicides", "type", {"62719-324", "8119-1", "100-497"}),
    ("glyphosate", "ingredient", {"62719-324"}),
    ("Roundup", "ingredient", {"62719-324"}),
    ("glyphosates", "ingredient", {"62719-324"}),
    ("1912-24-9", "ingredient", {"100-497"}),
    ("2,4-D", "ingredient", {"8119-1"}),  # systematic chemistry names are ignored
    ("chlorpyrifos", "ingredient", set()),  # known, but only cancelled products
    ("unobtainium", "none", set()),
    ("", "none", set()),
])
def test_search(ppis, term, kind, expected):
    assert _found(ppis, term) == (kind, expected)


def test_search_can_include_cancelled(ppis):
    assert _found(ppis, "chlorpyrifos", include_cancelled=True)[1] == {"62719-72"}


def test_pesticide_files_round_trip(ppis, tmp_path):
    pesticides.write(ppis, tmp_path)
    assert pesticides.read(tmp_path) == ppis


def test_former_names_are_flagged_as_current_only(ppis, tmp_path, capsys):
    pesticides.write(ppis, tmp_path)
    lookup.main(["--data", str(tmp_path), "pesticide", "--company", "DowDuPont"])
    out = capsys.readouterr().out
    assert "not safe for backtests" in out
    assert "CTVA | Corteva, Inc. since 2019-06-01 | 1 registered" in out
    assert [s.ticker for s in SUCCESSORS["monsanto"]] == [""]  # Bayer: no U.S. exchange listing


# --- Namesakes and the whole pipeline ----------------------------------------------------


@pytest.fixture(scope="module")
def namesakes():
    return TickerMatcher(parse_listings("Symbol|Security Name\n", """ACT Symbol|Security Name
FBNC|First Bancorp - Common Stock
FBP|First BanCorp. New Common Stock
GHC|Graham Holdings Company Common Stock
GHM|Graham Corporation Common Stock
TTEK|Tetra Tech, Inc. - Common Stock
TTI|Tetra Technologies, Inc. Common Stock
UA|Under Armour, Inc. Class C Common Stock
UAA|Under Armour, Inc. Class A Common Stock
"""))


@pytest.mark.parametrize("name, ticker", [
    ("FIRST BANCORP", None),  # two listed companies with one name
    ("GRAHAM CORP", "GHM"), ("GRAHAM HOLDINGS CO", "GHC"), ("GRAHAM", None),
    ("TETRA TECH INC", "TTEK"), ("TETRA TECHNOLOGIES INC", "TTI"), ("TETRA TECH", None),
    ("UNDER ARMOUR INC", "UA"),  # share classes are still one company
])
def test_names_shared_by_two_companies_are_not_guessed(namesakes, name, ticker):
    m = namesakes.match(name)
    assert (m and m.ticker) == ticker


@pytest.mark.parametrize("one, other, same", [
    (("UA", "Under Armour, Inc. Class C Common Stock"),
     ("UAA", "Under Armour, Inc. Class A Common Stock"), True),  # one symbol extends the other
    (("LBRDA", "Liberty Broadband Corporation - Class A Common Stock"),
     ("LBRDK", "Liberty Broadband Corporation - Class C Common Stock"), True),  # last letter only
    (("FBNC", "First Bancorp - Common Stock"),
     ("FBP", "First BanCorp. New Common Stock"), False),  # same name, unrelated symbols
    (("ABCD", "Acme Inc. Common Stock"), ("ABXY", "Acme Inc. Common Stock"), False),
    (("GH", "Graham Holdings Company Common Stock"),
     ("GHM", "Graham Corporation Common Stock"), False),  # related symbols, different names
    (("GHC", "Graham Holdings Company Common Stock"),
     ("GHM", "Graham Corporation Common Stock"), False),
])
def test_share_classes_need_both_the_name_and_the_symbol(one, other, same):
    a, b = Listing(*one, "N"), Listing(*other, "N")
    assert _same_company(a, b) is same and _same_company(b, a) is same


@pytest.mark.parametrize("substance, tagged", [
    ("Barium compounds (except for barium sulfate (CAS No. 7727-43-7))", False),
    ("Barium And Barium Compounds", False),
    ("Sulfuric acid, barium salt (1:1)", True),
    ("Barite", True),
])
def test_barite_is_barium_sulfate_only(substance, tagged):
    assert ("barite" in sources.minerals_in(substance)) is tagged


def test_phosphate_means_the_rock_not_organic_esters():
    assert sources.minerals_in("Phosphate") == sources.minerals_in("Phosphate Rock") == {
        "phosphate"}
    assert sources.minerals_in("Tris(1,3-dichloro-2-propyl) phosphate") == set()


def test_build_then_query_offline(tmp_path, capsys):
    """Raw files in, answers out. ``fetch`` must keep files that are already there."""
    raw = lookup._raw_files(tmp_path / "raw")
    pest = {
        "company": _zip(_company(62719, "CORTEVA AGRISCIENCE, LLC")),
        "product": _zip(_product(_reg(62719, 324), "GLYPRO")),
        "formula": _zip(_reg(62719, 324) + "1036010100000"),
        "chemname": _zip(_chem("103601", "ISO", "Glyphosate", "Y")),
        "chemcas": _zip("1036010038641940"),
        "typename": _zip("39HERBICIDE TERRESTRIAL"),
        "prodtype": _zip(_reg(62719, 324) + "39"),
        "ctreason": _zip("02Company Request"),
        "prodxfer": _zip(),
    }
    payloads = {"tri": _tri(), "cdr": _cdr(), "usgs": _usgs(), "nasdaq": NASDAQ.encode(),
                "other": OTHER.encode(), **{f"ppis/{k}": v for k, v in pest.items()}}
    assert set(payloads) == set(raw)
    for name, path in raw.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payloads[name])

    def run(*args):
        lookup.main(["--data", str(tmp_path), *args])
        return capsys.readouterr().out

    assert run("fetch").count("have") == len(raw)  # the socket block would catch a download
    assert "1 registrations" in run("build")
    rows = lookup.read_csv(tmp_path / "links.csv")
    assert {r.link.source for r in rows} == {"tri", "cdr", "usgs"}
    ticker = next(r.ticker for r in rows if r.ticker)
    assert ticker in run("find", "--ticker", ticker)
    assert "'matched': 1" in run("coverage")
    assert "CTVA" in run("sample", "--pesticide", "--n", "1")
    assert ticker in run("sample", "--n", "99")
    assert "CTVA | CORTEVA" in run("pesticide", "--substance", "herbicides")


# --- Lines where a later change could give a wrong ticker unnoticed ----------------------


def test_each_listing_filter_works_alone_and_only_skips_its_own_row():
    """Names avoid words like "ETF", so only the flag can exclude them."""
    listings = parse_listings("Symbol|Security Name\n", """ACT Symbol|Security Name|ETF|Test Issue
FLAG|Acme Lithium Miners Common Stock|Y|N
TEST|Acme Example Common Stock|N|Y
SPACU|Acme Acquisition Corp. Units|N|N
PART|Acme Pipeline LP Common Units|N|N
KEEP|Acme Mining Inc. Common Stock|N|N
""")
    assert [x.symbol for x in listings] == ["PART", "KEEP"]


@pytest.mark.parametrize("name, ticker", [
    ("ACME LITHIUM NORTH AMERICA INC", "ACL"),  # several region words, then a legal form
    ("ACME LITHIUM HOLDINGS USA", "ACL"),  # legal word before the region
    ("ACME LITHIUM EUROPE", None),  # Europe isn't on the U.S.-arm list
    ("ACME", None),  # never shortened further
    ("CEMEX USA", "CX"),  # a one-word company name is enough
    ("STAR AMERICA INC", None),  # what is left is an everyday word
    ("AMERICA", None),
])
def test_region_words_are_dropped_only_from_the_end(name, ticker):
    m = TickerMatcher([Listing("ACL", "Acme Lithium Inc. Common Stock", "N"),
                       Listing("CX", "Cemex, S.A.B. de C.V. Sponsored ADR", "N"),
                       Listing("STR", "Star Corporation Common Stock", "N")]).match(name)
    assert (m and (m.ticker, m.tier)) == (ticker and (ticker, "regional"))


def test_link_decisions_and_reasons(matcher):
    def link(company, alt=""):
        return sources.Link("tri", 2025, "Lead", "7439-92-1", "reports", "", "parent", company,
                            alt, "S", "1", "TX")

    rows = lookup.resolve([
        link("ALBEMARLE CORP", "SHELL PLC"),  # the main company wins
        link("UNKNOWN WIDGETS LLC", "SHELL PLC"),
        link("CARGILL INC", "SHELL PLC"),  # known to be private: the other parent is ignored
        link("UNKNOWN WIDGETS LLC"),
        link(""),
    ], matcher)
    assert [(r.ticker, r.tier) for r in rows] == [
        ("ALB", "exact"), ("SHEL", "alt"), ("", "not listed: private or cooperative"),
        ("", "unresolved"), ("", "withheld")]


def test_find_reads_a_mineral_as_a_tag_and_anything_else_as_text():
    def row(substance, cas):
        return lookup.Row(sources.Link("cdr", 2023, substance, cas, "import", "", "parent", "A",
                                       "", "S", "1", "TX"), "", "unresolved", "",
                          frozenset(sources.minerals_in(substance)))

    tin, tinopal = row("Tin", "7440-31-5"), row("Tinopal", "ABC-1")
    cerium, rare = row("Cerium oxide", "1306-38-3"), row("Rare earths", "")
    rows = [tin, tinopal, cerium, rare]
    assert lookup.find(rows, substance="tin") == [tin]  # not every name containing "tin"
    assert lookup.find(rows, substance="rare earths") == [cerium, rare]
    assert lookup.find(rows, substance="tinop") == [tinopal]
    assert lookup.find(rows, substance="abc-1") == [tinopal]  # CAS match ignores case
    assert lookup.find(rows) == rows
