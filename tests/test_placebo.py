import random
from datetime import date, timedelta

from congress_trades.backtest.event_study import Event, run_event_study
from congress_trades.backtest.placebo import (
    PlaceboResult,
    random_dates,
    run_placebo,
    shuffle_directions,
)

CAL = [date(2023, 12, 1) + timedelta(days=i) for i in range(120)]


def test_random_dates_stay_in_the_same_year_and_keep_ticker_direction():
    events = [Event("A", date(2023, 12, 5), 1), Event("B", date(2024, 2, 1), -1),
              Event("C", date(2019, 1, 1), 1)]  # year not in calendar: left as is
    out = random_dates(events, CAL, random.Random(0))
    assert out[0].decision_date.year == 2023 and out[1].decision_date.year == 2024
    assert out[2] == events[2]
    assert [(e.ticker, e.direction) for e in out] == [("A", 1), ("B", -1), ("C", 1)]


def test_shuffle_keeps_long_short_mix():
    events = [Event(t, CAL[0], d) for t, d in zip("ABCDE", [1, 1, 1, -1, -1], strict=True)]
    out = shuffle_directions(events, random.Random(1))
    assert sorted(e.direction for e in out) == [-1, -1, 1, 1, 1]
    assert [e.ticker for e in out] == list("ABCDE")


def test_p_value_counts_ties_and_adds_one():
    assert PlaceboResult(1.0, [0.0, 1.0, 2.0, 0.5]).p == (1 + 2) / 5


def _planted_world():
    # Stocks 0-9 rise 1%/day, stocks 10-19 fall 1%/day, benchmark flat. A perfect signal
    # longs the risers and shorts the fallers.
    bench = {d: 100.0 for d in CAL}
    px = {f"S{i}": {d: 100.0 * ((1.01 if i < 10 else 0.99) ** k) for k, d in enumerate(CAL)}
          for i in range(20)}
    events = [Event(f"S{i}", CAL[i * 3], 1 if i < 10 else -1) for i in range(20)]
    return events, px, bench


def _mean_car(px, bench):
    def stat(evs):
        s = run_event_study(evs, px, bench, horizons=(5,)).horizons[5]
        return s.mean if s.n else None
    return stat


def test_planted_signal_beats_direction_shuffle_and_is_deterministic():
    events, px, bench = _planted_world()
    stat = _mean_car(px, bench)

    def run(seed):
        return run_placebo(events, stat(events), lambda rng: shuffle_directions(events, rng),
                           stat, 50, seed)

    res = run(7)
    assert res.p == 1 / 51  # no shuffle matches a perfect signal
    assert res.null == run(7).null  # same seed, same draws


def test_random_dates_cannot_fake_a_signal_that_is_only_ticker_selection():
    # Every stock trends all period, so moving dates keeps the same CAR: p should be large.
    events, px, bench = _planted_world()
    stat = _mean_car(px, bench)
    res = run_placebo(events, stat(events), lambda rng: random_dates(events, CAL, rng), stat,
                      50, 3)
    assert res.p > 0.2
