"""Who is in a hearing (members and witnesses, from MODS), and which speaker is which.

Transcripts name speakers only as "Mr. Bacon." or "Admiral Harris.". MODS lists the
committee members (with bioguide ID, party, state) and the witnesses (with title and
affiliation). Joining the two tells the signal layer *who* said something: a ranking member,
a CEO, or an agency head.
"""

from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass, replace

MODS_NS = {"m": "http://www.loc.gov/mods/v3"}

# Leading words in witness names that are honorifics or ranks, not given names.
_HONORIFICS = {
    "hon", "honorable", "the", "judge", "dr", "mr", "ms", "mrs", "adm", "admiral", "gen",
    "general", "lt", "col", "maj", "capt", "sgt", "rev", "prof", "sen", "rep", "ambassador",
}
# "Mr. Johnson of Louisiana": transcripts add the state when two members share a surname.
STATES = {
    "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR", "California": "CA",
    "Colorado": "CO", "Connecticut": "CT", "Delaware": "DE", "Florida": "FL", "Georgia": "GA",
    "Hawaii": "HI", "Idaho": "ID", "Illinois": "IL", "Indiana": "IN", "Iowa": "IA",
    "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA", "Maine": "ME", "Maryland": "MD",
    "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN", "Mississippi": "MS",
    "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV", "New Hampshire": "NH",
    "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY", "North Carolina": "NC",
    "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR", "Pennsylvania": "PA",
    "Rhode Island": "RI", "South Carolina": "SC", "South Dakota": "SD", "Tennessee": "TN",
    "Texas": "TX", "Utah": "UT", "Vermont": "VT", "Virginia": "VA", "Washington": "WA",
    "West Virginia": "WV", "Wisconsin": "WI", "Wyoming": "WY", "Guam": "GU", "Samoa": "AS",
}
CHAIR_LABELS = {"The Chairman", "The Chairwoman", "The Chair"}
PRESIDING = "presiding"  # Participant.description marking the member who opened the hearing

# Comma-separated chunks after a witness name that are credentials, not affiliation.
_CREDENTIAL = re.compile(
    r"^(?:jr|sr|ii|iii|iv|ph\.?d|m\.?d|j\.?d|m\.?b\.?a|m\.?p\.?h|pharmd|esq|cpa|cfa|faca|"
    r"rn|dds|usn|usa|usaf|usmc|uscg|ret)\.?(?: \(ret\.?\))?$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Participant:
    """A committee member or witness listed in a hearing's MODS record."""

    name: str  # given + family name, e.g. "Chris Van Hollen", "Harry B. Harris"
    role: str  # "member" or "witness"
    bioguide_id: str = ""
    party: str = ""
    state: str = ""
    chamber: str = ""
    description: str = ""  # witness title and affiliation as GPO lists it


def _fold(s: str) -> str:
    """Case- and accent-insensitive form: "Barragán" and "BARRAGAN" compare equal."""
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def _tokens(name: str) -> tuple[str, ...]:
    return tuple(t for t in re.split(r"[\s.]+", _fold(name)) if t)


def _family_tokens(name: str) -> tuple[str, ...]:
    """Name tokens without generational suffixes: "Frank Pallone, Jr." ends in "pallone"."""
    toks = _tokens(name.replace(",", " "))
    while len(toks) > 1 and toks[-1] in {"jr", "sr", "ii", "iii", "iv"}:
        toks = toks[:-1]
    return toks


def parse_witness(text: str) -> Participant:
    """Parse one MODS ``<witness>`` string.

    GPO uses two layouts: "Harris, ADM Harry B., Jr., USN (Ret.), Former Commander, ..."
    (family name first) and "Lou Tisler, Executive Director, ..." (given name first).
    """
    chunks = [c.strip() for c in " ".join(text.split()).split(",")]
    if len(chunks) > 1 and " " not in chunks[0]:
        name, rest = f"{chunks[1]} {chunks[0]}", chunks[2:]
    else:
        name, rest = chunks[0], chunks[1:]
    words = name.split()
    while len(words) > 1 and _fold(words[0]).rstrip(".") in _HONORIFICS:
        words = words[1:]
    while rest and _CREDENTIAL.match(rest[0]):
        rest = rest[1:]
    return Participant(name=" ".join(words), role="witness", description=", ".join(rest))


def parse_participants(root: ET.Element) -> list[Participant]:
    """Members and witnesses from a parsed MODS document."""
    out = []
    for m in root.iterfind(".//m:extension/m:congMember", MODS_NS):
        name = m.findtext("m:name[@type='authority-fnf']", "", MODS_NS).strip()
        if not name:
            # Some records only have GPO's display form: "SHELLEY MOORE CAPITO of West Virginia".
            parsed = m.findtext("m:name[@type='parsed']", "", MODS_NS)
            name = re.sub(r"\s+of\s+.*$", "", parsed.strip()).title()
        if name:
            out.append(Participant(
                name=name, role="member", bioguide_id=m.get("bioGuideId", ""),
                party=m.get("party", ""), state=m.get("state", ""), chamber=m.get("chamber", ""),
            ))
    for w in root.iterfind(".//m:extension/m:witness", MODS_NS):
        if w.text and w.text.strip():
            out.append(parse_witness(w.text))
    return out


def speaker_surname(speaker: str) -> tuple[str, ...]:
    """Family-name tokens of a transcript speaker label; empty when it names no one.

    "Senator Van Hollen" -> ("van", "hollen"); "Mr. Johnson of Georgia" -> ("johnson",);
    "The Chairman" -> ().
    """
    if speaker in CHAIR_LABELS or " " not in speaker:
        return ()
    return _tokens(speaker.split(" ", 1)[1].split(" of ")[0])


def speaker_state(speaker: str) -> str | None:
    """USPS code from a "Mr. Johnson of Georgia" label, else None."""
    _, sep, state = speaker.partition(" of ")
    return STATES.get(state) if sep else None


def with_presiding(participants: list[Participant], name: str | None) -> list[Participant]:
    """Mark the presiding member, adding them if MODS's partial roster left them out."""
    if not name:
        return participants
    want = _family_tokens(name)
    members = [p for p in participants if p.role == "member"]
    hits = ([p for p in members if _family_tokens(p.name) == want]
            or [p for p in members if _family_tokens(p.name)[-1:] == want[-1:]])
    if len(hits) == 1:
        return [replace(p, description=PRESIDING) if p is hits[0] else p for p in participants]
    return [*participants, Participant(name, "member", description=PRESIDING)]


def resolve_speakers(
    speakers: Iterable[str], participants: Iterable[Participant]
) -> dict[str, Participant]:
    """Map each speaker label to the one participant it can only mean.

    Surnames must match the end of the participant's name, and a "of <State>" label must
    match the member's state. "The Chairman" is the presiding member. Speakers with no
    match, or more than one (two members named Garcia), are left out: a wrong attribution
    is worse than none.
    """
    participants = list(participants)
    people = [(p, _family_tokens(p.name)) for p in participants]
    chair = [p for p in participants if p.description == PRESIDING]
    out = {}
    for speaker in set(speakers):
        if speaker in CHAIR_LABELS:
            if len(chair) == 1:
                out[speaker] = chair[0]
            continue
        surname, state = speaker_surname(speaker), speaker_state(speaker)
        if not surname:
            continue
        hits = [p for p, toks in people if toks[-len(surname):] == surname
                and (state is None or p.state == state)]
        if len(hits) == 1:
            out[speaker] = hits[0]
    return out
