"""House filers -> bioguide ID, from the public congress-legislators list (CC0)."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from ..ingest.people import _family_tokens, _tokens


@dataclass(frozen=True)
class Member:
    bioguide_id: str
    name: str
    first_names: frozenset[str]
    family: tuple[str, ...]
    seats: tuple[tuple[str, int, str, str], ...]  # state, district, start, end


def load(folder: Path) -> list[Member]:
    out = []
    for name in ("legislators-current.json", "legislators-historical.json"):
        for x in json.loads((folder / name).read_text(encoding="utf-8")):
            n = x["name"]
            seats = tuple((t["state"], t.get("district", 0), t["start"], t["end"])
                          for t in x["terms"] if t["type"] == "rep" and t["end"] >= "2012")
            if seats:
                given = [n.get(k, "") for k in ("first", "middle", "nickname")]
                out.append(Member(
                    x["id"]["bioguide"], n.get("official_full") or f"{n['first']} {n['last']}",
                    frozenset(t for g in given for t in _tokens(g)), _family_tokens(n["last"]),
                    seats))
    return out


class Roster:
    def __init__(self, members: list[Member]):
        self.by_state: dict[str, list[Member]] = defaultdict(list)
        for m in members:
            for state in {s[0] for s in m.seats}:
                self.by_state[state].append(m)

    def match(self, first: str, last: str, state_district: str) -> tuple[Member | None, str]:
        """(member, match_rule). The surname must fit a House member from that state."""
        state, district = state_district[:2], int(state_district[2:] or 0)
        family = _family_tokens(last)
        hits = [m for m in self.by_state.get(state, ())
                if family and m.family[-len(family):] == family]
        for narrower in (
                lambda m: any(s[:2] == (state, district) for s in m.seats),
                lambda m: bool(m.first_names & set(_tokens(first)))):
            if len(hits) > 1:
                hits = [m for m in hits if narrower(m)] or hits
        if len(hits) == 1:
            return hits[0], "surname_state"
        return None, "several" if hits else "none"
