import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

from congress_trades.ingest.hearings import parse_mods, parse_statements
from congress_trades.ingest.people import (
    PRESIDING,
    Participant,
    parse_participants,
    parse_witness,
    resolve_speakers,
    speaker_state,
    speaker_surname,
    with_presiding,
)
from congress_trades.models import Hearing, Statement
from congress_trades.store import Store

FIX = Path(__file__).parent / "fixtures"


def member(name, state="CA"):
    return Participant(name, "member", "X000001", "D", state, "H")


def witness(name):
    return Participant(name, "witness")


def test_parse_witness_family_name_first_with_rank_and_credentials():
    w = parse_witness("Harris, ADM Harry B., Jr., USN (Ret.), Former Commander, "
                      "U.S. Indo-Pacific Command")
    assert w == Participant("Harry B. Harris", "witness",
                            description="Former Commander, U.S. Indo-Pacific Command")


def test_parse_witness_given_name_first():
    assert parse_witness("Debra Patt, M.D., PH.D., M.B.A., Oncologist, Texas Oncology") == \
        Participant("Debra Patt", "witness", description="Oncologist, Texas Oncology")
    assert parse_witness("Hon. Judge Ricardo Samaniego, County Judge, El Paso, Texas").name == \
        "Ricardo Samaniego"
    assert parse_witness("Ryan Oftebro, PharmD, FACA, CEO, Kelley-Ross Pharmacy Group") \
        .description == "CEO, Kelley-Ross Pharmacy Group"


def test_parse_participants_from_mods():
    people = parse_participants(ET.fromstring((FIX / "sample_mods.xml").read_bytes()))
    assert people[0] == Participant("Gus M. Bilirakis", "member", "B001257", "R", "FL", "H")
    assert [p.name for p in people if p.role == "witness"] == ["Jane Q. Smith",
                                                              "Christopher Walker"]
    assert people[-1].description == "Chief Executive Officer, Micron Technology, Inc."


def test_member_without_authority_name_uses_display_name():
    mods = ET.fromstring(
        '<mods xmlns="http://www.loc.gov/mods/v3"><extension>'
        '<congMember bioGuideId="C001047" party="R" state="WV" chamber="S">'
        '<name type="parsed">SHELLEY MOORE CAPITO of West</name></congMember>'
        '</extension></mods>')
    [p] = parse_participants(mods)
    assert p.name == "Shelley Moore Capito"
    assert resolve_speakers(["Senator Capito"], [p]) == {"Senator Capito": p}


def test_speaker_surname():
    assert speaker_surname("Senator Van Hollen") == ("van", "hollen")
    assert speaker_surname("Mr. O'Brien") == ("o'brien",)
    assert speaker_surname("The Chairman") == ()


def test_resolve_handles_multiword_accents_and_suffixes():
    people = [member("Chris Van Hollen"), member("Nanette Diaz Barragán"),
              member("Frank Pallone, Jr."), witness("Ana Unruh Cohen")]
    got = resolve_speakers(["Senator Van Hollen", "Ms. Barragan", "Mr. Pallone",
                            "Dr. Unruh Cohen", "The Chairman", "Mr. Nobody"], people)
    assert {k: v.name for k, v in got.items()} == {
        "Senator Van Hollen": "Chris Van Hollen", "Ms. Barragan": "Nanette Diaz Barragán",
        "Mr. Pallone": "Frank Pallone, Jr.", "Dr. Unruh Cohen": "Ana Unruh Cohen",
    }


def test_resolve_leaves_ambiguous_surnames_unresolved():
    people = [member("Sylvia Garcia", "TX"), member("Robert Garcia", "CA")]
    assert resolve_speakers(["Mr. Garcia"], people) == {}


def test_state_label_disambiguates_shared_surnames():
    people = [member("Mike Johnson", "LA"), member("Hank Johnson", "GA")]
    assert speaker_state("Mr. Johnson of Georgia") == "GA"
    got = resolve_speakers(["Mr. Johnson of Georgia", "Mr. Johnson", "Mr. Johnson of Ohio"],
                           people)
    assert {k: v.name for k, v in got.items()} == {"Mr. Johnson of Georgia": "Hank Johnson"}


def test_the_chairman_is_the_presiding_member():
    people = with_presiding([member("Mike Rogers", "AL"), member("Adam Smith", "WA")],
                            "Mike Rogers")
    got = resolve_speakers(["The Chairman", "Mr. Rogers"], people)
    assert got["The Chairman"] is got["Mr. Rogers"]
    assert got["The Chairman"].bioguide_id == "X000001"  # the MODS record, not a stub


def test_presiding_member_missing_from_mods_roster_is_added():
    people = with_presiding([member("Frank Pallone, Jr.")], "H. Morgan Griffith")
    assert people[-1] == Participant("H. Morgan Griffith", "member", description=PRESIDING)
    got = resolve_speakers(["Mr. Griffith", "The Chair"], people)
    assert got["Mr. Griffith"] == got["The Chair"] == people[-1]
    assert with_presiding(people[:1], None) == people[:1]


def test_fixture_hearing_speakers_all_resolve():
    meta = parse_mods((FIX / "sample_mods.xml").read_bytes())
    text = (FIX / "sample_hearing.txt").read_text()
    got = resolve_speakers([s.speaker for s in parse_statements("P", text)],
                           meta["participants"])
    assert {k: (v.role, v.name) for k, v in got.items()} == {
        "Mr. Bilirakis": ("member", "Gus M. Bilirakis"),
        "Ms. Schakowsky": ("member", "Janice D. Schakowsky"),
        "Dr. Smith": ("witness", "Jane Q. Smith"),
    }


def test_store_participants_replace_and_missing_list():
    store = Store()
    for pid in ("A", "B"):
        store.save_hearing(Hearing(pid, "t", "c", "HOUSE", 118, date(2023, 1, 1)),
                           [Statement(pid, 0, "Mr. X", "x")], "raw")
    store.save_participants("A", [member("Old Name")])
    store.save_participants("A", [member("Gus M. Bilirakis"), witness("Jane Q. Smith")])
    assert store.participants("A") == [member("Gus M. Bilirakis"), witness("Jane Q. Smith")]
    assert store.hearings_without_participants() == ["B"]
