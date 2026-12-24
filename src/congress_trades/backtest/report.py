"""Text reports for ``congress-trades validate``. Kept out of cli.py so the CLI stays wiring."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date

from ..market.factors import Factors
from ..market.prices import PriceSeries
from . import metrics
from .event_study import HORIZONS, Event, StudyResult
from .placebo import random_dates, run_placebo, shuffle_directions
from .portfolio import AlphaResult, CTResult, calendar_time, factor_alpha
from .stats import holm

LEGS = ("long", "short", "long-short")


def event_table(res: StudyResult) -> str:
    lines = [f"{'horizon':>8} {'n':>5} {'mean CAR':>10} {'t iid':>7} {'t clust':>8} "
             f"{'hit rate':>9}"]
    for h in HORIZONS:
        s = res.horizons[h]
        lines.append(f"{h:>6}d {s.n:>6} {s.mean * 100:>9.2f}% {s.t_stat:>7.2f} "
                     f"{s.t_stat_clustered:>8.2f} {s.hit_rate:>8.1%}")
    lines.append("t clust = SE clustered by decision date (events on one day share a shock).")
    return "\n".join(lines)


def _share(part: int, whole: int) -> str:
    return f"{part / whole:.0%}" if whole else "0%"


def _leg_series(ct: CTResult, leg: str) -> Mapping[date, float]:
    return {"long": ct.long.returns, "short": ct.short.returns, "long-short": ct.long_short}[leg]


def _alpha(ct: CTResult, leg: str, factors: Mapping[date, Factors], hold: int
           ) -> AlphaResult | None:
    # Long and short legs are fully invested, so regress excess returns; long-short is
    # zero-investment, so it is regressed raw.
    return factor_alpha(_leg_series(ct, leg), factors, nw_lags=hold, excess=leg != "long-short")


def _sharpe(ct: CTResult, leg: str, factors: Mapping[date, Factors]) -> float:
    """Annualized Sharpe ratio, on the same days and the same excess returns as ``_alpha``."""
    rf = {d: 0.0 if leg == "long-short" else f.rf for d, f in factors.items()}
    return metrics.sharpe([r - rf[d] for d, r in sorted(_leg_series(ct, leg).items()) if d in rf])


def primary_leg(events: Sequence[Event]) -> str:
    dirs = {e.direction for e in events}
    return "long-short" if dirs == {1, -1} else "long" if dirs == {1} else "short"


def _signed(leg: str, alpha: float) -> float:
    """Strategy-oriented alpha: the short leg holds shorted stocks, so lower is better."""
    return -alpha if leg == "short" else alpha


def ctp_report(
    events: Sequence[Event],
    prices: Mapping[str, PriceSeries],
    benchmark: PriceSeries,
    factors: Mapping[date, Factors],
    hold: int,
    cost_bps: float,
    placebo_reps: int = 0,
    seed: int = 0,
    min_positions: int = 1,
) -> str:
    gross = calendar_time(events, prices, benchmark, hold, 0.0, min_positions)
    net = calendar_time(events, prices, benchmark, hold, cost_bps, min_positions)
    out = [
        f"calendar-time portfolios: hold={hold}d, Carhart 4-factor, Newey-West lag={hold}, "
        f"cost={cost_bps:g} bps/side, days need >= {min_positions} positions per leg",
        f"skipped: {len(net.skipped_no_prices)} no price data (delisted?), "
        f"{len(net.skipped_not_trading)} not trading yet, "
        f"{len(net.skipped_out_of_range)} too recent; "
        f"{_share(len(net.skipped_no_prices), len(events))} of events lost to survivorship",
        f"factor data ends {max(factors)}; later days are excluded from the regressions.",
        "",
        f"{'leg':<11} {'days':>5} {'avg pos':>7} {'alpha/yr gross':>15} {'alpha/yr net':>13} "
        f"{'t net':>6} {'mkt':>5} {'smb':>5} {'hml':>5} {'mom':>5} {'sharpe':>6} {'maxDD':>6}",
    ]
    for leg in LEGS:
        g, n = _alpha(gross, leg, factors, hold), _alpha(net, leg, factors, hold)
        if n is None or g is None:
            out.append(f"{leg:<11} {'(too few days for a regression)':>40}")
            continue
        pos = {"long": net.long, "short": net.short}.get(leg)
        avg = f"{pos.avg_positions:>7.1f}" if pos else f"{'-':>7}"
        series = [v for _, v in sorted(_leg_series(net, leg).items())]
        b = n.fit.coef[1:]
        out.append(
            f"{leg:<11} {n.days:>5} {avg} {g.alpha_annual:>14.1%} {n.alpha_annual:>12.1%} "
            f"{n.alpha_t:>6.2f} {b[0]:>5.2f} {b[1]:>5.2f} {b[2]:>5.2f} {b[3]:>5.2f} "
            f"{_sharpe(net, leg, factors):>6.2f} {metrics.max_drawdown(series):>5.0%}")
    out.append("short leg = the shorted stocks' own returns: NEGATIVE alpha means the shorts "
               "worked.")

    if placebo_reps:
        out += ["", _placebo_lines(events, prices, benchmark, factors, hold, cost_bps,
                                   placebo_reps, seed, min_positions)]
    return "\n".join(out)


def grid_report(
    events_by_timing: Mapping[str, Sequence[Event]],
    prices: Mapping[str, PriceSeries],
    benchmark: PriceSeries,
    factors: Mapping[date, Factors],
    holds: Sequence[int],
    cost_bps: float,
    min_positions: int = 1,
) -> str:
    """The pre-registered secondary grid: timing × hold × leg, net alpha, Holm-adjusted p.

    Each cell is one hypothesis test, so raw p-values overstate significance across the
    grid; the Holm column is the one to read.
    """
    rows = []  # (timing, hold, leg, AlphaResult)
    for timing, events in events_by_timing.items():
        for hold in holds:
            ct = calendar_time(events, prices, benchmark, hold, cost_bps, min_positions)
            for leg in LEGS:
                res = _alpha(ct, leg, factors, hold)
                if res is not None:
                    rows.append((timing, hold, leg, res))
    if not rows:
        return "grid: no cell had enough days for a regression"
    adjusted = holm([r.fit.p[0] for *_, r in rows])
    out = [f"secondary grid: net of {cost_bps:g} bps/side, Carhart alpha, NW lag = hold, "
           f">= {min_positions} positions/day, Holm across {len(rows)} tests",
           "",
           f"{'timing':<10} {'hold':>4} {'leg':<11} {'days':>5} {'alpha/yr':>9} {'t':>6} "
           f"{'p':>6} {'p Holm':>7}"]
    for (timing, hold, leg, res), p_holm in zip(rows, adjusted, strict=True):
        out.append(f"{timing:<10} {hold:>4} {leg:<11} {res.days:>5} {res.alpha_annual:>8.1%} "
                   f"{res.alpha_t:>6.2f} {res.fit.p[0]:>6.3f} {p_holm:>7.3f}")
    out.append("short leg = shorted stocks' own returns: NEGATIVE alpha means the shorts "
               "worked.")
    return "\n".join(out)


def _placebo_lines(events, prices, benchmark, factors, hold, cost_bps, reps, seed,
                   min_positions) -> str:
    leg = primary_leg(events)

    def stat(evs: list[Event]) -> float | None:
        ct = calendar_time(evs, prices, benchmark, hold, cost_bps, min_positions)
        res = _alpha(ct, leg, factors, hold)
        return None if res is None else _signed(leg, res.fit.coef[0])

    observed = stat(list(events))
    if observed is None:
        return "placebo: skipped (too few days for the primary leg's regression)"
    calendar = sorted(benchmark)
    tests = {"random-date": lambda rng: random_dates(events, calendar, rng)}
    if leg == "long-short":  # shuffling directions needs both longs and shorts to permute
        tests["direction-shuffle"] = lambda rng: shuffle_directions(events, rng)
    lines = [f"placebo on the {leg} leg, net alpha ({reps} reps, seed {seed}):"]
    for name, resample in tests.items():
        r = run_placebo(events, observed, resample, stat, reps, seed)
        lines.append(f"  {name:<18} p = {r.p:.3f}   ({len(r.null)} valid reps)")
    return "\n".join(lines)
