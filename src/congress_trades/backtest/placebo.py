"""Permutation nulls for a signal's test statistic.

Two questions a factor alpha alone can't answer:

- **Random-date**: same tickers and directions, dates moved to random trading days in the
  same year. If placebo alphas are as large as the real one, the "signal" is just that
  these companies did well (or badly) that year, whatever Congress said.
- **Direction-shuffle**: same tickers and dates, directions permuted across events. If the
  real alpha doesn't beat this, the LLM's *stance* adds nothing beyond *which* companies
  were mentioned, and the mention baseline would do as well.

p = (1 + #{null >= observed}) / (1 + reps): the usual permutation p-value, never exactly 0.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date

from .event_study import Event

Statistic = Callable[[list[Event]], float | None]


def random_dates(events: Sequence[Event], calendar: Sequence[date], rng: random.Random
                 ) -> list[Event]:
    """Move each event to a uniformly random calendar day in the same year."""
    by_year: dict[int, list[date]] = {}
    for d in calendar:
        by_year.setdefault(d.year, []).append(d)
    return [replace(e, decision_date=rng.choice(by_year[e.decision_date.year]))
            if e.decision_date.year in by_year else e for e in events]


def shuffle_directions(events: Sequence[Event], rng: random.Random) -> list[Event]:
    """Permute directions across events, keeping the long/short mix fixed."""
    dirs = [e.direction for e in events]
    rng.shuffle(dirs)
    return [replace(e, direction=d) for e, d in zip(events, dirs, strict=True)]


@dataclass(frozen=True)
class PlaceboResult:
    observed: float
    null: list[float]

    @property
    def p(self) -> float:
        return (1 + sum(v >= self.observed for v in self.null)) / (1 + len(self.null))


def run_placebo(
    events: Sequence[Event],
    observed: float,
    resample: Callable[[random.Random], list[Event]],
    statistic: Statistic,
    reps: int = 200,
    seed: int = 0,
) -> PlaceboResult:
    """Recompute ``statistic`` on ``reps`` resampled event sets. Reps where the statistic is
    undefined (e.g. too few days for a regression) are dropped, not counted as wins."""
    rng = random.Random(seed)
    null = []
    for _ in range(reps):
        v = statistic(resample(rng))
        if v is not None:
            null.append(v)
    return PlaceboResult(observed, null)
