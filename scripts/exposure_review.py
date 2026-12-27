"""Build a hand-review set for the exposure task (dev hearings only; no prices, no returns).

    python scripts/exposure_review.py run   --db data/congress.db --model models/<file>.gguf \\
        --out runs/exposure-review
    python scripts/exposure_review.py sheet --out runs/exposure-review
    python scripts/exposure_review.py score --out runs/exposure-review --answers <file>.json

``run`` samples statements and stores the model's answers in <out>/review.db, apart from the
main database because prompts are still changing. It is resumable. ``sheet`` writes
<out>/review.html, a self-contained page for marking each answer right or wrong.
``score`` reads that page and the file its Save button downloads, and only prints.
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import time
from pathlib import Path

from congress_trades.backtest.splits import split
from congress_trades.llm.exposure import TASK
from congress_trades.market.tickers import NameResolver
from congress_trades.models import Statement
from congress_trades.signals.exposure import TOPICS, topics
from congress_trades.store import Store
from congress_trades.training import review


def sample(store: Store, per_topic: dict[str, int], exclude: set, seed: int) -> list[Statement]:
    """Random dev statements per topic, shuffled so a partial run is still a fair sample."""
    dev, _ = split(h for h in store.hearings() if h.package_id.startswith("CHRG-"))
    pool: dict[str, list[Statement]] = {t: [] for t in TOPICS}
    for h in sorted(dev, key=lambda h: h.package_id):
        for st in store.statements(h.package_id, min_chars=200):
            found = topics(st.text)
            if found and (st.package_id, st.seq) not in exclude:
                pool[found[0]].append(st)
    print("available:", {t: len(v) for t, v in pool.items()}, flush=True)
    rng = random.Random(seed)
    picked = [st for t, n in per_topic.items() for st in rng.sample(pool[t], min(n, len(pool[t])))]
    rng.shuffle(picked)
    return picked


def run(args) -> None:
    from congress_trades.llm import LlamaCppEngine, trace_exposure

    exclude = set()
    if args.exclude:
        exclude = {tuple(r) for r in sqlite3.connect(args.exclude).execute(
            "SELECT DISTINCT package_id, seq FROM model_outputs")}
    main = Store(args.db)
    items = sample(main, {"chemicals": args.chemicals, "batteries and minerals": args.minerals},
                   exclude, args.seed)
    args.out.mkdir(parents=True, exist_ok=True)
    db = Store(args.out / "review.db")
    db.save_listings(main.listings())
    by_hearing: dict[str, list[Statement]] = {}
    for st in items:
        by_hearing.setdefault(st.package_id, []).append(st)
    hearings = {h.package_id: h for h in main.hearings() if h.package_id in by_hearing}
    for pid, sts in by_hearing.items():
        db.save_hearing(hearings[pid], sts, "")
    (args.out / "order.json").write_text(json.dumps([[s.package_id, s.seq] for s in items]))
    resolver = NameResolver(db.listings())
    engine = LlamaCppEngine(str(args.model), grammar_prefilter_p=0)
    for i, st in enumerate(items, 1):
        if db.has_output(st, TASK, args.model.name):
            continue
        t0 = time.perf_counter()
        try:
            out, usage = trace_exposure(engine, hearings[st.package_id], st, resolver.find)
        except ValueError as e:
            print(f"[{i}/{len(items)}] {st.package_id}#{st.seq} invalid: {str(e)[:80]}", flush=True)
            continue
        ms = (time.perf_counter() - t0) * 1000
        db.log_output(st, TASK, args.model.name, out, ms, usage)
        print(f"[{i}/{len(items)}] {ms / 1000:.0f}s {out['action']} {out['subject']!r} "
              f"{[(x['company'], x['link'], x['direction']) for x in out['exposures']]} "
              f"rejected={[x['company'] for x in out['rejected']]} unlisted={out['unlisted']}",
              flush=True)
    print("DONE", flush=True)


def sheet(args) -> None:
    db = Store(args.out / "review.db")
    resolver = NameResolver(db.listings())
    hearings = {h.package_id: h for h in db.hearings()}
    texts = {(s.package_id, s.seq): s for pid in hearings for s in db.statements(pid)}
    outputs = db.outputs()
    items = []
    for pid, seq in json.loads((args.out / "order.json").read_text()):
        out = outputs.get((pid, seq), {}).get(TASK)
        if not out:
            continue
        h, st = hearings[pid], texts[(pid, seq)]
        items.append({
            "id": f"{pid}#{seq}", "title": h.title, "date": h.held_on.isoformat(),
            "speaker": st.speaker, "text": st.text, "topics": topics(st.text), **out,
            "exposures": [{**x, "ticker": resolver.find(x["company"])} for x in out["exposures"]]})
    # "<" is escaped so no transcript text can end the script element.
    data = json.dumps(items).replace("<", "\\u003c")
    template = Path(__file__).with_name("exposure_review.html").read_text()
    path = args.out / "review.html"
    path.write_text(template.replace("/*DATA*/[]", data))
    print(f"{len(items)} statements, {sum(len(i['exposures']) for i in items)} links -> {path}")


def score(args) -> None:
    items = review.page_items((args.out / "review.html").read_text())
    print(review.report(review.score(items, json.loads(args.answers.read_text()))))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--db", type=Path, required=True)
    r.add_argument("--model", type=Path, required=True)
    r.add_argument("--exclude", type=Path, help="Database whose statements were already seen")
    r.add_argument("--chemicals", type=int, default=45)
    r.add_argument("--minerals", type=int, default=55)
    r.add_argument("--seed", type=int, default=1)
    r.set_defaults(func=run)
    s = sub.add_parser("sheet")
    s.set_defaults(func=sheet)
    c = sub.add_parser("score")
    c.add_argument("--answers", type=Path, required=True)
    c.set_defaults(func=score)
    for q in (r, s, c):
        q.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
