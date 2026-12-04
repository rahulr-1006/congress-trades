from datetime import date
from pathlib import Path

from congress_trades import http
from congress_trades.ingest.hearings import (
    build_hearing,
    html_to_text,
    list_packages,
    parse_committee,
    parse_mods,
    parse_presiding,
    parse_statements,
)

FIX = Path(__file__).parent / "fixtures"
TEXT = (FIX / "sample_hearing.txt").read_text()
MODS = (FIX / "sample_mods.xml").read_bytes()


def test_parse_committee_prefers_subcommittee_and_joins_wrapped_lines():
    assert parse_committee(TEXT) == "Subcommittee On Innovation, Data, And Commerce"


def test_parse_statements_attributes_speakers():
    sts = parse_statements("CHRG-test", TEXT)
    assert [s.speaker for s in sts] == ["Mr. Bilirakis", "Ms. Schakowsky", "Dr. Smith"]
    assert "Intel and Micron fast enough." in sts[0].text
    assert "\n" not in sts[0].text
    assert "Christopher Walker" in sts[1].text  # non-speaker line folds into previous turn
    assert sts[-1].text == "I appreciate the opportunity to testify."


def test_parse_mods():
    meta = parse_mods(MODS)
    assert meta["held_dates"] == ["2023-06-14"]
    assert meta["date_ingested"] == "2024-02-01"
    assert meta["committees"] == [("hsif00", "Energy and Commerce")]
    assert meta["chamber"] == "HOUSE" and meta["congress"] == "118"


def test_build_hearing_uses_held_and_published_dates():
    h = build_hearing("CHRG-x", parse_mods(MODS), TEXT)
    assert h.held_on == date(2023, 6, 14)
    assert h.published_on == date(2024, 2, 1)
    assert h.committee == "Energy and Commerce" and h.committee_id == "hsif00"


def test_build_hearing_falls_back_to_transcript_committee_and_issue_date():
    meta = {**parse_mods(MODS), "committees": [], "held_dates": [], "date_ingested": ""}
    h = build_hearing("CHRG-x", meta, TEXT)
    assert h.held_on == date(2023, 6, 20)
    assert h.published_on is None
    assert h.committee.startswith("Subcommittee On Innovation")


def test_parse_statements_keeps_of_state_disambiguation_in_the_label():
    text = ("    Mr. Johnson of Louisiana. I yield back.\n"
            "    Mr. Jackson of North Carolina [continuing]. Thank you.\n")
    assert [s.speaker for s in parse_statements("P", text)] == [
        "Mr. Johnson of Louisiana", "Mr. Jackson of North Carolina"]


def test_parse_presiding_handles_gpo_variants():
    def opening(tail):
        return ("    The committee met, pursuant to notice, at 10 a.m., in room \n"
                f"2118, Rayburn House Office Building, {tail}\n"
                "    Mr. Biggs. [Presiding.] The gentleman yields back.\n")

    assert parse_presiding(opening("Hon. Mike Rogers (chairman of the committee) presiding.")) \
        == "Mike Rogers"
    assert parse_presiding(opening("the Hon. Jim Jordan \n[Chair of the Committee] presiding.")) \
        == "Jim Jordan"
    assert parse_presiding(opening("Hon. Cathy McMorris Rodgers, chair of the committee, "
                                   "presiding.")) == "Cathy McMorris Rodgers"
    # Only a mid-hearing "[Presiding.]" marker: no opening chair to report.
    assert parse_presiding("    Mr. Biggs. [Presiding.] The gentleman yields back.\n") is None


def test_list_packages_dedupes_and_sorts(monkeypatch):
    sitemap = (b"<urlset>"
               b"<url><loc>https://www.govinfo.gov/app/details/CHRG-118shrg53000</loc></url>"
               b"<url><loc>https://www.govinfo.gov/app/details/CHRG-118hhrg52345</loc></url>"
               b"<url><loc>https://www.govinfo.gov/content/pkg/CHRG-118hhrg52345/pdf</loc></url>"
               b"</urlset>")
    monkeypatch.setattr(http, "get", lambda url, **kw: sitemap)
    assert list_packages(2023) == ["CHRG-118hhrg52345", "CHRG-118shrg53000"]


def test_html_to_text_strips_tags_and_unescapes():
    raw = b"<html><pre>    Mr. Smith. AT&amp;T &#8212; and Intel.</pre></html>"
    assert html_to_text(raw) == "    Mr. Smith. AT&T — and Intel."


def test_parse_statements_handles_gpo_turn_markers_and_two_word_names():
    text = (
        "    Senator Van Hollen. Thank you, Mr. Chairman.\n"
        "    Ms. DeGette. Let me interrupt.\n"
        "    Senator Van Hollen [continuing]. As I was saying, Pfizer.\n"
        "    Mr. Duncan [presiding]. The Chair recognizes Dr. Unruh Cohen.\n"
        "    The Chairman [continuing]. Back to you.\n"
        "    Dr. Unruh Cohen. Thank you.\n"
    )
    sts = parse_statements("CHRG-x", text)
    assert [s.speaker for s in sts] == [
        "Senator Van Hollen", "Ms. DeGette", "Senator Van Hollen", "Mr. Duncan",
        "The Chairman", "Dr. Unruh Cohen",
    ]
    assert sts[2].text == "As I was saying, Pfizer."
