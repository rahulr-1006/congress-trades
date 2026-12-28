"""Listing evidence from several sources -> companies and listings (design: "When two sources
disagree about a listing")."""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from ..chemicals.match import _company_part, _same_company, normalize
from ..market.tickers import Listing

RANK = {"sec": 0, "symbol_file": 1, "stored_list": 2, "house_filing": 3}


def name_key(name: str) -> str:
    """Equal keys mean the same company. "" when nothing is left to compare."""
    return "".join(normalize(_company_part(name)))


def clean_asset(asset: str) -> str:
    return re.sub(r"\s*\([^)]*\)\s*", " ", asset).strip()


@dataclass(frozen=True)
class Evidence:
    source: str
    symbol: str
    name: str
    exchange: str | None
    seen_on: str | None
    ref: str


@dataclass
class Group:
    """All evidence that one symbol belonged to one name."""

    symbol: str
    key: str
    items: list[Evidence] = field(default_factory=list)
    conflict: bool = False
    company_id: str | None = None

    @property
    def best(self) -> Evidence:
        return min(self.items, key=lambda e: (RANK[e.source], _negated(e.seen_on)))

    @property
    def first_seen(self) -> str | None:
        return min((e.seen_on for e in self.items if e.seen_on), default=None)

    @property
    def last_seen(self) -> str | None:
        return max((e.seen_on for e in self.items if e.seen_on), default=None)

    @property
    def certainty(self) -> str:
        if self.conflict:
            return "conflict"
        if any(e.source == "sec" for e in self.items):
            return "stated"
        return "single" if len(self.items) == 1 else "seen"


def _negated(day: str | None) -> int:
    return -int(day.replace("-", "")) if day else 0  # latest first


def read_decisions(path: Path) -> dict[tuple[str, str], str]:
    """Reviewed rows "symbol,name,same_as": on this symbol the two names are one company."""
    if not path.is_file():
        return {}
    with path.open(newline="", encoding="utf-8") as fh:
        return {(r["symbol"], name_key(r["name"])): name_key(r["same_as"])
                for r in csv.DictReader(fh)}


def group_evidence(evidence: list[Evidence],
                   decisions: dict[tuple[str, str], str]) -> list[Group]:
    groups: dict[tuple[str, str], Group] = {}
    for e in evidence:
        key = name_key(e.name)
        key = decisions.get((e.symbol, key), key)
        groups.setdefault((e.symbol, key), Group(e.symbol, key)).items.append(e)
    by_symbol: dict[str, list[Group]] = defaultdict(list)
    for g in groups.values():
        by_symbol[g.symbol].append(g)
    for same in by_symbol.values():
        for i, a in enumerate(same):
            for b in same[i + 1:]:
                _settle(a, b)
    return list(groups.values())


def _settle(a: Group, b: Group) -> None:
    """Two names on one symbol. Periods that don't overlap are a reused symbol."""
    if a.first_seen and b.first_seen and (a.last_seen < b.first_seen
                                          or b.last_seen < a.first_seen):
        return
    filing_only = [all(e.source == "house_filing" for e in g.items) for g in (a, b)]
    if filing_only[0] != filing_only[1]:
        (a if filing_only[0] else b).conflict = True  # the better source wins
    else:
        a.conflict = b.conflict = True


class CompanyIds:
    """IDs assigned once and kept in a committed file; a build only appends."""

    def __init__(self, path: Path):
        self.path = path
        self.ids: dict[tuple[str, str], str] = {}
        if path.is_file():
            with path.open(newline="", encoding="utf-8") as fh:
                self.ids = {(r["symbol"], r["name_key"]): r["company_id"]
                            for r in csv.DictReader(fh)}

    def assign(self, groups: list[Group]) -> dict[str, str]:
        """Set ``company_id`` on every settled group. Returns company ID -> display name.

        One name on related symbols (GOOG, GOOGL) is one company. The same name on unrelated
        symbols (two different "First Bancorp") stays two.
        """
        by_key: dict[str, list[Group]] = defaultdict(list)
        for g in sorted(groups, key=lambda g: (len(g.symbol), g.symbol)):
            if not g.conflict and g.key:
                by_key[g.key].append(g)
        names: dict[str, str] = {}
        top = max((int(i[1:]) for i in self.ids.values()), default=0)
        for key, same in sorted(by_key.items()):
            clusters: list[list[Group]] = []
            for g in same:
                for c in clusters:
                    if _same_company(_listing(c[0]), _listing(g)):
                        c.append(g)
                        break
                else:
                    clusters.append([g])
            for cluster in clusters:
                known = sorted(self.ids[g.symbol, key] for g in cluster
                               if (g.symbol, key) in self.ids)
                if known:
                    cid = known[0]
                else:
                    top += 1
                    cid = f"C{top:06d}"
                for g in cluster:
                    g.company_id = self.ids.setdefault((g.symbol, key), cid)
                    names.setdefault(g.company_id, _company_part(g.best.name).strip())
        return names

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(["company_id", "symbol", "name_key"])
            w.writerows(sorted((c, s, k) for (s, k), c in self.ids.items()))


def _listing(g: Group) -> Listing:
    return Listing(g.symbol, g.best.name, "")
