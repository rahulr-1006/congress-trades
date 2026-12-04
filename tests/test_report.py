import random
from datetime import date, timedelta

from congress_trades.backtest.event_study import Event, run_event_study
from congress_trades.backtest.report import ctp_report, event_table, primary_leg
from congress_trades.market.factors import Factors

DAYS = [date(2024, 1, 1) + timedelta(days=i) for i in range(160)]


def _world():
    rng = random.Random(5)
    factors = {d: Factors(rng.gauss(0, 0.01), rng.gauss(0, 0.005), rng.gauss(0, 0.005),
                          rng.gauss(0, 0.005), 0.0001) for d in DAYS}
    bench = {d: 100.0 for d in DAYS}
    prices = {}
    for i in range(20):
        drift = 0.002 if i % 2 == 0 else -0.002  # even tickers rise, odd tickers fall
        level, px = 100.0, {}
        for d in DAYS:
            level *= 1 + drift + factors[d].mkt_rf + rng.gauss(0, 0.01)
            px[d] = level
        prices[f"S{i}"] = px
    # Interleaved so long and short positions are open on the same days.
    events = [Event(f"S{i}", DAYS[i * 6], 1 if i % 2 == 0 else -1) for i in range(20)]
    return events, prices, bench, factors


def test_primary_leg():
    assert primary_leg([Event("A", DAYS[0], 1)]) == "long"
    assert primary_leg([Event("A", DAYS[0], -1)]) == "short"
    assert primary_leg([Event("A", DAYS[0], 1), Event("B", DAYS[0], -1)]) == "long-short"


def test_ctp_report_runs_end_to_end_with_placebos():
    events, prices, bench, factors = _world()
    text = ctp_report(events, prices, bench, factors, hold=20, cost_bps=10,
                      placebo_reps=10, seed=1)
    for needle in ("long ", "short ", "long-short", "random-date", "direction-shuffle"):
        assert needle in text
    assert "too few days" not in text


def test_event_table_has_clustered_column():
    events, prices, bench, _ = _world()
    assert "t clust" in event_table(run_event_study(events, prices, bench))
