"""Ways to a wrong ticker or a wrong listing of rows that mutation testing found unpinned."""

import pytest

from congress_trades.chemicals import lookup, pesticides, sources
from congress_trades.chemicals.match import TickerMatcher, parse_listings, tokens
from congress_trades.chemicals.parents import ALIASES
from congress_trades.market.tickers import Listing, common_words


def matcher(*listings):
    return TickerMatcher([Listing(s, n, "N") for s, n in listings])


@pytest.mark.parametrize("name, expected", [
    ("Acme S A", ("acme", "sa")),  # spaced letters are one suffix
    ("Acme SE AG", ("acme", "se", "ag")),  # two-letter words are not joined
    ("Big 5 L P", ("big", "5", "lp")),  # digits are not part of the suffix
    ("The", ("the",)),  # never emptied
])
def test_tokens_joins_only_trailing_single_letters(name, expected):
    assert tokens(name) == expected


def test_blank_lines_and_names_without_the_word_common():
    listings = parse_listings("Symbol|Security Name\n", "ACT Symbol|Security Name\n\n"
                              "AAA|Acme Plc Sponsored ADR\nBBB|Beta Corporation Ordinary Shares\n")
    assert [x.symbol for x in listings] == ["AAA", "BBB"]


def test_unrelated_symbols_that_share_a_prefix_are_two_companies():
    m = matcher(("F", "Zyvex Inc. Common Stock"), ("FOR", "Zyvex Corporation Common Stock"))
    assert m.match("Zyvex") is None


def test_abbreviation_that_fits_two_companies_is_not_guessed():
    m = matcher(("AB", "Acme Tech, Inc. Common Stock"),
                ("ABC", "Acme Technologies, Inc. Common Stock"))
    assert m.match("Acme Technology Inc") is None
    assert m.match("Acme Tech Inc").ticker == "AB"  # as written, it is one of them


def test_expanded_abbreviation_settles_what_the_bare_name_cannot():
    m = matcher(("AAA", "Acme Technologies Inc. Common Stock"),
                ("BBB", "Acme Technologies Ltd. Common Stock"))
    assert m.match("Acme Tech Inc").ticker == "AAA"


def test_a_listed_stopname_needs_its_legal_form():
    word = "patriot"
    assert word not in common_words()  # so only the stop list can refuse it
    m = matcher(("PAT", "Patriot Corporation Common Stock"))
    assert m.match(word) is None
    assert m.match("Patriot Corp").ticker == "PAT"


def test_aliases_to_missing_symbols_are_all_reported():
    assert matcher().stale_aliases == sorted(ALIASES)


def link(company="A", alt="", facility_id="1", substance="Lead"):
    return sources.Link("tri", 2025, substance, "1", "reports", "", "parent", company, alt,
                        "Site", facility_id, "TX")


def row(ticker="AA", tier="exact", minerals=(), **kw):
    return lookup.Row(link(**kw), ticker, tier, "", frozenset(minerals))


def test_rows_without_a_facility_id_are_not_counted_as_a_facility():
    stats = lookup.coverage([row(facility_id=""), row(facility_id="7")])["tri"]
    assert (stats["facilities"], stats["facilities_matched"]) == (1, 1)


def test_sample_counts_the_other_parent_only_when_it_decided_the_ticker():
    same = [row(alt="X"), row(alt="Y")]
    assert len(lookup.sample_pairs(same, 9, 0)) == 1
    by_alt = [row(alt="X", tier="alt"), row(alt="Y", tier="alt")]
    assert len(lookup.sample_pairs(by_alt, 9, 0)) == 2


def test_a_row_without_minerals_survives_the_file(tmp_path):
    lookup.write_csv([row()], tmp_path / "links.csv")
    [back] = lookup.read_csv(tmp_path / "links.csv")
    assert back.minerals == frozenset()
    lookup.mineral_coverage([back])


def test_find_command_applies_every_filter(tmp_path, capsys):
    lookup.write_csv([row("AA", company="Alpha", substance="Lead"),
                      row("BB", company="Beta", substance="Zinc", minerals=["zinc"])],
                     tmp_path / "links.csv")
    for flag, value in [("--substance", "zinc"), ("--ticker", "BB"), ("--company", "beta")]:
        lookup.main(["--data", str(tmp_path), "find", flag, value])
        out = capsys.readouterr().out
        assert "BB | Beta" in out and "Alpha" not in out, flag


def registration(no, registrant, ticker, status="registered", types=("HERBICIDE",), note=""):
    return pesticides.Registration(
        f"{no}-1", "P", registrant, note, status, "2000-01-01", "", "", False, types, (),
        ticker=ticker, tier="exact")


@pytest.fixture
def pesticide_files(tmp_path):
    pesticides.write(pesticides.Pesticides([
        registration(1, "ALPHA CO", "AA"),
        registration(2, "BETA CO", "BB"),
        registration(3, "BETA OLD", "BB", status="cancelled"),
        registration(4, "BETA SOAP", "BB", types=("DISINFECTANT",)),
    ], {}), tmp_path)

    def run(capsys, *args):
        lookup.main(["--data", str(tmp_path), "pesticide", *args])
        return capsys.readouterr().out
    return run


def test_ticker_filter_shows_only_that_company(pesticide_files, capsys):
    out = pesticide_files(capsys, "--ticker", "bb")
    # A ticker alone includes disinfectants and leaves cancelled products out.
    assert "BETA CO" in out and "BETA SOAP" in out
    assert "ALPHA" not in out and "BETA OLD" not in out
    assert "BETA OLD" in pesticide_files(capsys, "--ticker", "BB", "--cancelled")


def test_former_names_are_listed_only_for_the_name_asked(pesticide_files, capsys):
    out = pesticide_files(capsys, "--company", "Monsanto")
    assert out.count("is a former name") == 1 and "'monsanto'" in out
    assert "is a former name" not in pesticide_files(capsys, "--ticker", "AA")
