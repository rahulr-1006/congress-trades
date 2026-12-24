"""Trace a policy action to companies nobody named, one small question at a time.

Asked all at once, local models fill the company list even when nobody is affected. Splitting
the task gives them three chances to say "nobody":

    statement -> subject and action -> companies -> check each company's link

The direction is a fixed rule on the action and the link, not a model opinion, so every
direction can be explained and changed in one place.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

from ..models import Hearing, Statement
from .engine import ChatModel
from .tasks import TASKS, format_statement, parse_json

TASK = "exposure"  # name of the combined output in the audit log
MAX_COMPANIES = 5
MAX_TOKENS = 300

# (action, link) -> expected effect on the company
DIRECTION = {
    ("restrict", "producer"): "negative",
    ("restrict", "user"): "negative",
    ("support", "producer"): "positive",
    ("support", "user"): "positive",
    # Tariffs protect whoever makes it here and raise costs for whoever buys it.
    ("restrict_imports", "producer"): "positive",
    ("restrict_imports", "user"): "negative",
}


def trace_exposure(
    model: ChatModel, hearing: Hearing, st: Statement, is_listed: Callable[[str], object]
) -> tuple[dict[str, Any], dict[str, int]]:
    """(output, token usage summed over the calls) for one statement.

    Companies for which ``is_listed`` is falsy can't be traded, so they are recorded under
    "unlisted" without spending a call on them.
    """
    usage: Counter[str] = Counter()

    def ask(task: str, user: str) -> dict[str, Any]:
        spec = TASKS[task]
        raw = model.chat(spec.system_prompt, user, max_tokens=MAX_TOKENS,
                         schema=spec.json_schema)
        usage.update({k: v for k, v in (getattr(model, "last_usage", None) or {}).items()
                      if isinstance(v, int)})
        return parse_json(raw, spec.required_keys)

    found = ask("exposure_action", format_statement(hearing, st))
    subject = found["subject"].strip()
    signal = bool(subject) and found["action"] != "none"
    out: dict[str, Any] = {
        "policy_signal": signal, "subject": subject, "action": found["action"],
        "summary": found["summary"], "exposures": [], "rejected": [], "unlisted": []}
    if not signal:
        return out, dict(usage)
    names = ask("exposure_companies", f"Subject: {subject}")["companies"]
    for company in list(dict.fromkeys(n.strip() for n in names if n.strip()))[:MAX_COMPANIES]:
        if not is_listed(company):
            out["unlisted"].append(company)
            continue
        check = ask("exposure_check", f"Company: {company}\nSubject: {subject}")
        if direction := DIRECTION.get((found["action"], check["link"])):
            out["exposures"].append({"company": company, "link": check["link"],
                                     "direction": direction, "mechanism": check["reason"]})
        else:
            out["rejected"].append({"company": company, "mechanism": check["reason"]})
    return out, dict(usage)
