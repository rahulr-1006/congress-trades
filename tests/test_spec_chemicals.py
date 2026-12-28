"""Independent checks of the chemical lookup.

Expected values come from real exchange-file rows, EPA's and USGS's own column layouts, public
facts about the companies, and hand arithmetic, not from this package's output.
"""

import csv
import io
import zipfile

import pytest

from congress_trades.chemicals import lookup, pesticides, sources
from congress_trades.chemicals.match import TickerMatcher, normalize, parse_listings, tokens
from congress_trades.market.tickers import Listing

# Real rows from the December 2026 Nasdaq Trader files.
REAL = [Listing(*x, "N") for x in [
    ("BNY", "The Bank of New York Mellon Corporation Common Stock"),
    ("NYT", "New York Times Company (The) Common Stock"),
    ("ASML", "ASML Holding N.V. - New York Registry Shares"),
    ("AEG", "Aegon Ltd. New York Registry Shares"),
    ("PHG", "Koninklijke Philips N.V. NY Registry Shares"),
    ("GFL", "GFL Environmental Inc. Subordinate voting shares, no par value"),
    ("CX", "Cemex, S.A.B. de C.V. Sponsored ADR"),
    ("IRM", "Iron Mountain Incorporated (Delaware)Common Stock REIT"),
    ("RIO", "Rio Tinto Plc Common Stock"),
    ("SHEL", "Shell PLC American Depositary Shares (each representing two (2))"),
    ("MRK", "Merck & Company, Inc. Common Stock (new)"),
    ("BALL", "Ball Corporation Common Stock")]]


@pytest.fixture(scope="module")
def real():
    return TickerMatcher(REAL)


@pytest.mark.parametrize("reported, symbol", [
    ("THE BANK OF NEW YORK MELLON CORP", "BNY"), ("NEW YORK TIMES CO", "NYT"),
    ("ASML HOLDING NV", "ASML"), ("AEGON LTD", "AEG"), ("KONINKLIJKE PHILIPS NV", "PHG"),
    ("GFL ENVIRONMENTAL INC", "GFL"), ("CEMEX SAB DE CV", "CX"), ("IRON MOUNTAIN INC", "IRM"),
    ("Merck & Co., Inc.", "MRK"), ("RIO TINTO NORTH AMERICA HOLDINGS INC", "RIO")])
def test_a_companys_own_name_finds_its_own_listing(real, reported, symbol):
    assert real.match(reported).ticker == symbol


@pytest.mark.parametrize("reported", [
    "BANK OF NORTH AMERICA",  # a bank that merged away in 1929
    "BANK OF THE US", "MERCK GMBH", "Merck KGaA", "Ball", "BALL AMERICA INC", "NEW YORK", "THE CO",
    "USA INC", "SHELLAC INC", "TINTO"])
def test_other_names_do_not(real, reported):
    assert real.match(reported) is None


def test_alternate_parent_is_used_only_when_the_company_is_unknown(real):
    pick = real.resolve("RIO TINTO PLC", "SHELL PLC")
    assert (pick.ticker, pick.tier) == ("RIO", "exact")
    assert real.resolve("", "SHELL PLC").ticker == "SHEL"
    assert real.resolve("UNKNOWN WIDGETS LLC", "OTHER WIDGETS LLC") is None
    assert real.resolve("UNKNOWN WIDGETS LLC") is None


@pytest.mark.parametrize("reported, symbol", [
    ("TARGET CORP", "TGT"), ("TARGET", None), ("TARGET LLC", None),  # an everyday word
    ("HP INC", "HPQ"), ("HP", None),  # two letters need the legal form as well
    ("PUBLIC STORAGE", "PSA"), ("PUBLIC STORAGE INC", None),  # an everyday phrase
    ("CRH AMERICAS INC", "CRH"), ("TARGET USA INC", None)])
def test_common_names_need_the_exact_legal_form(reported, symbol):
    found = TickerMatcher([
        Listing("TGT", "Target Corporation Common Stock", "N"),
        Listing("HPQ", "HP Inc. Common Stock", "N"),
        Listing("PSA", "Public Storage Common Stock", "N"),
        Listing("CRH", "CRH PLC Ordinary Shares", "N")]).match(reported)
    assert (found and found.ticker) == symbol


@pytest.mark.parametrize("reported, symbol", [
    # Two banks, in Michigan and Massachusetts, whose names differ only by "Corp."
    ("INDEPENDENT BANK CORP", None), ("Independent Bank Corporation", None),
    ("INDEPENDENT BANK", None),
    ("TETRA TECH INC", "TTEK"), ("TETRA TECHNOLOGIES INC", "TTI"), ("TETRA TECH", None),
    ("GRAHAM CORP", "GHM"), ("GRAHAM HOLDINGS CO", "GHC"), ("GRAHAM", None),
    ("UNDER ARMOUR INC", "UA")])
def test_namesakes_resolve_only_when_the_name_settles_it(reported, symbol):
    rows = [Listing(*x) for x in [
        ("IBCP", "Independent Bank Corporation - Common Stock", "Q"),
        ("INDB", "Independent Bank Corp. - Common Stock", "Q"),
        ("TTEK", "Tetra Tech, Inc. - Common Stock", "Q"),
        ("TTI", "Tetra Technologies, Inc. Common Stock", "N"),
        ("GHC", "Graham Holdings Company Common Stock", "N"),
        ("GHM", "Graham Corporation Common Stock", "N"),
        ("UAA", "Under Armour, Inc. Class A Common Stock", "N"),
        ("UA", "Under Armour, Inc. Class C Common Stock", "N")]]
    for order in (rows, rows[::-1]):
        found = TickerMatcher(order).match(reported)
        assert (found and found.ticker) == symbol


def test_shorter_symbol_wins_between_share_classes():
    rows = [Listing("ABC.B", "Acme Widgets Inc. Class B Common Stock", "N"),
            Listing("ABC", "Acme Widgets Inc. Class A Common Stock", "N")]
    for order in (rows, rows[::-1]):
        assert TickerMatcher(order).match("ACME WIDGETS INC").ticker == "ABC"


@pytest.mark.parametrize("name, expected", [
    ("Procter & Gamble Mfg. Co.", ("procter", "gamble", "manufacturing", "company")),
    ("Land O'Lakes, Inc.", ("land", "olakes", "incorporated")),
    ("B.A.S.F. Corp", ("basf", "corporation")),
    ("Smith (Texas) LP", ("smith", "lp")),
    ("The The Co", ("company",))])
def test_tokens(name, expected):
    assert tokens(name) == expected


def test_a_name_made_only_of_legal_words_keeps_its_last_one():
    assert normalize("Holdings Group Inc") == ("holdings",)


def test_listing_filters():
    head = "ACT Symbol|Security Name|Exchange|ETF|Test Issue\n"
    rows = ["A|Acme Partners LP Common Units|N|N|N", "B|Acme Acquisition Units|N|N|N",
            "C|Acme Test Common Stock|N|N|Y", "D|Acme Gold ETF|N|Y|N", "E|Acme Warrants|N|N|N",
            "F|Acme 5% Notes|N|N|N"]
    got = parse_listings("Symbol|Security Name\nQQ|Quill Corp. - Common Stock\n",
                         head + "\n".join(rows) + "\nFile Creation Time: 1\n")
    assert [(x.symbol, x.exchange) for x in got] == [("QQ", "Q"), ("A", "N")]


# --- Substances --------------------------------------------------------------------------


@pytest.mark.parametrize("substance, minerals", [
    # Metallurgical coal is coked; petroleum coke is a refinery product (CAS 64741-79-3).
    ("Coke (coal)", {"metallurgical coal"}), ("Coke (petroleum)", set()),
    ("Coke (petroleum), calcined", set()), ("Petroleum coke", set()),
    ("Bauxite", {"aluminum"}), ("Borax", {"boron"}), ("Zinc borate", {"boron", "zinc"}),
    ("Potassium chloride", {"potash"}), ("Calcium fluoride (CaF2)", {"fluorspar"}),
    ("Arsenic trioxide", {"arsenic"}), ("Chromite", {"chromium"}), ("Silicone", set()),
    ("Rare-earth oxides", {"rare earths"}), ("Gelatin", set()), ("Yttria", set())])
def test_minerals(substance, minerals):
    assert sources.minerals_in(substance) == minerals


def _csv(rows):
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode()


def test_tri_prefers_the_standard_parent_and_keeps_a_different_foreign_one():
    cols = ["YEAR", "TRIFD", "FACILITY NAME", "ST", "PARENT CO NAME", "STANDARD PARENT CO NAME",
            "STANDARD FOREIGN PARENT CO NAME", "CHEMICAL", "CAS#", "INDUSTRY SECTOR"]
    tail = ["Lead", "7439-92-1", "Chemicals"]
    a, b, c = sources.parse_tri(_csv([
        ["\ufeff1. YEAR", *(f"{i}. {x}" for i, x in enumerate(cols[1:], 2))],
        ["2025", "F1", "PLANT", "TX", "Acme (US)", "ACME CORP", "ACME PLC", *tail],
        ["2025", "F2", "PLANT", "TX", "Acme (US)", "NA", "NA", *tail],
        ["2025", "F3", "PLANT", "TX", "x", "ACME PLC", "ACME PLC", *tail]]))
    assert [(x.company, x.alt_company) for x in (a, b, c)] == [
        ("ACME CORP", "ACME PLC"), ("Acme (US)", ""), ("ACME PLC", "")]
    assert (a.year, a.facility, a.facility_id, a.state) == (2025, "PLANT", "F1", "TX")


def test_cdr_parent_levels_and_confidential_claims():
    cols = ["CHEMICAL NAME", "CHEMICAL ID", "STANDARDIZED PARENT COMPANY NAME",
            "DOMESTIC PARENT COMPANY NAME", "SITE NAME", "SITE STATE", "EPA FACILITY REGISTRY ID",
            "ACTIVITY"]
    names = [("ACME PLC", "Acme US"), ("N/A", "Acme US"), ("ACME", "ACME"), ("ACME PLC", "CBI")]
    rows = [["Zinc", "7440-66-6", a, b, "Site", "TX", "7", "Manufacture"] for a, b in names]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Read me.csv", b"x")
        zf.writestr("2024 CDR Manufacture-Import Information.csv", _csv([cols, *rows]))
    got = list(sources.parse_cdr(buf.getvalue()))
    assert [(x.company, x.alt_company) for x in got[:1] + got[2:]] == [
        ("ACME PLC", "Acme US"), ("ACME", ""), ("", "")]
    assert got[1].company == "Acme US"


# --- Pesticides --------------------------------------------------------------------------


def _registration(reg_no="1-1", types=(), ingredients=(), status="registered", **kw):
    return pesticides.Registration(reg_no, "P", kw.pop("registrant", "ACME"), "", status,
                                   "2001-01-01", "", "", False, tuple(types), tuple(ingredients),
                                   **kw)


@pytest.mark.parametrize("types, expected", [
    (("ALGICIDE",), True), (("ALGAECIDE",), True), (("DISINFECTANT", "SLIMACIDES"), True),
    (("ALGICIDE", "HERBICIDE AQUATIC"), False), (("FUNGICIDE",), False), ((), False)])
def test_antimicrobial_types(types, expected):
    """Pool algicides are not what a hearing on "pesticides" is about."""
    assert pesticides.is_antimicrobial(_registration(types=types)) is expected


@pytest.mark.parametrize("name, note, parent", [
    ("NALCO", "A SUBSIDIARY OF ECOLAB, INC.", "ECOLAB, INC"),
    ("X", "(DIV. OF THE DOW CHEMICAL COMPANY)", "DOW CHEMICAL COMPANY"),
    ("ACME, A DIVISION OF FMC CORP", "", "FMC CORP"),
    ("X, A UNIT OF FIRST CO", "A DIVISION OF SECOND CO", "SECOND CO"),  # the note comes first
    ("COMMUNITY OF X", "ATTN: REGULATORY", "")])
def test_stated_parent(name, note, parent):
    assert pesticides.stated_parent(name, note) == parent


@pytest.mark.parametrize("raw, cas", [
    ("0000050000", "50-00-0"),  # formaldehyde
    ("0007732185", "7732-18-5"),  # water
    ("0000000000", "")])
def test_cas_numbers(raw, cas):
    assert pesticides._cas(raw) == cas


@pytest.fixture
def small():
    regs = [_registration("1-1", ["RODENTICIDE"], ["A"]),
            _registration("1-2", ["INSECTICIDE"], ["B"], ticker="ZZ", tier="exact"),
            _registration("2-1", ["INSECTICIDE"], ["A", "B"], registrant="OTHER", ticker="ZZ",
                          tier="alias"),
            _registration("2-2", ["DISINFECTANT"], [], tier="not listed: x", registrant="OTHER"),
            _registration("2-3", ["INSECTICIDE"], ["A"], status="cancelled", tier="unresolved")]
    regs[0] = pesticides.Registration(**{**regs[0].__dict__, "tier": "unresolved"})
    names = {"A": pesticides.Ingredient("A", "Warfarin", (), ("81-81-2",)),
             "B": pesticides.Ingredient("B", "Permethrin", ("Ambush",), ())}
    return pesticides.Pesticides(regs, names)


@pytest.mark.parametrize("term, kind, found", [
    ("rat poison", "type", ["1-1"]), ("weed killers", "none", []),
    ("Crop  Protection", "all", ["1-1", "1-2", "2-1"]), ("81-81-2", "ingredient", ["1-1", "2-1"]),
    ("ambush", "ingredient", ["1-2", "2-1"]), ("perme", "none", [])])
def test_search_terms(small, term, kind, found):
    got, regs = pesticides.search(small, term)
    assert (got, [r.reg_no for r in regs]) == (kind, found)


def test_pesticide_coverage_counts_live_products_only(small):
    assert pesticides.coverage(small.registrations) == {
        "registered": 4, "matched": 2, "not_listed": 1, "unresolved": 1, "registrants": 2,
        "registrants_matched": 2, "tickers": 1, "no_ingredient": 1}


def test_sampled_registrants_are_live_matched_and_counted(small):
    extra = _registration("1-3", registrant="AC-ME", ticker="ZZ", tier="exact")  # same name
    dead = _registration("9-9", registrant="DEAD", ticker="ZZ", status="cancelled")
    for seed in range(5):
        picks = pesticides.sample_registrants([*small.registrations, extra, dead], 10, seed)
        assert sorted((r.reg_no[0], n) for r, n in picks) == [("1", 2), ("2", 1)]
    assert len(pesticides.sample_registrants(small.registrations, 1, 0)) == 1


def test_pesticide_command_prints_counts_dates_and_ingredients(small, tmp_path, capsys):
    pesticides.write(small, tmp_path)

    def run(*args):
        lookup.main(["--data", str(tmp_path), "pesticide", *args])
        return capsys.readouterr().out

    out = run("--ticker", "zz")
    assert "ZZ | OTHER | alias | 1 registered, 0 cancelled" in out
    assert "2001-01-01 to 2001-01-01" in out and "Permethrin" in out
    assert "2 products, 2 held by 1 listed companies" in out
    assert "1 registered, 1 cancelled" in run("--company", "acme", "--substance", "warfarin",
                                               "--cancelled")
    assert "more registrants" in run("--company", "", "--ticker", "zz", "--limit", "1")
    with pytest.raises(SystemExit):
        run()


def _zip(*lines):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("f.txt", "\r\n".join(lines).encode("cp1252"))
    return buf.getvalue()


def test_ppis_columns_when_every_field_is_full():
    """Neighbouring fields touch, so reading one column too many or too few shows."""
    name, note, product, chemical = "N" * 60, "O" * 60, "P" * 70, "C" * 270
    reg = "00001200034"
    data = pesticides.parse({
        "company": _zip(f"000012{name}{note}5 MAIN ST", f"000077{'OLD HOLDER':<60}{'':<60}X",
                        "HEADER LINE"),
        "product": _zip(f"{reg}99919990604202301020{'2'}{product}T25N"),
        "formula": _zip(f"{reg}0591010100000", f"{reg}0000990100000"),
        "chemname": _zip(f"059101{'ISO':<20}{'Earlier name':<270}N",
                         f"059101{'ISO':<20}{chemical}Y",
                         f"059101{'Trade':<20}{'Later name':<270}N",
                         f"059101{'CAS Index':<20}{'Index name':<270}N"),
        "chemcas": _zip("059101000292188299", "0591010000000000"),
        "typename": _zip("39HERBICIDE", "43INSECTICIDE"),
        "prodtype": _zip(f"{reg}4399", f"{reg}3999", f"{reg}77"),
        "ctreason": _zip("02Company Request"),
        "prodxfer": _zip(f"00007700001{reg}1120050607", f"00007700001{reg}1120010101")})
    [r] = data.registrations
    assert (r.reg_no, r.registrant, r.registrant_note, r.product) == ("12-34", name, note, product)
    assert (r.approved, r.cancelled, r.reason, r.restricted) == (
        "1999-06-04", "2023-01-02", "Company Request", True)
    assert (r.transferred, r.transferred_from) == ("2005-06-07", "OLD HOLDER")
    assert r.types == ("77", "HERBICIDE", "INSECTICIDE")  # an unknown code stays visible
    assert r.ingredients == ("000099", "059101") and r.company_no == 12
    assert data.ingredients["059101"] == pesticides.Ingredient(
        "059101", chemical, (chemical, "Earlier name", "Later name"), ("2921-88-2",))
    assert data.ingredients["000099"].name == "000099"  # no name on file


# --- USGS --------------------------------------------------------------------------------


def _xlsx(rows):
    """Cells as (reference, value); numbers are stored inline, text as shared strings."""
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    strings, body = [], ""
    for row in rows:
        body += "<row>"
        for ref, value in row:
            if isinstance(value, str):
                body += f'<c r="{ref}" t="s"><v>{len(strings)}</v></c>'
                strings.append(value)
            else:
                body += f'<c r="{ref}"/>' if value is None else f'<c r="{ref}"><v>{value}</v></c>'
        body += "</row>"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        items = "".join(f"<si><r><t>{s[:1]}</t></r><r><t>{s[1:]}</t></r></si>" for s in strings)
        zf.writestr("xl/sharedStrings.xml", f"<sst {ns}>{items}</sst>")
        zf.writestr("xl/worksheets/sheet1.xml",
                    f"<worksheet {ns}><sheetData>{body}</sheetData></worksheet>")
    return buf.getvalue()


def test_xlsx_column_letters_gaps_and_types():
    [first, empty] = sources.read_xlsx(_xlsx([
        [("A1", "a"), ("C1", 7), ("D1", None), ("Z1", "z"), ("AA1", "aa"), ("BA1", "ba")], []]))
    assert len(first) == 53 and empty == []  # BA is column 53
    assert {i: v for i, v in enumerate(first) if v} == {0: "a", 2: "7", 25: "z", 26: "aa",
                                                        52: "ba"}


def test_usgs_owners_shares_and_operator():
    owners = [c for i in range(1, 10) for c in (f"Equity Owner {i}", f"Share of Equity Owner {i}")]
    header = ["Published Year", "USGS Facility ID", "Facility Name", "Feature Type",
              "Level 2 (Commodity)", "Level 3 (Type)", "Facility Status",
              "First-Level Administrative Division name", "Major Operating Company", *owners]
    refs = [chr(65 + i) if i < 26 else "A" + chr(65 + i - 26) for i in range(len(header))]

    def row(commodity, operator, *pairs):
        cells = [2026, "U1", "Pit", "Mine", commodity, None, "Active", "Nevada", operator, *pairs]
        return list(zip(refs, cells, strict=False))

    links = list(sources.parse_usgs(_xlsx([
        list(zip(refs, header, strict=True)),
        row("Gold", "Beta", "Alpha", 61.5, "Beta", 38.5),  # the operator is already an owner
        row(None, "Beta", "Alpha", 100),  # no commodity
        row("Zinc", "Gamma", *[None] * 16, "Ninth", 5)])))
    assert [(x.substance, x.company, x.relation, x.share) for x in links] == [
        ("Gold", "Alpha", "owner", 61.5), ("Gold", "Beta", "owner", 38.5),
        ("Zinc", "Ninth", "owner", 5.0), ("Zinc", "Gamma", "operator", None)]
    assert links[0].role == "mine" and links[0].year == 2026


# --- Queries -----------------------------------------------------------------------------


def _row(source="tri", company="A", ticker="", tier="unresolved", facility="1", alt="",
         substance="Lead", cas="7439-92-1"):
    return lookup.Row(
        sources.Link(source, 2025, substance, cas, "reports", "", "parent", company, alt, "S",
                     facility, "TX"), ticker, tier, "", frozenset(sources.minerals_in(substance)))


def test_link_coverage_by_hand():
    rows = [_row(ticker="AA", tier="exact"), _row(facility="2"), _row(ticker="AA", tier="exact"),
            _row(company="B", tier="not listed: private"),
            _row(company="", facility="", tier="withheld", substance="Tin"), _row("cdr")]
    got = lookup.coverage(rows)
    assert set(got) == {"tri", "cdr"}
    assert got["tri"] == {
        "rows": 5, "rows_matched": 2, "rows_not_listed": 1, "rows_unresolved": 1,
        "rows_withheld": 1, "facilities": 2, "facilities_matched": 1, "companies": 2,
        "companies_matched": 1, "tickers": 1, "substances": 2}
    minerals = lookup.mineral_coverage(rows)
    assert minerals["lead"] == {"tri": {"AA"}, "cdr": set()} and minerals["tin"] == {"tri": set()}


def test_find_combines_filters():
    rows = [_row(ticker="AA"), _row(company="Beta", alt="Gamma Ltd", ticker="BB"),
            _row(substance="Tetraethyllead", cas="78-00-2", ticker="AA")]
    assert lookup.find(rows, substance="lead") == rows[:2]  # the mineral, by whole word
    assert lookup.find(rows, substance="ethyll") == rows[2:]  # otherwise a name fragment
    assert lookup.find(rows, substance="78-00") == []  # a CAS number has to be complete
    assert lookup.find(rows, ticker=" aa ", substance="lead") == rows[:1]
    assert lookup.find(rows, company="gamma") == rows[1:2]
