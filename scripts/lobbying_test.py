"""Run the lobbying-filings test (``docs/BACKLOG.md`` section 1). No stock prices are used.

Needs the exposure review finished and its answers saved. Run the steps in order:

    R=runs/exposure-review
    python scripts/lobbying_test.py draw    --out runs/lobbying --review $R \\
        --answers exposure-answers.json     # picks the 30 actions; makes no requests
    # Optional: edit "terms" in runs/lobbying/actions.json now. Never after searching.
    python scripts/lobbying_test.py search  --out runs/lobbying   # LDA.gov, resumable
    python scripts/lobbying_test.py suggest --out runs/lobbying --review $R
    # Fill the "right" column of runs/lobbying/suggestions.csv with yes, no or unsure, using
    # evidence other than the filing.
    python scripts/lobbying_test.py score   --out runs/lobbying --review $R

Files already drawn are never overwritten.
"""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

from congress_trades.ingest import lobbying as lda
from congress_trades.market.tickers import NameResolver
from congress_trades.signals import lobbying
from congress_trades.store import Store


def load_items(review: Path) -> list[dict]:
    """The statements exactly as they appear on the review page."""
    for line in (review / "review.html").read_text().splitlines():
        if line.startswith("const ITEMS = "):
            return json.loads(line.removeprefix("const ITEMS = ").removesuffix(";"))
    raise ValueError(f"no items in {review / 'review.html'}")


def draw(args) -> None:
    answers = json.loads(args.answers.read_text())
    actions = lobbying.draw_actions(load_items(args.review), answers, args.seed)
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "actions.json").open("x") as f:
        json.dump({"seed": args.seed, "actions": actions}, f, indent=1)
    print(f"{len(actions)} actions -> {args.out / 'actions.json'}")


def load_actions(out: Path) -> dict:
    return json.loads((out / "actions.json").read_text())


def searches(actions: list[dict]):
    """(name, terms, hearing date): each action's own product, then its control product on the
    same date."""
    terms = {a["id"]: a["terms"] for a in actions}
    for a in actions:
        if lobbying.same_product(a["terms"], terms[a["control"]]):
            raise ValueError(f"{a['id']} and its control {a['control']} now share a product")
    for a in actions:
        held_on = date.fromisoformat(a["held_on"])
        yield f"real {a['id']}", a["terms"], held_on
        yield f"control {a['id']}", terms[a["control"]], held_on


def search(args, get=lda.fetch) -> None:
    folder = args.out / "filings"
    folder.mkdir(exist_ok=True)
    plan = list(searches(load_actions(args.out)["actions"]))
    for n, (name, terms, held_on) in enumerate(plan, 1):
        path = folder / f"{name.replace(' ', '_').replace('#', '-')}.json"
        if path.exists():
            saved = json.loads(path.read_text())
            if saved["terms"] != terms:
                raise ValueError(f"{path} was searched with {saved['terms']}, not {terms}")
            continue
        found = lda.search(terms, held_on, get)
        rows = [asdict(f) | {"posted": f.posted.isoformat()} for f in found]
        tmp = path.with_suffix(".tmp")  # an interrupted search must not look finished
        tmp.write_text(json.dumps({"terms": terms, "accessed": date.today().isoformat(),
                                   "notice": lda.NOTICE, "filings": rows}))
        tmp.replace(path)
        print(f"[{n}/{len(plan)}] {name} {terms}: {len(found)} filings", flush=True)
    print("DONE")


def matches(args, actions: list[dict]):
    """(real, control, dropped): action id -> {ticker: clients}, and dropped client -> why."""
    resolver = NameResolver(Store(args.review / "review.db").listings())
    out: dict[str, dict] = {"real": {}, "control": {}}
    dropped: dict[str, str] = {}
    for name, _, _ in searches(actions):
        kind, action = name.split(" ")
        path = args.out / "filings" / f"{kind}_{action.replace('#', '-')}.json"
        filings = [lda.LobbyingFiling(**(r | {"posted": date.fromisoformat(r["posted"]),
                                             "issues": tuple(r["issues"])}))
                   for r in json.loads(path.read_text())["filings"]]
        out[kind][action], lost = lobbying.match_clients(filings, resolver)
        if kind == "real":
            dropped.update(lost)
    return out["real"], out["control"], dropped


def suggest(args) -> None:
    drawn = load_actions(args.out)
    real, _, _ = matches(args, drawn["actions"])
    by_id = {a["id"]: a for a in drawn["actions"]}
    rows = lobbying.draw_suggestions(real, drawn["seed"])
    # No column says whether the model named the company, so the judging is blind to it.
    with (args.out / "suggestions.csv").open("x", newline="") as f:
        w = csv.writer(f)
        w.writerow(["action", "product", "ticker", "clients", "right"])
        for action, ticker in rows:
            w.writerow([action, "; ".join(by_id[action]["terms"]), ticker,
                        "; ".join(real[action][ticker]), ""])
    print(f"{len(rows)} suggestions -> {args.out / 'suggestions.csv'}")


def score(args) -> None:
    actions = load_actions(args.out)["actions"]
    real, control, dropped = matches(args, actions)
    with (args.out / "suggestions.csv").open(newline="", encoding="utf-8-sig") as f:
        judged = {(r["action"], r["ticker"]): r["right"].strip().lower()
                  for r in csv.DictReader(f)}
    result = lobbying.score(actions, real, control, list(judged), judged)
    kinds = [*dropped.values()]
    result["dropped_clients"] = {k: kinds.count(k) for k in sorted(set(kinds))}
    result["accessed"] = sorted({json.loads(p.read_text())["accessed"]
                                 for p in (args.out / "filings").glob("*.json")})
    result["notice"] = lda.NOTICE
    (args.out / "result.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)
    for func in (draw, search, suggest, score):
        q = sub.add_parser(func.__name__)
        q.add_argument("--out", type=Path, required=True)
        q.set_defaults(func=func)
        if func is not search:
            q.add_argument("--review", type=Path, required=True,
                           help="Folder with review.html and review.db")
        if func is draw:
            q.add_argument("--answers", type=Path, required=True)
            q.add_argument("--seed", type=int, default=1)
    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
