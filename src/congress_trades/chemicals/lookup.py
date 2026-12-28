"""Build and query the company <-> chemical/mineral table.

Standalone on purpose (``cli.py`` and ``store.py`` are untouched); everything lives in flat files
under ``data/chemicals/``:

    python -m congress_trades.chemicals.lookup fetch
    python -m congress_trades.chemicals.lookup build
    python -m congress_trades.chemicals.lookup find --substance lithium
    python -m congress_trades.chemicals.lookup find --ticker ALB
    python -m congress_trades.chemicals.lookup pesticide --substance paraquat
    python -m congress_trades.chemicals.lookup pesticide --company Monsanto
    python -m congress_trades.chemicals.lookup coverage
    python -m congress_trades.chemicals.lookup sample --n 30 --seed 20261224
"""

from __future__ import annotations

import argparse
import csv
import random
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass, fields
from functools import partial
from pathlib import Path

from .. import http
from ..market.tickers import NASDAQ_URL, OTHER_URL
from . import pesticides, sources
from .match import TickerMatcher, parse_listings
from .parents import SUCCESSORS
from .sources import CRITICAL_MINERALS, Link, minerals_in

DATA = Path("data/chemicals")
TRI_YEAR = 2025


@dataclass(frozen=True)
class Row:
    """A ``Link`` plus the ticker decision."""

    link: Link
    ticker: str
    tier: str  # match tier, or "withheld" / "not listed: ..." / "unresolved"
    listing: str
    minerals: frozenset[str]


def resolve(links: Iterable[Link], matcher: TickerMatcher) -> list[Row]:
    rows = []
    for link in links:
        m = matcher.resolve(link.company, link.alt_company)
        if m:
            ticker, tier, listing = m.ticker, m.tier, m.listing
        else:
            why = matcher.why_unlisted(link.company)
            tier = "withheld" if not link.company else f"not listed: {why}" if why else "unresolved"
            ticker = listing = ""
        rows.append(Row(link, ticker, tier, listing, frozenset(minerals_in(link.substance))))
    return rows


def find(rows: Iterable[Row], *, substance: str = "", ticker: str = "", company: str = "",
         ) -> list[Row]:
    """Filter by substance (critical mineral, name fragment or CAS number), ticker or company."""
    sub, tick, comp = substance.lower().strip(), ticker.upper().strip(), company.lower().strip()
    is_mineral = sub in CRITICAL_MINERALS or sub == "rare earths"
    out = []
    for r in rows:
        if sub and not (
            sub in r.minerals if is_mineral
            else sub in r.link.substance.lower() or sub == r.link.cas.lower()
        ):
            continue
        if tick and r.ticker != tick:
            continue
        if comp and comp not in f"{r.link.company} {r.link.alt_company}".lower():
            continue
        out.append(r)
    return out


def coverage(rows: Iterable[Row]) -> dict[str, dict[str, int]]:
    """Per source: rows, facilities, companies and how the ticker decision came out."""
    groups: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        groups[r.link.source].append(r)
    out = {}
    for source, rs in groups.items():
        named = [r for r in rs if r.link.company]
        out[source] = {
            "rows": len(rs),
            "rows_matched": sum(bool(r.ticker) for r in rs),
            "rows_not_listed": sum(r.tier.startswith("not listed") for r in rs),
            "rows_unresolved": sum(r.tier == "unresolved" for r in rs),
            "rows_withheld": sum(r.tier == "withheld" for r in rs),
            "facilities": len({r.link.facility_id for r in rs if r.link.facility_id}),
            "facilities_matched": len(
                {r.link.facility_id for r in rs if r.link.facility_id and r.ticker}
            ),
            "companies": len({r.link.company for r in named}),
            "companies_matched": len({r.link.company for r in named if r.ticker}),
            "tickers": len({r.ticker for r in rs if r.ticker}),
            "substances": len({r.link.substance for r in rs}),
        }
    return out


def mineral_coverage(rows: Iterable[Row]) -> dict[str, dict[str, set[str]]]:
    """Critical mineral -> source -> tickers. An empty set means rows but no listed company.

    "rare earths" pools the 16 elements with USGS rows, which don't name the element.
    """
    out: dict[str, dict[str, set[str]]] = {m: {} for m in ["rare earths", *CRITICAL_MINERALS]}
    for r in rows:
        for m in r.minerals:
            tickers = out[m].setdefault(r.link.source, set())
            if r.ticker:
                tickers.add(r.ticker)
    return out


def sample_pairs(rows: Iterable[Row], n: int, seed: int) -> list[Row]:
    """``n`` distinct (reported company, ticker) pairs, uniformly at random, for hand checking."""
    pairs: dict[tuple[str, str, str], list[Row]] = defaultdict(list)
    for r in rows:
        if r.ticker:
            alt = r.link.alt_company if r.tier == "alt" else ""
            pairs[(r.link.company, alt, r.ticker)].append(r)
    rng = random.Random(seed)
    return [rng.choice(pairs[k]) for k in rng.sample(sorted(pairs), min(n, len(pairs)))]


# --- Files and command line --------------------------------------------------------------

_LINK_COLS = [f.name for f in fields(Link)]
_COLS = ["ticker", "tier", *_LINK_COLS, "listing", "minerals"]


def write_csv(rows: Iterable[Row], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, _COLS)
        w.writeheader()
        for r in rows:
            w.writerow({**asdict(r.link), "ticker": r.ticker, "tier": r.tier,
                        "listing": r.listing, "minerals": ";".join(sorted(r.minerals))})


def read_csv(path: Path) -> list[Row]:
    rows = []
    with path.open(newline="", encoding="utf-8") as fh:
        for d in csv.DictReader(fh):
            link = {c: d[c] for c in _LINK_COLS}
            link["year"] = int(d["year"])
            link["share"] = float(d["share"]) if d["share"] else None
            minerals = frozenset(m for m in d["minerals"].split(";") if m)
            rows.append(Row(Link(**link), d["ticker"], d["tier"], d["listing"], minerals))
    return rows


def _raw_files(raw: Path) -> dict[str, Path]:
    return {
        "tri": raw / "tri" / f"tri_{TRI_YEAR}_us.csv",
        "cdr": raw / "cdr" / "cdr2024.zip",
        "usgs": raw / "usgs" / "facilities.xlsx",
        "nasdaq": raw / "listings" / "nasdaqlisted.txt",
        "other": raw / "listings" / "otherlisted.txt",
        **{f"ppis/{n}": raw / "ppis" / f"{n}.zip" for n in pesticides.FILES},
    }


def _fetch(raw: Path) -> None:
    getters = {
        "tri": lambda: sources.fetch_tri(TRI_YEAR),
        "cdr": sources.fetch_cdr,
        "usgs": sources.fetch_usgs,
        "nasdaq": lambda: http.get(NASDAQ_URL),
        "other": lambda: http.get(OTHER_URL),
        **{f"ppis/{n}": partial(pesticides.fetch, n) for n in pesticides.FILES},
    }
    for name, path in _raw_files(raw).items():
        if path.exists():
            print(f"{name}: have {path}")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = getters[name]()
        path.write_bytes(payload)
        print(f"{name}: {len(payload):,} bytes -> {path}")


def _build(raw: Path) -> tuple[list[Row], pesticides.Pesticides]:
    f = _raw_files(raw)
    matcher = TickerMatcher(parse_listings(f["nasdaq"].read_text(), f["other"].read_text()))
    if matcher.stale_aliases:
        print("aliases dropped (ticker no longer listed):", ", ".join(matcher.stale_aliases))
    links = [
        *sources.parse_tri(f["tri"].read_bytes()),
        *sources.parse_cdr(f["cdr"].read_bytes()),
        *sources.parse_usgs(f["usgs"].read_bytes()),
    ]
    ppis = pesticides.parse({n: f[f"ppis/{n}"].read_bytes() for n in pesticides.FILES})
    registrations = pesticides.resolve(ppis.registrations, matcher)
    return resolve(links, matcher), pesticides.Pesticides(registrations, ppis.ingredients)


def _print_pesticides(data: pesticides.Pesticides, regs: list[pesticides.Registration],
                      limit: int) -> None:
    """One line per registrant: how many products, which ingredients, when approved."""
    groups: dict[tuple[str, str, str], list[pesticides.Registration]] = defaultdict(list)
    for r in regs:
        groups[(r.ticker or "-", r.registrant, r.tier)].append(r)
    order = sorted(groups.items(), key=lambda kv: (kv[0][0] == "-", -len(kv[1]), kv[0]))
    for (ticker, registrant, tier), rs in order[:limit]:
        names = Counter(data.ingredients[c].name for r in rs for c in r.ingredients)
        top = ", ".join(n[:40] for n, _ in names.most_common(3))
        live = sum(r.status == "registered" for r in rs)
        dates = sorted(r.approved for r in rs if r.approved)
        print(f"{ticker} | {registrant or '(no name)'} | {tier} | {live} registered, "
              f"{len(rs) - live} cancelled | approved {dates[0] if dates else '?'} to "
              f"{dates[-1] if dates else '?'} | {top}")
    if len(groups) > limit:
        print(f"... {len(groups) - limit} more registrants (raise --limit)")
    listed = sum(bool(r.ticker) for r in regs)
    print(f"{len(regs):,} products, {listed:,} held by {len({r.ticker for r in regs if r.ticker})}"
          " listed companies. A registration is a license to sell, not proof of making or revenue.")


def _print_successors(data: pesticides.Pesticides, name: str) -> None:
    for old, successors in SUCCESSORS.items():
        if not name or old not in name.lower():
            continue
        print(f"{old!r} is a former name. CURRENT ownership only, not safe for backtests:")
        for s in successors:
            live = sum(r.status == "registered" and r.company_no in s.company_numbers
                       for r in data.registrations)
            numbers = ", ".join(map(str, s.company_numbers))
            print(f"  {s.ticker or 'no U.S. ticker'} | {s.company} since {s.since} | {live} "
                  f"registered under EPA company no. {numbers} | {s.note}")


def _print_find(rows: list[Row], limit: int) -> None:
    groups: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for r in rows:
        k = r.link
        groups[(r.ticker or "-", k.company or "(withheld)", k.source, k.role, k.status,
                k.substance[:60])].add(k.facility or "(withheld)")
    listed_first = sorted(groups.items(), key=lambda kv: (kv[0][0] == "-", kv[0]))
    for key, facilities in listed_first[:limit]:
        print(" | ".join(key), f"| {len(facilities)} site(s)")
    if len(groups) > limit:
        print(f"... {len(groups) - limit} more (raise --limit)")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m congress_trades.chemicals.lookup")
    ap.add_argument("--data", type=Path, default=DATA)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch", help="download the public files that are missing")
    sub.add_parser("build", help="parse, match tickers, write links.csv")
    p = sub.add_parser("find", help="query links.csv")
    p.add_argument("--substance", default="", help="critical mineral, name fragment or CAS number")
    p.add_argument("--ticker", default="")
    p.add_argument("--company", default="")
    p.add_argument("--limit", type=int, default=60)
    p = sub.add_parser("pesticide", help="query EPA pesticide registrations")
    p.add_argument("--substance", default="",
                   help='ingredient, trade name, CAS number, or a general word like "herbicides"')
    p.add_argument("--ticker", default="")
    p.add_argument("--company", default="", help="registrant, or a former name such as Monsanto")
    p.add_argument("--cancelled", action="store_true", help="include cancelled registrations")
    p.add_argument("--limit", type=int, default=40)
    sub.add_parser("coverage", help="match rates by source and critical mineral")
    p = sub.add_parser("sample", help="random matched pairs for hand checking")
    p.add_argument("--n", type=int, default=30)
    p.add_argument("--seed", type=int, default=20261224)
    p.add_argument("--pesticide", action="store_true", help="draw registrants instead")
    args = ap.parse_args(argv)

    table = args.data / "links.csv"
    if args.cmd == "fetch":
        _fetch(args.data / "raw")
        return
    if args.cmd == "build":
        rows, ppis = _build(args.data / "raw")
        write_csv(rows, table)
        pesticides.write(ppis, args.data)
        print(f"{len(rows):,} rows -> {table}")
        print(f"{len(ppis.registrations):,} registrations -> {args.data / 'pesticides.csv'}")
        return
    if args.cmd == "pesticide":
        if not (args.substance or args.ticker or args.company):
            ap.error("pesticide needs --substance, --ticker or --company")
        ppis = pesticides.read(args.data)
        _print_successors(ppis, args.company)
        kind, regs = pesticides.search(ppis, args.substance or "pesticides",
                                       include_cancelled=args.cancelled)
        if not args.substance:  # company or ticker alone: disinfectants count too
            regs = [r for r in ppis.registrations if args.cancelled or r.status == "registered"]
        elif kind == "type":
            print(f"{args.substance!r} read as a product type")
        regs = [r for r in regs if (not args.ticker or r.ticker == args.ticker.upper().strip())
                and args.company.lower().strip() in f"{r.registrant} {r.registrant_note}".lower()]
        _print_pesticides(ppis, regs, args.limit)
        return
    if args.cmd == "sample" and args.pesticide:
        ppis = pesticides.read(args.data)
        picks = pesticides.sample_registrants(ppis.registrations, args.n, args.seed)
        for i, (r, count) in enumerate(picks, 1):
            print(f"{i}\t{r.registrant}\t{r.registrant_note}\t{r.ticker}\t{r.tier}\t{count}\t"
                  f"{r.reg_no}\t{r.product}")
        return
    rows = read_csv(table)
    if args.cmd == "find":
        if not (args.substance or args.ticker or args.company):
            ap.error("find needs --substance, --ticker or --company")
        _print_find(find(rows, substance=args.substance, ticker=args.ticker,
                         company=args.company), args.limit)
    elif args.cmd == "coverage":
        for source, stats in coverage(rows).items():
            print(source, stats)
        print("ppis", pesticides.coverage(pesticides.read(args.data).registrations))
        print("tiers", Counter(r.tier for r in rows).most_common())
        for mineral, by_source in mineral_coverage(rows).items():
            print(mineral, {s: sorted(t) for s, t in by_source.items()})
    elif args.cmd == "sample":
        for i, r in enumerate(sample_pairs(rows, args.n, args.seed), 1):
            k = r.link
            print(f"{i}\t{k.source}\t{k.company}\t{k.alt_company}\t{r.ticker}\t{r.tier}\t"
                  f"{r.listing}\t{k.facility}, {k.state}\t{k.substance[:50]}")


if __name__ == "__main__":
    main()
