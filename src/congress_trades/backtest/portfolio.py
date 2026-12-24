"""Calendar-time portfolios (Jaffe 1974; Fama 1998), the standard test in the congressional
trading literature (Ziobrowski et al. 2004/2011, Eggers & Hainmueller 2013).

Instead of pooling per-event returns and assuming they're independent, build one daily
return series per leg: on each trading day, the equal-weighted return of every position
open that day. Same-day events then share one observation, and overlapping windows show up
as autocorrelation, which Newey-West handles. The series is regressed on factor returns;
the intercept is the alpha.

Conventions:
- Entry is the close of the first trading day strictly after the decision date (same rule
  as ``event_study.abnormal_return``, including the skip if the stock isn't trading yet).
  A position earns daily returns for ``hold`` days
  after entry, truncated if prices end first.
- ``long`` is the portfolio of stocks bought. ``short`` is the portfolio of stocks *sold
  short*, as their raw returns, so a good short signal shows up as a *negative* short-leg
  alpha (the convention of buy vs. sell portfolios in the papers above).
- ``long_short`` is the zero-investment return ``long - short``, on days both legs are open.
- Costs: ``cost_bps`` per side, charged on the entry day and the exit day. They always hurt
  the strategy: subtracted from long returns, added to the shorted stocks' returns.
- A day with no open positions in a leg (or fewer than ``min_positions``) is absent from
  that leg's series.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date

from ..market.factors import Factors
from ..market.prices import PriceSeries
from .event_study import Event, entry_index
from .stats import Fit, ols

TRADING_DAYS = 252


@dataclass
class Leg:
    returns: dict[date, float] = field(default_factory=dict)
    positions: dict[date, int] = field(default_factory=dict)  # open positions per day

    @property
    def avg_positions(self) -> float:
        return sum(self.positions.values()) / len(self.positions) if self.positions else 0.0

    def series(self) -> list[float]:
        return [self.returns[d] for d in sorted(self.returns)]


@dataclass
class CTResult:
    long: Leg
    short: Leg
    long_short: dict[date, float]
    skipped_no_prices: list[Event]
    skipped_out_of_range: list[Event]
    skipped_not_trading: list[Event] = field(default_factory=list)


def _position_returns(
    days: list[date], px: PriceSeries, i: int, hold: int, cost: float, direction: int
) -> list[tuple[date, float]] | None:
    """Daily returns after entry on ``days[i]``."""
    last = min(i + hold, len(days) - 1)
    if last <= i:
        return None
    out = []
    for k in range(i + 1, last + 1):
        r = px[days[k]] / px[days[k - 1]] - 1
        n_costs = (k == i + 1) + (k == last)  # entry charged on day 1, exit on the last day
        # Costs work against the strategy: lower long returns, higher shorted-stock returns.
        out.append((days[k], r - direction * n_costs * cost))
    return out


def calendar_time(
    events: Iterable[Event],
    prices: Mapping[str, PriceSeries],
    benchmark: PriceSeries,
    hold: int = 20,
    cost_bps: float = 0.0,
    min_positions: int = 1,
) -> CTResult:
    """``min_positions``: drop days where a leg holds fewer positions than this. A one-stock
    "portfolio" is a single-name bet whose idiosyncratic moves swamp the regression."""
    cost = cost_bps / 10_000
    sums: dict[int, dict[date, float]] = {1: {}, -1: {}}
    counts: dict[int, dict[date, int]] = {1: {}, -1: {}}
    calendars: dict[str, list[date]] = {}
    no_px, out_of_range, not_trading = [], [], []
    for ev in events:
        px = prices.get(ev.ticker)
        if not px:
            no_px.append(ev)
            continue
        if ev.ticker not in calendars:  # same calendar rule as the event study
            calendars[ev.ticker] = sorted(d for d in px if d in benchmark)
        entry = entry_index(calendars[ev.ticker], ev.decision_date)
        if entry is None:
            not_trading.append(ev)
            continue
        rets = _position_returns(calendars[ev.ticker], px, entry, hold, cost, ev.direction)
        if rets is None:
            out_of_range.append(ev)
            continue
        s, c = sums[ev.direction], counts[ev.direction]
        for d, r in rets:
            s[d] = s.get(d, 0.0) + r
            c[d] = c.get(d, 0) + 1

    def leg(direction: int) -> Leg:
        kept = {d: n for d, n in counts[direction].items() if n >= min_positions}
        return Leg({d: sums[direction][d] / n for d, n in kept.items()}, kept)

    long, short = leg(1), leg(-1)
    ls = {d: long.returns[d] - short.returns[d] for d in long.returns if d in short.returns}
    return CTResult(long, short, ls, no_px, out_of_range, not_trading)


@dataclass(frozen=True)
class AlphaResult:
    fit: Fit
    days: int
    start: date
    end: date

    @property
    def alpha_annual(self) -> float:
        return self.fit.coef[0] * TRADING_DAYS

    @property
    def alpha_t(self) -> float:
        return self.fit.t[0]


def factor_alpha(
    returns: Mapping[date, float],
    factors: Mapping[date, Factors],
    nw_lags: int,
    excess: bool = True,
    min_days: int = 30,
) -> AlphaResult | None:
    """Carhart 4-factor regression of a daily return series.

    ``excess=True`` subtracts the risk-free rate first (for a leg that is fully invested);
    use ``excess=False`` for a zero-investment long-short series. Days without factor data
    are dropped, which also clips the sample at the factor library's last update.
    """
    days = sorted(d for d in returns if d in factors)
    if len(days) < min_days:
        return None
    y = [returns[d] - (factors[d].rf if excess else 0.0) for d in days]
    x = [factors[d].loadings() for d in days]
    return AlphaResult(ols(y, x, nw_lags=nw_lags), len(days), days[0], days[-1])
