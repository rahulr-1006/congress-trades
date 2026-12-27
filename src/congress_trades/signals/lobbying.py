"""The lobbying-filings test in ``docs/BACKLOG.md`` section 1: draws, matching and scoring.

Plain data in and out. Items are the statements on the exposure review page, and answers are
the file that page saves. No stock prices are used.
"""

from __future__ import annotations

import math
import random
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence

from ..ingest.lobbying import LobbyingFiling, names_product
from ..market.tickers import NameResolver

ACTIONS_DRAWN = 30
SUGGESTIONS_DRAWN = 50
MAX_PER_ACTION = 5
MIN_RIGHT = 40
MIN_MISSED = 10
CONTROL_RATIO = 2
_TRADE_GROUP = re.compile(
    r"\b(association|assn|council|coalition|alliance|institute|federation|chamber|society|"
    r"union|league|roundtable)\b", re.IGNORECASE)


def same_product(a: Sequence[str], b: Sequence[str]) -> bool:
    """Do two sets of search terms overlap ("lithium" and "lithium batteries")?"""
    return any(names_product(x, [y]) or names_product(y, [x]) for x in a for y in b)


def _unfinished(item: Mapping, answers: Mapping) -> bool:
    if not item["policy_signal"]:
        return False
    keys = ["action", *(f"link{i}" for i in range(len(item["exposures"])))]
    return any(not answers.get(item["id"], {}).get(k) for k in keys)


def draw_actions(items: Sequence[Mapping], answers: Mapping, seed: int) -> list[dict]:
    """30 random actions the reviewer marked right that name a product, each with the model's
    listed companies and a control action whose product is different.

    Refuses a partly reviewed set, since drawing from it would not be a draw from all of it.
    ``terms`` starts as the model's subject; change it only before the first search.
    """
    if todo := [i["id"] for i in items if _unfinished(i, answers)]:
        raise ValueError(f"{len(todo)} statements are not fully reviewed, e.g. {todo[:3]}")
    eligible = sorted(
        (i for i in items if i["policy_signal"] and i["subject"].strip()
         and answers[i["id"]]["action"] == "yes"), key=lambda i: i["id"])
    if len(eligible) < ACTIONS_DRAWN:
        raise ValueError(f"the test needs {ACTIONS_DRAWN} reviewed actions that name a product; "
                         f"only {len(eligible)} qualify")
    rng = random.Random(seed)
    actions = []
    for item in rng.sample(eligible, ACTIONS_DRAWN):
        companies: dict[str, str] = {}  # ticker -> the reviewer's verdict on the model's link
        for n, x in enumerate(item["exposures"]):
            if x.get("ticker"):
                companies.setdefault(x["ticker"], answers[item["id"]][f"link{n}"])
        actions.append({"id": item["id"], "held_on": item["date"], "subject": item["subject"],
                        "terms": [item["subject"].strip()], "companies": companies})
    for a in actions:
        others = [b["id"] for b in actions if not same_product(a["terms"], b["terms"])]
        if not others:
            raise ValueError(f"no drawn action has a different product from {a['subject']!r}")
        a["control"] = rng.choice(others)
    return actions


def match_clients(
    filings: Iterable[LobbyingFiling], resolver: NameResolver
) -> tuple[dict[str, list[str]], dict[str, str]]:
    """(ticker -> client names that matched it, dropped client name -> why).

    The reasons are rough: anything with a trade-body word is a "trade group", then a client
    based abroad is "foreign", and the rest are "private or unmatched".
    """
    matched: dict[str, set[str]] = {}
    dropped: dict[str, str] = {}
    for f in filings:
        if not f.client:
            continue
        if ticker := resolver.find(f.client):
            matched.setdefault(ticker, set()).add(f.client)
        elif _TRADE_GROUP.search(f.client):
            dropped[f.client] = "trade group"
        elif f.client_country not in ("", "US"):
            dropped[f.client] = "foreign"
        else:
            dropped[f.client] = "private or unmatched"
    return {t: sorted(c) for t, c in sorted(matched.items())}, dict(sorted(dropped.items()))


def draw_suggestions(
    matches: Mapping[str, Iterable[str]], seed: int
) -> list[tuple[str, str]]:
    """Up to 50 random (action id, ticker) pairs, at most 5 from any action."""
    pool = sorted((action, ticker) for action, tickers in matches.items() for ticker in tickers)
    rng = random.Random(seed)
    rng.shuffle(pool)
    used: Counter[str] = Counter()
    drawn = []
    for action, ticker in pool:
        if used[action] < MAX_PER_ACTION and len(drawn) < SUGGESTIONS_DRAWN:
            used[action] += 1
            drawn.append((action, ticker))
    return drawn


def wilson(right: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% interval for a proportion."""
    if not n:
        return 0.0, 1.0
    p, scale = right / n, 1 + z * z / n
    centre = (p + z * z / (2 * n)) / scale
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / scale
    return max(0.0, centre - half), min(1.0, centre + half)


def score(
    actions: Sequence[Mapping],
    real: Mapping[str, Iterable[str]],
    control: Mapping[str, Iterable[str]],
    suggestions: Sequence[tuple[str, str]],
    judgments: Mapping[tuple[str, str], str],
) -> dict:
    """The measures and the keep / inconclusive / drop decision.

    ``real`` and ``control`` map an action id to the tickers its filings matched, for its own
    product and for the control product. ``judgments`` holds "yes", "no" or "unsure" for every
    drawn suggestion; only "yes" counts as right.
    """
    if bad := [s for s in suggestions if judgments.get(s) not in ("yes", "no", "unsure")]:
        raise ValueError(f"{len(bad)} suggestions are not judged, e.g. {bad[:3]}")
    named = {a["id"]: a["companies"] for a in actions}
    right = [s for s in suggestions if judgments[s] == "yes"]
    missed = {ticker for action, ticker in right if ticker not in named[action]}

    pairs = [(a["id"], t, verdict) for a in actions for t, verdict in a["companies"].items()]
    real_hits = sum(t in set(real[a]) for a, t, _ in pairs)
    control_hits = sum(t in set(control[a]) for a, t, _ in pairs)
    by_verdict = {
        name: (sum(t in set(real[a]) for a, t, v in pairs if v == answer),
               sum(v == answer for _, _, v in pairs))
        for name, answer in (("correct", "yes"), ("wrong", "no"))}

    if len(suggestions) < SUGGESTIONS_DRAWN:
        decision = "inconclusive"
    elif (len(right) >= MIN_RIGHT and len(missed) >= MIN_MISSED and pairs
          # Both rates have the same denominator, so the counts can be compared exactly.
          and real_hits >= CONTROL_RATIO * control_hits):
        decision = "keep"
    else:
        decision = "drop"
    return {
        "decision": decision,
        "right": len(right), "judged": len(suggestions),
        "interval": wilson(len(right), len(suggestions)),
        "missed_companies": len(missed),
        "model_companies": len(pairs), "real_matches": real_hits,
        "control_matches": control_hits,
        "matched_correct": by_verdict["correct"], "matched_wrong": by_verdict["wrong"],
    }
