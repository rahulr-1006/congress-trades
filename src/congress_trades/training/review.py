"""Score the hand review of the exposure task: the page's items plus the saved answers.

Only finished statements count. "Not sure" is reported but is neither right nor wrong. Stock
prices are never involved.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from typing import Any

MARKS = ("yes", "no", "unsure")
_START = "const ITEMS = "


def page_items(html: str) -> list[dict[str, Any]]:
    """The statements embedded in review.html, exactly as the reviewer saw them."""
    at = html.find(_START)
    if at < 0:
        raise ValueError("not a review page: no ITEMS found")
    return json.JSONDecoder().raw_decode(html, at + len(_START))[0]


def needed(item: dict[str, Any], marks: dict[str, Any]) -> list[str]:
    """Questions the page requires. Up/down is only asked when the link itself is right."""
    if not item["policy_signal"]:
        return ["none"]
    keys = ["action"]
    for i in range(len(item["exposures"])):
        keys.append(f"link{i}")
        if marks.get(f"link{i}") == "yes":
            keys.append(f"dir{i}")
    return keys


def tally(marks: Iterable[str]) -> dict[str, Any]:
    """Counts, share right among the sure answers, and its 95% Wilson interval."""
    marks = list(marks)
    right, wrong, unsure = (marks.count(m) for m in MARKS)
    n = right + wrong
    out: dict[str, Any] = {"right": right, "wrong": wrong, "unsure": unsure,
                           "share": None, "low": None, "high": None}
    if n:
        p, z = right / n, 1.96
        mid = (p + z * z / (2 * n)) / (1 + z * z / n)
        half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
        out.update(share=p, low=max(0.0, mid - half), high=min(1.0, mid + half))
    return out


def _usable(action: str, link: str, direction: str | None) -> tuple[str, str | None]:
    """(mark for the whole chain, first step that is wrong)."""
    steps = [("action", action), ("link", link), ("direction", direction)]
    for name, mark in steps:
        if mark == "no":
            return "no", name
    return ("yes" if all(m == "yes" for _, m in steps) else "unsure"), None


def score(items: list[dict[str, Any]], answers: dict[str, Any]) -> dict[str, Any]:
    known = {item["id"] for item in items}
    done: list[tuple[dict[str, Any], dict[str, Any]]] = []
    positions, started = [], 0
    for at, item in enumerate(items):
        marks = answers.get(item["id"]) or {}
        given = {k: marks[k] for k in needed(item, marks) if marks.get(k) is not None}
        for key, mark in given.items():
            if mark not in MARKS:
                raise ValueError(f"{item['id']} {key}: unknown mark {mark!r}")
        if len(given) == len(needed(item, marks)):
            done.append((item, marks))
            positions.append(at)
        elif given:
            started += 1

    groups: dict[str, list[str]] = {}
    first_error = {"action": 0, "link": 0, "direction": 0}
    errors: list[dict[str, str]] = []
    notes: list[dict[str, Any]] = []

    def add(mark: str, *names: str) -> None:
        for name in names:
            groups.setdefault(name, []).append(mark)

    for item, marks in done:
        def wrong(step: str, said: str, item: dict[str, Any] = item) -> None:
            errors.append({"id": item["id"], "step": step, "said": said})

        if note := (marks.get("missed") or "").strip():
            notes.append({"id": item["id"], "note": note, "subject": item["subject"],
                          "left_out": [r["company"] for r in item["rejected"]]
                          + item["unlisted"]})
        if not item["policy_signal"]:
            add(marks["none"], "nobody affected")
            if marks["none"] == "no":
                wrong("nobody affected", "nobody is affected")
            continue
        action = marks["action"]
        add(action, "action", f"action: {item['action']}")
        if action == "no":
            wrong("action", f"{item['action']} {item['subject']}")
        for i, x in enumerate(item["exposures"]):
            link = marks[f"link{i}"]
            # The page keeps an old up/down mark when the link is later marked wrong.
            direction = marks[f"dir{i}"] if link == "yes" else None
            add(link, "link", f"link: {x['link']}", *(f"link: {t}" for t in item["topics"]))
            if link == "no":
                wrong("link", f"{x['company']} is a {x['link']} of {item['subject']}")
            if direction:
                add(direction, "direction")
                if action == "yes":
                    add(direction, "direction, action right")
                if direction == "no":
                    wrong("direction", f"{x['company']} {x['direction']}: "
                                       f"{item['action']} {item['subject']}")
            whole, step = _usable(action, link, direction)
            add(whole, "whole chain")
            if step:
                first_error[step] += 1
    return {
        "statements": len(items), "finished": len(done), "started": started,
        "skipped": positions[-1] + 1 - len(positions) if positions else 0,
        "unknown_ids": sorted(set(answers) - known),
        "tallies": {name: tally(marks) for name, marks in groups.items()},
        "first_error": first_error, "errors": errors, "notes": notes}


def report(result: dict[str, Any]) -> str:
    lines = [f"{result['finished']} of {result['statements']} statements finished"
             f" ({result['started']} partly done, not scored)"]
    if result["skipped"]:
        lines.append(f"WARNING: {result['skipped']} skipped before the last finished one. "
                     "If those were the hard ones, these scores are too high.")
    if result["unknown_ids"]:
        lines.append(f"WARNING: {len(result['unknown_ids'])} answers are not on this page.")
    lines += ["", f"{'':<34}{'right':>6}{'wrong':>6}{'unsure':>7}  share right (95% interval)"]
    main = ("action", "nobody affected", "link", "direction", "direction, action right",
            "whole chain")
    tallies = result["tallies"]
    for name in [*(m for m in main if m in tallies), *sorted(set(tallies) - set(main))]:
        t = tallies[name]
        share = ("-" if t["share"] is None
                 else f"{t['share']:.0%} ({t['low']:.0%}-{t['high']:.0%})")
        lines.append(f"{name:<34}{t['right']:>6}{t['wrong']:>6}{t['unsure']:>7}  {share}")
    lines += ["", "Whole chain = action, link and direction all right. Links from one statement "
              "are related,", "so the real intervals for links and chains are wider.",
              "", "First wrong step in each wrong chain: "
              + ", ".join(f"{k} {v}" for k, v in result["first_error"].items())]
    if result["errors"]:
        lines += ["", "Marked wrong:"]
        lines += [f"  {e['id']}  {e['step']}: {e['said']}" for e in result["errors"]]
    if result["notes"]:
        lines += ["", "Missed companies and notes:"]
        for n in result["notes"]:
            left = f"  [left out: {', '.join(n['left_out'])}]" if n["left_out"] else ""
            lines.append(f"  {n['id']}  {n['subject'] or 'no action'}: {n['note']}{left}")
    return "\n".join(lines)
