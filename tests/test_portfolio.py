import random
from datetime import date, timedelta

import pytest

from congress_trades.backtest.event_study import Event
from congress_trades.backtest.portfolio import calendar_time, factor_alpha
from congress_trades.market.factors import Factors

DAYS = [date(2024, 1, 1) + timedelta(days=i) for i in range(30)]
BENCH = {d: 100.0 for d in DAYS}
UP = {d: 100.0 * (1.02**i) for i, d in enumerate(DAYS)}  # +2%/day
FLAT = {d: 50.0 for d in DAYS}
DOWN = {d: 100.0 * (0.99**i) for i, d in enumerate(DAYS)}  # -1%/day
PX = {"UP": UP, "FLAT": FLAT, "DOWN": DOWN}


def test_overlapping_positions_are_equal_weighted_per_day():
    # UP decided day 0 -> entry day 1, earns days 2..4. FLAT decided day 1 -> earns days 3..5.
    res = calendar_time([Event("UP", DAYS[0], 1), Event("FLAT", DAYS[1], 1)], PX, BENCH, hold=3)
    r, n = res.long.returns, res.long.positions
    assert r[DAYS[2]] == pytest.approx(0.02) and n[DAYS[2]] == 1
    assert r[DAYS[3]] == pytest.approx(0.01) and n[DAYS[3]] == 2
    assert r[DAYS[5]] == pytest.approx(0.0) and n[DAYS[5]] == 1
    assert DAYS[1] not in r  # entry day itself earns nothing (no lookahead)
    assert res.long.avg_positions == pytest.approx(6 / 4)


def test_days_without_positions_are_absent():
    res = calendar_time([Event("UP", DAYS[0], 1), Event("UP", DAYS[10], 1)], PX, BENCH, hold=2)
    assert sorted(res.long.returns) == [DAYS[2], DAYS[3], DAYS[12], DAYS[13]]


def test_min_positions_drops_thin_days():
    # UP alone on day 2, UP + FLAT on days 3-4, FLAT alone on day 5.
    events = [Event("UP", DAYS[0], 1), Event("FLAT", DAYS[1], 1)]
    res = calendar_time(events, PX, BENCH, hold=3, min_positions=2)
    assert sorted(res.long.returns) == [DAYS[3], DAYS[4]]
    assert set(res.long.positions.values()) == {2}


def test_costs_charged_on_entry_and_exit_days():
    res = calendar_time([Event("FLAT", DAYS[0], 1)], PX, BENCH, hold=3, cost_bps=10)
    assert res.long.series() == pytest.approx([-0.001, 0.0, -0.001])
    one_day = calendar_time([Event("FLAT", DAYS[0], 1)], PX, BENCH, hold=1, cost_bps=10)
    assert one_day.long.series() == pytest.approx([-0.002])


def test_short_leg_holds_raw_returns_and_costs_raise_them():
    res = calendar_time([Event("DOWN", DAYS[0], -1)], PX, BENCH, hold=2, cost_bps=10)
    assert res.short.series() == pytest.approx([-0.01 + 0.001, -0.01 + 0.001])
    assert res.long.returns == {}


def test_long_short_only_on_days_both_legs_are_open():
    events = [Event("UP", DAYS[0], 1), Event("DOWN", DAYS[1], -1)]
    res = calendar_time(events, PX, BENCH, hold=2)
    # Long earns days 2,3; short earns days 3,4; overlap is day 3.
    assert res.long_short == pytest.approx({DAYS[3]: 0.02 - (-0.01)})


def test_skips_missing_prices_and_too_recent_events():
    # Decided on the 2nd-to-last day -> enters on the last day -> no return days: skipped.
    # Decided on the 3rd-to-last day -> hold truncated to the one remaining day.
    events = [Event("GONE", DAYS[0], 1), Event("UP", DAYS[-2], 1), Event("UP", DAYS[-3], 1)]
    res = calendar_time(events, PX, BENCH, hold=5)
    assert [e.ticker for e in res.skipped_no_prices] == ["GONE"]
    assert res.skipped_out_of_range == [events[1]]
    assert sorted(res.long.returns) == [DAYS[-1]]


def test_factor_alpha_recovers_planted_alpha():
    rng = random.Random(3)
    days = [date(2020, 1, 1) + timedelta(days=i) for i in range(500)]
    factors = {d: Factors(rng.gauss(0, 0.01), rng.gauss(0, 0.005), rng.gauss(0, 0.005),
                          rng.gauss(0, 0.005), 0.0001) for d in days}
    rets = {d: 0.0001 + 0.0004 + 1.2 * f.mkt_rf - 0.3 * f.mom for d, f in factors.items()}
    res = factor_alpha(rets, factors, nw_lags=5)
    assert res.alpha_annual == pytest.approx(0.0004 * 252)
    assert res.fit.coef[1:] == pytest.approx([1.2, 0.0, 0.0, -0.3], abs=1e-9)
    assert (res.days, res.start, res.end) == (500, days[0], days[-1])


def test_factor_alpha_clips_to_factor_coverage_and_needs_min_days():
    factors = {DAYS[0]: Factors(0, 0, 0, 0, 0)}
    assert factor_alpha({d: 0.01 for d in DAYS}, factors, nw_lags=1) is None
