"""Do members' own disclosed trades line up with the hearing signals?

Two separate questions:

- **Agreement.** Around the hearing, did members trade the stock the way the signal points?
  Each member has one vote per signal (net buyer or net seller), so a member who files forty
  small trades doesn't decide the result. Significance comes from shuffling directions, because
  members buy more often than they sell and a bullish signal would look right by luck.
- **Returns.** What the stock did after the trade itself, and after the disclosure. The public
  only learns of a trade at disclosure, up to 45 days later.

Members' trades are a comparison, not ground truth: a member can be wrong, and many accounts
are run by an adviser. Only House filings are ingested; Senate trades are missing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from ..ingest.ptr_transactions import Transaction
from ..models import Filing
from .event_study import Event
from .placebo import PlaceboResult, run_placebo, shuffle_directions

SIDES = {"P": 1, "S": -1, "S (partial)": -1}  # exchanges ("E") have no side


@dataclass(frozen=True)
class MemberTrade:
    member: str
    ticker: str
    side: int  # +1 buy, -1 sell
    traded_on: date
    disclosed_on: date


def member_trades(txs: Iterable[Transaction], filings: Iterable[Filing]) -> list[MemberTrade]:
    """Buys and sells with a ticker. Trades repeated in an amended filing (or split across
    accounts) on the same day count once, dated by the first disclosure."""
    by_doc = {f.doc_id: f for f in filings}
    first: dict[tuple, MemberTrade] = {}
    for t in txs:
        f, side = by_doc.get(t.doc_id), SIDES.get(t.tx_type)
        if f is None or side is None or not t.ticker:
            continue
        # The district separates members who share a name.
        key = (f"{f.name} ({f.state_district})", t.ticker, side, t.tx_date)
        if key not in first or f.filing_date < first[key].disclosed_on:
            first[key] = MemberTrade(*key, f.filing_date)
    return sorted(first.values(), key=lambda m: (m.traded_on, m.member, m.ticker, m.side))


@dataclass(frozen=True)
class Match:
    event: Event
    trades: tuple[MemberTrade, ...]

    @property
    def net_side(self) -> int:
        """+1 if more members were net buyers than net sellers, -1 if fewer, 0 if tied."""
        per_member: dict[str, int] = {}
        for t in self.trades:
            per_member[t.member] = per_member.get(t.member, 0) + t.side
        votes = sum((v > 0) - (v < 0) for v in per_member.values())
        return (votes > 0) - (votes < 0)


def match(events: Iterable[Event], trades: Iterable[MemberTrade], window: int) -> list[Match]:
    """Events with a member trade in the same stock within ``window`` calendar days."""
    by_ticker: dict[str, list[MemberTrade]] = {}
    for t in trades:
        by_ticker.setdefault(t.ticker, []).append(t)
    out = []
    for e in events:
        near = tuple(t for t in by_ticker.get(e.ticker, [])
                     if abs((t.traded_on - e.decision_date).days) <= window)
        if near:
            out.append(Match(e, near))
    return out


def agreement(matches: Sequence[Match], reps: int = 500, seed: int = 0) -> PlaceboResult | None:
    """Share of signals pointing the way members traded, against shuffled directions."""
    decided = [m for m in matches if m.net_side != 0]
    if not decided:
        return None
    sides = [m.net_side for m in decided]
    events = [m.event for m in decided]

    def rate(evs: list[Event]) -> float:
        return sum(e.direction == s for e, s in zip(evs, sides, strict=True)) / len(sides)

    return run_placebo(events, rate(events), lambda rng: shuffle_directions(events, rng), rate,
                       reps, seed)


def trade_events(matches: Iterable[Match]) -> Mapping[str, list[Event]]:
    """The matched trades as events, following the member: from the trade date and from the
    disclosure date. A trade near two hearings counts once."""
    trades = sorted({t for m in matches for t in m.trades},
                    key=lambda t: (t.traded_on, t.member, t.ticker, t.side))
    return {
        "traded": [Event(t.ticker, t.traded_on, t.side, t.member) for t in trades],
        "disclosed": [Event(t.ticker, t.disclosed_on, t.side, t.member) for t in trades],
    }
