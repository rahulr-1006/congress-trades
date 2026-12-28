"""Indirect exposure: policy action -> product or ingredient -> companies nobody named.

The mention pre-filter cannot help here, because these statements name no company. A cheap
keyword filter for policy actions on a few topics decides what is sent to the model instead.

What is and isn't checked: ``NameResolver`` proves that a company is a real, current listing.
Nothing proves the *link* ("this company uses that chemical"); it is the model's own knowledge.
Each link's ``mechanism`` is kept in the audit log so it can be reviewed.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping

from ..backtest.event_study import Event
from ..llm.exposure import TASK
from ..market.tickers import MentionIndex, NameResolver
from ..models import Hearing, Statement
from .scoring import decision_date, surnames_by_hearing

# Only topics where the links can be checked against public data and there are enough
# statements to test. Chosen by data volume, not by past returns.
TOPICS = {
    "chemicals": r"PFAS|PFOA|glyphosate|pesticides?|herbicides?|ethylene oxide|asbestos|"
                 r"formaldehyde|vinyl chloride|chlorpyrifos|paraquat|refrigerants?|HFCs?|"
                 r"plastics?",
    "batteries and minerals": r"electric vehicles?|EVs|lithium|batter(?:y|ies)|"
                              r"critical minerals?|rare earths?|cobalt",
}
_ACTION = (
    r"(?:ban(?:s|ned|ning)?|prohibit\w*|restrict\w*|phas(?:e|ed|ing)[ -]?out|recall(?:s|ed)?|"
    r"tariffs?|export controls?|price (?:caps?|controls?|negotiat\w+)|subsid\w+|tax credits?|"
    r"approv(?:e|ed|al)|mandat(?:e|es|ed)|regulat(?:e|ed|ion|ions))")
_GAP = r"[^.?!]{0,150}"  # the action and the topic must share a sentence
_TOPIC_RE = {
    name: re.compile(rf"\b{_ACTION}\b{_GAP}\b(?:{words})\b|\b(?:{words})\b{_GAP}\b{_ACTION}\b",
                     re.IGNORECASE)
    for name, words in TOPICS.items()}


def topics(text: str) -> list[str]:
    """Topics on which the text mentions a policy action. Empty means: don't ask the model."""
    return [name for name, pattern in _TOPIC_RE.items() if pattern.search(text)]


def _is_named(company: str, text: str) -> bool:
    """Does the text name the company outright? ``MentionIndex`` skips names that are also
    everyday words ("Alphabet", "Target"), so look for the capitalized name itself."""
    name = NameResolver.clean(company)
    return bool(name) and any(
        m.group()[0].isupper() or m.group()[0].isdigit()
        for m in re.finditer(rf"\b{re.escape(name)}\b", text, re.IGNORECASE))


def exposure_v0(
    items: Iterable[tuple[Hearing, Statement]],
    outputs: Mapping[tuple[str, int], Mapping[str, dict]],
    index: MentionIndex,
    resolver: NameResolver,
    timing: str,
) -> list[Event]:
    """One event per (hearing, ticker), with statements netted as in ``scoring.llm_v0``.

    A company named in the same statement is dropped: ``llm_v0`` already covers it, and
    keeping the two apart shows whether the indirect links add anything.
    """
    items = list(items)
    names = surnames_by_hearing(items)
    net: dict[tuple[str, str], list] = {}
    for h, st in items:
        out = outputs.get((st.package_id, st.seq), {}).get(TASK)
        d = decision_date(h, timing)
        if not out or not d or not out.get("policy_signal"):
            continue
        found = index.find(st.text, names[h.package_id])
        # Resolve the matched text too: the index and the resolver can pick different share
        # classes of one company (GOOG, GOOGL).
        named = set(found) | {resolver.find(text) for text in found.values()}
        votes: dict[str, int] = {}
        for x in out.get("exposures", []):
            ticker = resolver.find(x["company"])
            if not ticker or ticker in named or _is_named(x["company"], st.text):
                continue
            if x["direction"] in ("positive", "negative"):
                votes[ticker] = votes.get(ticker, 0) + (1 if x["direction"] == "positive" else -1)
        for t, v in votes.items():  # one vote per statement, however often it lists the company
            entry = net.setdefault((h.package_id, t), [0, d, f"{h.package_id}#{st.seq}"])
            entry[0] += (v > 0) - (v < 0)
    return [Event(t, d, 1 if total > 0 else -1, src)
            for (_, t), (total, d, src) in net.items() if total != 0]


def unresolved(
    items: Iterable[tuple[Hearing, Statement]],
    outputs: Mapping[tuple[str, int], Mapping[str, dict]],
) -> Counter[str]:
    """Companies the model listed that match no current listing: private, foreign, delisted,
    invented, or a name the resolver should learn. Reported so the loss is visible."""
    return Counter(company for _, st in items for company in
                   outputs.get((st.package_id, st.seq), {}).get(TASK, {}).get("unlisted", []))
