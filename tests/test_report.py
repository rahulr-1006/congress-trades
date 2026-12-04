import random
from datetime import date, timedelta

from congress_trades.backtest.event_study import Event, run_event_study
from congress_trades.backtest.report import ctp_report, event_table, grid_report, primary_leg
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


def test_grid_report_has_one_holm_row_per_timing_hold_leg():
    events, prices, bench, factors = _world()
    late = [Event(e.ticker, e.decision_date + timedelta(days=3), e.direction) for e in events]
    text = grid_report({"held": events, "published": late}, prices, bench, factors,
                       holds=(5, 20), cost_bps=10)
    rows = [ln.split() for ln in text.splitlines() if ln.startswith(("held", "published"))]
    # 2 timings × 2 holds × 3 legs, except long-short at hold 5: events alternate direction
    # every 6 days, so 5-day long and short windows rarely overlap (< 30 days) and the
    # cell is dropped rather than fitted on too little data.
    assert {(r[0], r[1], r[2]) for r in rows if r[2] == "long-short"} == {
        ("held", "20", "long-short"), ("published", "20", "long-short")}
    assert len(rows) == 10
    assert "Holm across 10 tests" in text
    assert all(float(r[-1]) >= float(r[-2]) for r in rows)  # Holm p >= raw p


def test_event_table_has_clustered_column():
    events, prices, bench, _ = _world()
    assert "t clust" in event_table(run_event_study(events, prices, bench))
