"""Build the joined dataset into a new file from a read-only copy of the database.

    python -m congress_trades.merged.build --db data/audit.db --out data/merged.db

Computes no returns. Every join is counted in ``join_log``.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..chemicals.match import parse_listings
from ..ingest.people import CHAIR_LABELS, Participant, _family_tokens, resolve_speakers
from ..market.tickers import Listing, MentionIndex, NameResolver, speaker_surnames
from ..quality.checks import _same_company as _similar_names
from . import checks, listings, members
from .schema import SCHEMA

BENCHMARK = "SPY"  # an ETF, so it is in no listing source
BENCHMARK_ID = "BENCHMARK"
LONG_STATEMENT = 20_000
MODEL_SEES = 6_000
NO_FILING = "doc_id NOT IN (SELECT doc_id FROM filings)"
BLOCKED_MATCHES = {"nice", "black hills"}  # false or unconfirmed in the hand check
CUTOFFS = {"llama-3.1": "2023-12-31"}  # only documented cutoffs; see docs/BACKLOG.md


@dataclass
class Sources:
    db: Path
    legislators: Path
    symbol_files: Path | None = None
    symbol_files_day: str = "2026-12-24"
    chemicals: Path | None = None
    keys: Path = Path("data_keys")
    matcher_version: str = "unknown"


class Build:
    def __init__(self, src: Sources, out: sqlite3.Connection):
        self.src, self.out = src, out
        self.old = sqlite3.connect(f"file:{src.db}?mode=ro", uri=True)
        self.build_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")

    def rows(self, sql: str, *args) -> list[tuple]:
        return self.old.execute(sql, args).fetchall()

    def add(self, table: str, row: dict) -> None:
        marks = ",".join("?" * len(row))
        self.out.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({marks})",
                         list(row.values()))

    def count(self, sql: str, *args) -> int:
        return self.old.execute(sql, args).fetchone()[0]

    def written(self, table: str, where: str = "1", *args) -> int:
        return self.out.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", args).fetchone()[0]

    def log(self, join: str, counts: Counter, rows_in: int, rows_out: int) -> None:
        """``rows_in`` is counted from the source and ``rows_out`` from the built table, never
        from ``counts``, so that ``checks`` can see rows a join lost or added."""
        for reason, n in ((+counts).items() or [("matched", 0)]):  # "+" drops zeros
            self.add("join_log", {"build_id": self.build_id, "join_name": join, "reason": reason,
                                  "rows": n, "rows_in": rows_in, "rows_out": rows_out})

    # ------------------------------------------------------------ companies
    def evidence(self) -> list[listings.Evidence]:
        e = listings.Evidence
        out = [e("stored_list", s, n, x, None, "tickers")
               for s, n, x in self.rows("SELECT symbol, name, exchange FROM tickers")]
        if folder := self.src.symbol_files:
            texts = [(folder / f).read_text() for f in ("nasdaqlisted.txt", "otherlisted.txt")]
            out += [e("symbol_file", x.symbol, x.name, x.exchange, self.src.symbol_files_day,
                      "symbol directory") for x in parse_listings(*texts)]
        out += [e("house_filing", t, listings.clean_asset(a), None, filed, f"{d}#{s}")
                for d, s, a, t, filed in self.rows(
                    "SELECT doc_id, seq, asset, ticker, filing_date FROM ptr_transactions JOIN "
                    "filings USING (doc_id) WHERE asset_type = 'ST' AND ticker <> '' "
                    "ORDER BY filing_date, doc_id, seq")]
        return out

    def companies(self) -> None:
        evidence = self.evidence()
        stock = "asset_type = 'ST' AND ticker <> ''"
        rows_in = (self.count("SELECT COUNT(*) FROM tickers")
                   + sum(x.source == "symbol_file" for x in evidence)  # the parsed files
                   + self.count(f"SELECT COUNT(*) FROM ptr_transactions WHERE {stock}"))
        for x in evidence:
            self.add("listing_evidence", {
                "source": x.source, "symbol": x.symbol, "name_as_printed": x.name,
                "exchange": x.exchange, "seen_on": x.seen_on, "public_on": x.seen_on,
                "ref": x.ref})
        groups = listings.group_evidence(
            evidence, listings.read_decisions(self.src.keys / "listing_decisions.csv"))
        ids = listings.CompanyIds(self.src.keys / "company_ids.csv")
        for cid, name in ids.assign(groups).items():
            self.add("company", {"company_id": cid, "name": name})
        self.add("company", {"company_id": BENCHMARK_ID, "name": "SPDR S&P 500 ETF (benchmark)"})
        self.ids = ids
        self.by_symbol: dict[str, list[listings.Group]] = defaultdict(list)
        self.listing_id: dict[tuple[str, str], int] = {}
        count = Counter(no_filing=self.count(
            f"SELECT COUNT(*) FROM ptr_transactions WHERE {stock} AND " + NO_FILING))
        self.conflicting_refs = set()
        for i, g in enumerate(groups, 1):
            best = g.best
            self.add("listing", {
                "listing_id": i, "company_id": g.company_id, "symbol": g.symbol,
                "name": best.name, "exchange": best.exchange, "first_seen": g.first_seen,
                "last_seen": g.last_seen, "certainty": g.certainty, "source": best.source})
            self.by_symbol[g.symbol].append(g)
            if g.company_id:
                self.listing_id[g.symbol, g.company_id] = i
            else:
                self.conflicting_refs |= {x.ref for x in g.items if x.source == "house_filing"}
            count["matched" if g.company_id else "conflict" if g.conflict else "no_name"] += \
                len(g.items)
        self.log("evidence_to_company", count, rows_in, self.written("listing_evidence"))

    def company_of(self, symbol: str, day: str | None = None) -> tuple[str | None, str]:
        """By symbol: the listing seen around ``day``, else the only company ever seen."""
        groups = self.by_symbol.get(symbol, [])
        settled = [g for g in groups if g.company_id]
        if day:
            now = {g.company_id for g in settled
                   if g.first_seen and g.first_seen <= day <= g.last_seen}
            if len(now) == 1:
                return now.pop(), "seen_range"
        ever = {g.company_id for g in settled}
        # A dated row may belong to whoever else held the symbol, even one that lost the
        # disagreement. Spelling variants share words; another company's name doesn't.
        reused = day and any(g.conflict and not any(
            _similar_names(g.best.name, s.best.name) for s in settled) for g in groups)
        if len(ever) == 1 and not reused:
            return ever.pop(), "only_candidate"
        return None, "conflict" if groups else "unlisted"

    def company_named(self, symbol: str, name: str, day: str) -> tuple[str | None, str]:
        """For a company found by name. When the symbol has had several, the name says which,
        and failing that the day."""
        company, how = self.company_of(symbol)
        if company:
            return company, how
        key = listings.name_key(name)
        named = {g.company_id for g in self.by_symbol.get(symbol, [])
                 if g.company_id and g.key == key}
        return (named.pop(), "name") if len(named) == 1 else self.company_of(symbol, day)

    # ------------------------------------------------------------ hearings
    def hearings(self) -> None:
        for p, t, c, cid, ch, n, held, pub in self.rows(
                "SELECT package_id, title, committee, committee_id, chamber, congress, held_on, "
                "published_on FROM hearings"):
            self.add("hearing", {
                "package_id": p, "title": t, "committee": c, "committee_id": cid, "chamber": ch,
                "congress": n, "happened_on": held, "public_on": pub,
                "live_public_on": held if p.startswith("LIVE-") else None})
        self.days = {p: (h, pub) for p, h, pub in self.rows(
            "SELECT package_id, held_on, published_on FROM hearings")}

    def people(self) -> None:
        self.roster_list = members.load(self.src.legislators)
        self.roster = members.Roster(self.roster_list)
        known = {}
        for m in self.roster_list:
            known[m.bioguide_id] = (m.name, "member")
        self.participants: dict[str, list[Participant]] = defaultdict(list)
        self.person_of: dict[tuple[str, str, str], str] = {}
        for p, name, role, bio, party, state, chamber, desc in self.rows(
                "SELECT package_id, name, role, bioguide_id, party, state, chamber, description "
                "FROM participants"):
            # Without an ID there is no evidence that two hearings' namesakes are one person.
            pid = bio or f"{role}:{p}:{name}"
            known.setdefault(pid, (name, role))
            self.participants[p].append(Participant(name, role, bio, party, state, chamber, desc))
            self.person_of[p, role, name] = pid
        for pid, (name, kind) in known.items():
            bioguide = pid if kind == "member" and ":" not in pid else None
            self.add("person", {"person_id": pid, "name": name, "kind": kind,
                                "bioguide_id": bioguide})
        for (p, role, name), pid in self.person_of.items():
            x = next(x for x in self.participants[p] if (x.role, x.name) == (role, name))
            held, pub = self.days[p]
            self.out.execute("INSERT OR IGNORE INTO attendance VALUES (?,?,?,?,?,?,?,?,?)",
                             (p, pid, role, x.party, x.state, x.chamber, x.description, held, pub))

    def turns_and_mentions(self) -> None:
        index = MentionIndex(
            Listing(g.symbol, g.best.name, "")
            for groups in self.by_symbol.values() for g in groups if g.company_id)
        turns = Counter(no_hearing=self.count(
            "SELECT COUNT(*) FROM statements WHERE package_id NOT IN "
            "(SELECT package_id FROM hearings)"))
        found, hits = Counter(), 0
        for p, (held, pub) in self.days.items():
            rows = self.rows("SELECT seq, speaker, text FROM statements WHERE package_id = ? "
                             "ORDER BY seq", p)
            people = self.participants.get(p, [])
            speakers = resolve_speakers({r[1] for r in rows}, people)
            surnames = speaker_surnames({r[1] for r in rows})
            for seq, label, text in rows:
                who = speakers.get(label)
                if who:
                    match = "one"
                elif label in CHAIR_LABELS:
                    match = "chair_unknown"
                else:
                    last = label.split()[-1].rstrip(".").casefold() if label else ""
                    same = sum(_family_tokens(x.name)[-1:] == (last,) for x in people)
                    match = "several" if same > 1 else "none"
                document = len(text) > LONG_STATEMENT
                happened = None if document else held
                turns[match] += 1
                self.add("turn", {
                    "package_id": p, "seq": seq, "speaker_label": label,
                    "person_id": self.person_of[p, who.role, who.name] if who else None,
                    "person_match": match, "kind": "document_suspected" if document else "speech",
                    "n_chars": len(text), "happened_on": happened, "public_on": pub})
                mentioned = index.find(text, surnames)
                hits += len(mentioned)
                for symbol, words in mentioned.items():
                    company, how = self.company_named(symbol, words, held)
                    if words.lower() in BLOCKED_MATCHES:
                        found["blocked_word"] += 1
                    elif not company:
                        found[how] += 1  # "conflict" or "unlisted"
                    elif (symbol, company) not in self.listing_id:
                        found["no_listing"] += 1
                    else:
                        cur = self.out.execute(
                            "INSERT OR IGNORE INTO mention (package_id, seq, company_id, "
                            "listing_id, matched_text, matcher_version, happened_on, public_on) "
                            "VALUES (?,?,?,?,?,?,?,?)",
                            (p, seq, company, self.listing_id[symbol, company], words,
                             self.src.matcher_version, happened, pub))
                        found["matched" if cur.rowcount else "same_company_twice"] += 1
        self.log("turn_to_person", turns, self.count("SELECT COUNT(*) FROM statements"),
                 self.written("turn"))
        self.log("mention_to_company", found, hits, self.written("mention"))

    # ------------------------------------------------------------ trades
    def filers(self) -> None:
        self.filer: dict[tuple[str, str, str], tuple[int, str | None]] = {}
        count = Counter()
        for i, (first, last, sd) in enumerate(self.rows(
                "SELECT DISTINCT first, last, state_district FROM filings ORDER BY 2, 1, 3"), 1):
            member, rule = self.roster.match(first, last, sd)
            pid = member.bioguide_id if member else None
            self.add("filer", {"filer_id": i, "first": first, "last": last, "state_district": sd,
                               "person_id": pid, "match_rule": rule})
            self.filer[first, last, sd] = (i, pid)
            count["matched" if member else rule] += 1
        self.log("filer_to_person", count, self.count(
            "SELECT COUNT(*) FROM (SELECT DISTINCT first, last, state_district FROM filings)"),
            self.written("filer"))

    def trades(self) -> None:
        cols = ("doc_id seq owner asset asset_type ticker tx_type tx_date notified_on amount "
                "amount_low amount_high").split()
        kept: dict[tuple, str] = {}
        nth: Counter = Counter()
        orphans = self.count("SELECT COUNT(*) FROM ptr_transactions WHERE " + NO_FILING)
        count, dups = Counter(no_filing=orphans), Counter(no_filing=orphans)
        # Earliest public first, so the row kept is never one filed later.
        for *values, filed, first, last, sd in self.rows(
                f"SELECT {', '.join('t.' + c for c in cols)}, filing_date, first, last, "
                "state_district FROM ptr_transactions t JOIN filings USING (doc_id) "
                "ORDER BY filing_date, doc_id, seq"):
            t = dict(zip(cols, values, strict=True))
            filer_id, person = self.filer[first, last, sd]
            flag = ("impossible_dates" if t["tx_date"] > filed or t["notified_on"] < t["tx_date"]
                    or t["notified_on"] > filed or t["tx_date"] < "2012-04-04" else None)
            if t["asset_type"] != "ST":
                company, how = None, "not_stock"
            elif not t["ticker"]:
                company, how = None, "no_ticker"
            elif f"{t['doc_id']}#{t['seq']}" in self.conflicting_refs:
                company, how = None, "conflict"
            else:
                company, how = self.company_of(t["ticker"], filed)
            # Repeats inside one filing may be separate lots, so the n-th matches the n-th.
            same = (person or (last, sd), t["owner"], t["asset"], t["tx_type"], t["tx_date"],
                    t["amount"])
            nth[t["doc_id"], same] += 1
            key = (same, nth[t["doc_id"], same])
            original = kept.setdefault(key, f"{t['doc_id']}#{t['seq']}")
            duplicate = None if original == f"{t['doc_id']}#{t['seq']}" else original
            dups["duplicate" if duplicate else "matched"] += 1
            count["matched" if company else how] += 1
            self.add("trade", {
                "doc_id": t["doc_id"], "seq": t["seq"], "filer_id": filer_id, "company_id": company,
                "company_match": how, "symbol_as_read": t["ticker"] or None, "asset": t["asset"],
                "asset_type": t["asset_type"], "tx_type": t["tx_type"], "owner": t["owner"],
                "amount_low": t["amount_low"], "amount_high": t["amount_high"],
                "happened_on": None if flag else t["tx_date"], "tx_date_as_filed": t["tx_date"],
                "notified_on": t["notified_on"], "public_on": filed, "date_flag": flag,
                "duplicate_of": duplicate})
        rows_in = self.count("SELECT COUNT(*) FROM ptr_transactions")
        self.log("trade_to_company", count, rows_in, self.written("trade"))
        self.log("trade_to_duplicate", dups, rows_in, self.written("trade"))

    # ------------------------------------------------------------ prices, answers, links
    def prices(self) -> None:
        count = Counter()
        for symbol, day, close in self.rows("SELECT symbol, day, adj_close FROM prices"):
            company, how = ((BENCHMARK_ID, "benchmark") if symbol == BENCHMARK
                            else self.company_of(symbol, day))
            if not company:
                count[how] += 1
            elif not isinstance(close, (int, float)) or close <= 0:
                count["bad_price"] += 1
            else:
                count["matched"] += 1
                self.add("price", {"company_id": company, "symbol": symbol, "adj_close": close,
                                   "happened_on": day, "public_on": day, "source": "yahoo"})
        self.log("price_to_company", count, self.count("SELECT COUNT(*) FROM prices"),
                 self.written("price"))

    def answers(self) -> None:
        resolver = NameResolver(
            Listing(g.symbol, g.best.name, "")
            for groups in self.by_symbol.values() for g in groups if g.company_id)
        names, named = Counter(), 0
        count = Counter(no_statement=self.count(
            "SELECT COUNT(*) FROM model_outputs m WHERE NOT EXISTS (SELECT 1 FROM statements s "
            "WHERE s.package_id = m.package_id AND s.seq = m.seq) OR m.package_id NOT IN "
            "(SELECT package_id FROM hearings)"))
        for i, p, seq, task, model, output, created, n in self.rows(
                "SELECT m.id, package_id, seq, task, model, output, created_at, length(s.text) "
                "FROM model_outputs m JOIN statements s USING (package_id, seq) "
                "WHERE package_id IN (SELECT package_id FROM hearings)"):
            held, pub = self.days[p]
            cutoff = next((d for k, d in CUTOFFS.items() if model.lower().startswith(k)), None)
            self.add("model_answer", {
                "id": i, "package_id": p, "seq": seq, "task": task, "model": model,
                "output": output, "created_at": created, "truncated": int(n > MODEL_SEES),
                "knowledge_cutoff": cutoff, "public_on": pub,
                # A suspected document's day is unknown, as for its turn.
                "happened_on": None if n > LONG_STATEMENT else held})
            count["matched"] += 1
            if task == "exposure":
                answer = json.loads(output)
                named += len(answer.get("exposures", [])) + len(answer.get("unlisted", []))
                self.exposure(resolver, i, p, seq, held, answer, names)
        self.log("model_answer_to_turn", count, self.count("SELECT COUNT(*) FROM model_outputs"),
                 self.written("model_answer"))
        self.log("exposure_name_to_company", names, named, self.written("exposure_link"))

    def exposure(self, resolver, answer, package, seq, held, output, count) -> None:
        count["unlisted_at_run"] += len(output.get("unlisted", []))
        mentioned = {r[0] for r in self.out.execute(
            "SELECT company_id FROM mention WHERE package_id = ? AND seq = ?", (package, seq))}
        found: dict[str, list[dict]] = defaultdict(list)
        for x in output.get("exposures", []):
            symbol = resolver.find(x["company"])
            company = self.company_named(symbol, x["company"], held)[0] if symbol else None
            if company:
                found[company].append(x)
            else:
                count["unresolved"] += 1
        for company, items in found.items():
            if len({x["direction"] for x in items}) > 1:
                count["opposite_directions"] += len(items)
                continue
            count["matched"] += 1
            count["same_company_twice"] += len(items) - 1
            x = items[0]
            self.add("exposure_link", {
                "model_answer_id": answer, "company_id": company, "name_as_given": x["company"],
                "link": x["link"], "direction": x["direction"], "mechanism": x["mechanism"],
                "named_in_statement": int(company in mentioned)})

    def links(self) -> None:
        folder = self.src.chemicals
        for name in ("links.csv", "pesticides.csv"):
            if not folder or not (folder / name).is_file():
                continue
            count = Counter()
            with (folder / name).open(newline="", encoding="utf-8") as fh:
                rows_in = sum(1 for row in csv.reader(fh) if row) - 1  # less the header
            before = self.written("company_link")
            with (folder / name).open(newline="", encoding="utf-8") as fh:
                for r in csv.DictReader(fh):
                    company = self.company_of(r["ticker"])[0] if r["ticker"] else None
                    count["matched" if company else
                          "ticker_unmatched" if r["ticker"] else "no_ticker"] += 1
                    self.add("company_link", _link(name, r, company))
            self.log(f"{name.removesuffix('.csv')}_to_company", count, rows_in,
                     self.written("company_link") - before)

    def run(self) -> None:
        for step in (self.companies, self.hearings, self.people, self.turns_and_mentions,
                     self.filers, self.trades, self.prices, self.answers, self.links):
            step()
        self.out.commit()


def _link(name: str, r: dict, company: str | None) -> dict:
    base = {"company_id": company, "match_tier": r["tier"], "current_owner_only": 1}
    if name == "pesticides.csv":
        return base | {
            "source": "ppis", "status": r["status"], "reported_name": r["registrant"],
            "substance": r["ingredients"], "happened_on": r["approved"] or None}
    return base | {
        "source": r["source"], "substance": r["substance"], "cas": r["cas"], "role": r["role"],
        "status": r["status"], "relation": r["relation"], "reported_name": r["company"],
        "facility_id": r["facility_id"], "share": r["share"] or None,
        "happened_on": f"{r['year']}-12-31"}


def build(src: Sources, out: Path, accepted: Path | None = None) -> dict[str, list[str]]:
    """Build into ``out``. Returns the join problems; ``out`` is kept only if there are none."""
    if out.resolve() == src.db.resolve():
        raise ValueError("the output must not be the source database")
    partial = out.with_name(out.name + ".partial")
    partial.unlink(missing_ok=True)
    partial.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(partial)
    conn.executescript(SCHEMA)
    run = Build(src, conn)
    run.run()
    problems = checks.run(conn, accepted)
    conn.close()
    if not problems:
        run.ids.save()  # only an accepted build hands out IDs
        os.replace(partial, out)
    return problems


def main() -> int:
    root = Path(__file__).resolve().parents[3]
    sources = root / "runs" / "data-audit" / "sources"
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", type=Path, default=root / "data" / "audit.db")
    p.add_argument("--out", type=Path, default=root / "data" / "merged.db")
    p.add_argument("--legislators", type=Path, default=sources / "legislators")
    p.add_argument("--symbol-files", type=Path, default=sources)
    chem = [root / "data" / "chemicals", root.parent / "chemical-lookup" / "data" / "chemicals",
            root.parents[2] / "data" / "chemicals"]
    p.add_argument("--chemicals", type=Path,
                   default=next((f for f in chem if (f / "links.csv").is_file()), None))
    p.add_argument("--accepted", type=Path, help="earlier build to compare matched shares with")
    a = p.parse_args()
    version = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True).stdout.strip() or "unknown"
    problems = build(Sources(a.db, a.legislators, a.symbol_files, chemicals=a.chemicals,
                             keys=root / "data_keys", matcher_version=version),
                     a.out, a.accepted)
    where = a.out if not problems else a.out.with_name(a.out.name + ".partial")
    for row in sqlite3.connect(f"file:{where}?mode=ro", uri=True).execute(
            "SELECT join_name, reason, rows, rows_in FROM join_log ORDER BY 1, 3 DESC"):
        print(f"{row[0]:<28}{row[1]:<22}{row[2]:>10,} of {row[3]:,}")
    for name, found in problems.items():
        print(f"STOP {name}: {len(found)}, such as {found[:3]}")
    print(f"\nwritten to {where}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
