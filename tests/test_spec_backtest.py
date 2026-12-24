"""Backtest checks whose expected values do NOT come from this package.

Sources: docs/BACKTEST_PLAN.md (rules), statsmodels 0.15 / scipy (reference numbers, pasted in
as constants), arithmetic done by hand, and invariants any correct backtest must satisfy.
Don't "fix" a failure here by copying in what the code now prints.
"""

import math
import random
from datetime import date, timedelta

import pytest

from congress_trades.backtest import metrics
from congress_trades.backtest.event_study import (
    Event,
    HorizonStats,
    abnormal_return,
    run_event_study,
)
from congress_trades.backtest.placebo import (
    PlaceboResult,
    random_dates,
    run_placebo,
    shuffle_directions,
)
from congress_trades.backtest.portfolio import calendar_time, factor_alpha
from congress_trades.backtest.splits import split
from congress_trades.backtest.stats import holm, ols
from congress_trades.market.factors import Factors
from congress_trades.models import Hearing

# ---------------------------------------------------------------- statistics vs. statsmodels
Y = [1.2, -0.4, 0.9, 2.1, 1.7, -1.1, 0.3, 2.6, 3.0, 1.4, -0.2, 0.8, 1.9, 2.2]
X = [[0.5, 1.0], [-1.0, 0.2], [0.1, -0.7], [1.4, 0.3], [0.9, 1.1], [-1.6, 0.4], [-0.3, -0.9],
     [1.8, 0.6], [2.1, -0.2], [0.7, -1.3], [-0.8, 0.8], [0.0, 0.5], [1.1, -0.4], [1.3, 1.5]]
COEF = [0.6850679638259691, 1.0904825009209707, 0.016571379560832766]


# sm.OLS(Y, add_constant(X)).fit(cov_type="HAC", cov_kwds={"maxlags": L, "use_correction": False})
@pytest.mark.parametrize("lags, se, p2", [
    (0, [0.01784547892459491, 0.01263521684260656, 0.019201928754950973], 0.38813417283542495),
    (3, [0.01601544082153172, 0.008443707967598836, 0.019476263499255478], 0.3948526609218378),
])
def test_ols_matches_statsmodels_hac(lags, se, p2):
    fit = ols(Y, X, nw_lags=lags)
    assert fit.coef == pytest.approx(COEF, rel=1e-9)
    assert fit.se == pytest.approx(se, rel=1e-9)
    assert fit.t == pytest.approx([c / s for c, s in zip(COEF, se, strict=True)], rel=1e-9)
    assert fit.p[2] == pytest.approx(p2, rel=1e-9)
    assert fit.r2 == pytest.approx(0.9969670155735163, rel=1e-12)
    assert fit.n == 14


def test_ols_rejects_mismatched_or_too_small_samples():
    with pytest.raises(ValueError, match="different lengths"):
        ols([1.0, 2.0, 3.0], [[1.0], [2.0]])
    with pytest.raises(ValueError, match="more observations"):
        ols([1.0, 2.0, 3.0], [[1.0, 0.0], [2.0, 1.0], [4.0, 5.0]])  # 3 rows, 3 parameters


def test_holm_matches_statsmodels_multipletests():
    assert holm([0.012, 0.4, 0.003, 0.03, 0.049, 0.0004]) == pytest.approx(
        [0.048, 0.4, 0.015, 0.09, 0.098, 0.0024])


RETS = [0.02, -0.01, 0.03, 0.015, -0.005, 0.04, 0.01]


def test_event_t_stats_match_scipy_and_statsmodels():
    clusters = [date(2024, 1, 1 + c) for c in (0, 0, 1, 1, 1, 2, 3)]
    s = HorizonStats(1, RETS, clusters)
    assert s.t_stat == pytest.approx(2.112100031426288)  # scipy.stats.ttest_1samp
    # statsmodels cov_type="cluster" with only the g/(g-1) correction
    assert s.t_stat_clustered == pytest.approx(2.694966762281563)


def test_undefined_t_stats_are_zero_not_a_crash():
    d = date(2024, 1, 1)
    empty = HorizonStats(1)
    assert (empty.n, empty.mean, empty.t_stat, empty.t_stat_clustered, empty.hit_rate) == (
        0, 0, 0, 0, 0)
    assert HorizonStats(1, [0.5], [d]).t_stat == 0
    two = [d, d + timedelta(days=1)]
    assert HorizonStats(1, [0.5, 0.5], two).t_stat == 0  # zero variance
    assert HorizonStats(1, [0.5, 0.5], two).t_stat_clustered == 0
    assert HorizonStats(1, [0.1, 0.2], [d]).t_stat_clustered == 0  # clusters not recorded
    assert HorizonStats(1, [0.1, 0.3], two).t_stat == pytest.approx(2.0)  # smallest valid n
    assert HorizonStats(1, [0.1, 0.3], two).t_stat_clustered == pytest.approx(2.0)
    assert HorizonStats(1, [0.0, 0.1]).hit_rate == 0.5  # a flat trade is not a win


def test_metrics_against_reference_values():
    r = [0.01, -0.005, 0.02, 0.003]
    assert metrics.sharpe(r) == pytest.approx(10.468888820505004)  # numpy, ddof=1, sqrt(252)
    assert metrics.sharpe(r, rf=0.05) == pytest.approx(10.172151609039444)
    assert metrics.sharpe([0.01, 0.03], periods_per_year=1) == pytest.approx(math.sqrt(2))
    assert metrics.sharpe([]) == 0
    # Equity 1.1, 0.88, 0.968, 1.1616, 0.92928: worst fall is 20% off a peak, both times.
    assert metrics.max_drawdown([0.1, -0.2, 0.1, 0.2, -0.2]) == pytest.approx(0.2)
    assert metrics.max_drawdown([-0.3, 0.1]) == pytest.approx(0.3)  # loss from the first day
    assert metrics.total_return([0.1, 0.1, -0.5]) == pytest.approx(-0.395)


# ---------------------------------------------------------------- calendar-time portfolios
WEEKDAYS = [d for d in (date(2023, 1, 2) + timedelta(days=i) for i in range(84))
            if d.weekday() < 5]


def _reference_portfolio(events, prices, bench, hold, bps, min_positions):
    """BACKTEST_PLAN.md "Method" 1, 2, 3 and 5, written day by day: on each day, ask every
    event whether it is open. (The package goes event by event and accumulates.)"""
    legs = {1: {}, -1: {}}
    for day in sorted(bench):
        for side in legs:
            rets = []
            for e in events:
                if e.direction != side or e.ticker not in prices:
                    continue
                px = prices[e.ticker]
                after = sorted(d for d in px if d in bench and d > e.decision_date)
                window = after[:hold + 1]  # entry close, then `hold` trading days
                if day not in window[1:]:
                    continue
                gross = px[day] / px[window[window.index(day) - 1]] - 1
                sides = (day == window[1]) + (day == window[-1])
                rets.append(gross - side * sides * bps / 10_000)
            if rets and len(rets) >= min_positions:
                legs[side][day] = sum(rets) / len(rets)
    spread = {d: legs[1][d] - legs[-1][d] for d in legs[1].keys() & legs[-1].keys()}
    return legs[1], legs[-1], spread


@pytest.mark.parametrize("seed", range(12))
def test_portfolio_matches_a_day_by_day_reading_of_the_plan(seed):
    rng = random.Random(seed)
    bench = {d: 100 + rng.random() for d in WEEKDAYS}
    prices = {f"S{i}": {d: 50 * math.exp(rng.gauss(0, 0.1)) for d in WEEKDAYS
                        if rng.random() > 0.05} for i in range(5)}
    prices["S0"] = {d: p for d, p in prices["S0"].items() if d < WEEKDAYS[30]}  # delisted
    prices["S1"][date(2023, 1, 7)] = 1.0  # a Saturday print the benchmark doesn't have
    events = [Event(f"S{rng.randint(0, 5)}", date(2023, 1, 1) + timedelta(rng.randint(0, 85)),
                    rng.choice([1, -1])) for _ in range(20)]  # S5 has no prices
    hold, bps, floor = rng.choice([1, 5, 20]), rng.choice([0, 10, 35]), rng.choice([1, 2, 3])
    got = calendar_time(events, prices, bench, hold, bps, floor)
    want = _reference_portfolio(events, prices, bench, hold, bps, floor)
    for mine, ref in zip((got.long.returns, got.short.returns, got.long_short), want,
                         strict=True):
        assert mine == pytest.approx(ref, abs=1e-12)


def test_costs_always_hurt_every_leg():
    # Plan: costs are charged against the strategy. Shorts lose when the stock leg looks better.
    rng = random.Random(9)
    bench = {d: 100.0 for d in WEEKDAYS}
    px = {t: {d: 50 * math.exp(rng.gauss(0, 0.02)) for d in WEEKDAYS} for t in "AB"}
    events = [Event("A", WEEKDAYS[0], 1), Event("B", WEEKDAYS[0], -1)]
    free = calendar_time(events, px, bench, 5, 0)
    paid = calendar_time(events, px, bench, 5, 10)
    assert sum(paid.long.returns.values()) == pytest.approx(
        sum(free.long.returns.values()) - 0.002)
    assert sum(paid.long_short.values()) == pytest.approx(sum(free.long_short.values()) - 0.004)


def _world(seed=4):
    rng = random.Random(seed)
    bench = {d: 100 * math.exp(rng.gauss(0, 0.02)) for d in WEEKDAYS}
    px = {d: 50 * math.exp(rng.gauss(0, 0.05)) for d in WEEKDAYS}
    return px, bench


@pytest.mark.parametrize("decision", [WEEKDAYS[10], date(2023, 1, 21)])  # weekday, Saturday
def test_no_price_up_to_and_including_decision_day_matters(decision):
    """The no-lookahead rule: rewriting history the strategy can't trade on changes nothing."""
    px, bench = _world()
    fake = {d: (p * 7 if d <= decision else p) for d, p in px.items()}
    ev = [Event("A", decision, 1)]
    for h in (1, 5, 20):
        assert abnormal_return(fake, bench, decision, h, 1) == abnormal_return(
            px, bench, decision, h, 1)
    assert calendar_time(ev, {"A": fake}, bench).long == calendar_time(
        ev, {"A": px}, bench).long


def test_prices_after_the_holding_window_do_not_matter():
    px, bench = _world()
    entry = 11  # decision on day 10
    fake = {d: (p if i <= entry + 5 else p * 3) for i, (d, p) in enumerate(px.items())}
    assert abnormal_return(fake, bench, WEEKDAYS[10], 5, 1) == abnormal_return(
        px, bench, WEEKDAYS[10], 5, 1)
    ev = [Event("A", WEEKDAYS[10], 1)]
    assert calendar_time(ev, {"A": fake}, bench, hold=5).long == calendar_time(
        ev, {"A": px}, bench, hold=5).long


def test_event_study_by_hand():
    d = WEEKDAYS
    px = dict(zip(d, [10, 20, 22, 33], strict=False))  # entry at 20, then +10%, then +65%
    bench = dict(zip(d, [1, 100, 105, 110], strict=False))
    assert abnormal_return(px, bench, d[0], 1, 1) == pytest.approx(0.10 - 0.05)
    assert abnormal_return(px, bench, d[0], 2, -1) == pytest.approx(-(0.65 - 0.10))
    assert abnormal_return(px, bench, d[0], 3, 1) is None  # would exit past the last price
    # An event counts at the horizons it can reach and is only skipped if it reaches none.
    res = run_event_study([Event("A", d[0], 1), Event("A", d[2], 1)], {"A": px}, bench, (1, 5))
    assert (res.horizons[1].n, res.horizons[5].n) == (1, 0)
    assert res.skipped_out_of_range == [Event("A", d[2], 1)]
    assert set(run_event_study([], {}, bench).horizons) == {1, 5, 20}


def _factors(n, seed=2):
    rng = random.Random(seed)
    return {date(2020, 1, 1) + timedelta(i): Factors(*(rng.gauss(0, 0.01) for _ in range(4)),
                                                     rf=0.0002) for i in range(n)}


def test_alpha_is_annualized_and_excess_of_the_riskfree_rate():
    f = _factors(60)
    rets = {d: 0.001 + 0.5 * x.smb + 2 * x.hml for d, x in f.items()}
    raw = factor_alpha(rets, f, nw_lags=5, excess=False)
    assert raw.alpha_annual == pytest.approx(0.252)
    assert raw.fit.coef[1:] == pytest.approx([0, 0.5, 2, 0], abs=1e-9)  # Mkt, SMB, HML, MOM
    assert factor_alpha(rets, f, nw_lags=5).alpha_annual == pytest.approx(0.252 - 0.0002 * 252)


def test_alpha_uses_newey_west_with_the_given_lag_and_needs_enough_days():
    f = _factors(30)
    rng = random.Random(1)
    rets = {d: rng.gauss(0, 0.01) for d in f}
    days = sorted(f)
    for lag in (0, 20):
        want = ols([rets[d] for d in days], [f[d].loadings() for d in days], nw_lags=lag)
        assert factor_alpha(rets, f, lag, excess=False).alpha_t == want.t[0]
    assert factor_alpha(dict(list(rets.items())[:29]), f, 5) is None
    assert factor_alpha(rets, f, 5, min_days=31) is None


# ---------------------------------------------------------------- placebos
def test_placebo_p_extremes():
    assert PlaceboResult(5.0, [1.0] * 199).p == pytest.approx(1 / 200)  # never exactly zero
    assert PlaceboResult(-5.0, [1.0] * 199).p == 1.0


def test_undefined_reps_are_dropped():
    vals = iter([1.0, None, -1.0, None])
    res = run_placebo([], 0.5, lambda rng: [], lambda evs: next(vals), reps=4)
    assert res.null == [1.0, -1.0] and res.p == pytest.approx(2 / 3)


def test_random_dates_are_trading_days_spread_over_the_year():
    cal = [d for d in WEEKDAYS]
    events = [Event("A", date(2023, 2, 11), 1)] * 400  # a Saturday
    drawn = {e.decision_date for e in random_dates(events, cal, random.Random(0))}
    assert drawn <= set(cal) and len(drawn) > 0.9 * len(cal)


def test_shuffle_really_permutes_and_leaves_dates_alone():
    events = [Event(f"S{i}", WEEKDAYS[i], 1 if i < 5 else -1) for i in range(10)]
    out = [shuffle_directions(events, random.Random(s)) for s in range(30)]
    assert all([(e.ticker, e.decision_date) for e in o] == [
        (e.ticker, e.decision_date) for e in events] for o in out)
    assert len({tuple(e.direction for e in o) for o in out}) > 20


# ---------------------------------------------------------------- dev / holdout
def test_cutoff_day_is_dev_and_next_day_is_holdout():
    # Plan: dev = held on or before 2023-12-31; holdout = held after it. Publish date is moot.
    def h(day):
        return Hearing(str(day), "t", "c", "HOUSE", 118, day, date(2025, 1, 1))
    dev, holdout = split([h(date(2024, 1, 1)), h(date(2023, 12, 31))])
    assert [x.held_on for x in dev] == [date(2023, 12, 31)]
    assert [x.held_on for x in holdout] == [date(2024, 1, 1)]


@pytest.mark.parametrize("first_day, traded", [
    (date(2022, 6, 2), True),  # listed the day after the decision
    (date(2022, 6, 8), True),  # a week later at most
    (date(2022, 6, 9), False),
    (date(2026, 4, 24), False),  # listed years later: nobody could have bought it then
])
def test_a_stock_that_is_not_trading_yet_cannot_be_bought(first_day, traded):
    cal = [d for d in (date(2022, 1, 3) + timedelta(i) for i in range(1700)) if d.weekday() < 5]
    bench = dict.fromkeys(cal, 100.0)
    px = {"NEW": {d: 10.0 + i for i, d in enumerate(d for d in cal if d >= first_day)}}
    event = Event("NEW", date(2022, 6, 1), 1)
    ct = calendar_time([event], px, bench, hold=5)
    study = run_event_study([event], px, bench)
    skipped = [] if traded else [event]
    assert ct.skipped_not_trading == study.skipped_not_trading == skipped
    assert ct.skipped_out_of_range == study.skipped_out_of_range == []
    assert bool(ct.long.returns) == bool(study.horizons[1].n) == traded
    if traded:
        assert min(ct.long.returns) == next(d for d in cal if d > first_day)


def test_a_one_day_halt_delays_entry_and_delisting_is_not_called_not_trading():
    cal = [d for d in (date(2022, 1, 3) + timedelta(i) for i in range(60)) if d.weekday() < 5]
    bench = dict.fromkeys(cal, 100.0)
    halted = {d: 10.0 + i for i, d in enumerate(cal) if i != 6}
    ct = calendar_time([Event("H", cal[5], 1)], {"H": halted}, bench, hold=3)
    assert sorted(ct.long.returns) == cal[8:11]  # bought at the close of day 7
    gone = {d: 10.0 for d in cal[:4]}
    ct = calendar_time([Event("G", cal[5], 1)], {"G": gone}, bench, hold=3)
    assert len(ct.skipped_out_of_range) == 1 and ct.skipped_not_trading == []


def test_late_listing_is_judged_on_market_days_whatever_the_price_order():
    cal = [d for d in (date(2022, 1, 3) + timedelta(i) for i in range(400)) if d.weekday() < 5]
    bench = dict.fromkeys(cal, 100.0)
    decision = date(2022, 6, 1)
    # A stray price on Saturday June 4, then real trading from September, newest first.
    px = {d: 10.0 for d in reversed([date(2022, 6, 4), *(d for d in cal if d.month >= 9)])}
    study = run_event_study([Event("NEW", decision, 1)], {"NEW": px}, bench)
    assert len(study.skipped_not_trading) == 1 and study.skipped_out_of_range == []
    assert abnormal_return(px, bench, decision, 1, 1) is None
    early = {d: 10.0 for d in reversed(cal)}
    study = run_event_study([Event("OLD", decision, 1)], {"OLD": early}, bench)
    assert study.skipped_not_trading == [] and study.horizons[1].n == 1
