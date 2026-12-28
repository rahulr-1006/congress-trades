"""`congress-trades validate`, end to end, on a synthetic market with a known answer.

This command produced every number in docs/BACKTEST_PLAN.md. The world below is built so the
right output follows from arithmetic: each stock's daily return is exactly
``rf + beta * market + alpha``, so the report must print that alpha back.
"""

import io
import random
import zipfile
from datetime import date, timedelta

import pytest

from congress_trades import cli
from congress_trades.backtest import report
from congress_trades.backtest.event_study import Event
from congress_trades.market.factors import FF3_ZIP, MOM_ZIP
from congress_trades.market.tickers import Listing
from congress_trades.models import Hearing, Statement
from congress_trades.store import Store

HELD, PUBLISHED = date(2023, 3, 1), date(2023, 6, 1)
CAL = [d for d in (date(2023, 1, 2) + timedelta(i) for i in range(560)) if d.weekday() < 5]
LONGS = {f"L{c.upper()}": f"Zorvex{c}" for c in "abcdefghijkl"}  # 12 names no dictionary contains
SHORTS = {f"S{c.upper()}": f"Quandrel{c}" for c in "abcdefghijkl"}
RF = 0.0002
ALPHA = {"L": 0.0005, "S": -0.0003}  # per day
MODEL = "good.gguf"


def _zip(text):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("f.csv", text)
    return buf.getvalue()


def _save_hearing(store, pid, held, published, out, model=MODEL):
    st = Statement(pid, 0, "Mr. Doe", " and ".join([*LONGS.values(), *SHORTS.values()]) + ".")
    bear = Statement(pid, 1, "Mr. Doe", "We discussed " + " and ".join(SHORTS.values()) + ".")
    bull = Statement(pid, 2, "Mr. Doe", "We discussed " + " and ".join(LONGS.values()) + ".")
    store.save_hearing(Hearing(pid, "t", "c", "HOUSE", 118, held, published), [st, bear, bull], "")
    if out:
        for s, tickers, direction in ((bear, SHORTS, "negative"), (bull, LONGS, "positive")):
            store.log_output(s, "combined", model, {
                "tickers": [*tickers, "ZZZZ"], "policy_signal": True, "direction": direction,
                "stance": "neutral", "score": 0.0})


@pytest.fixture
def db(tmp_path):
    rng = random.Random(0)
    path = tmp_path / "t.db"
    store = Store(path)
    f = {d: [round(rng.gauss(0, 1), 2) for _ in range(4)] for d in CAL}  # percent
    (tmp_path / "factors").mkdir()
    (tmp_path / "factors" / FF3_ZIP).write_bytes(_zip(",Mkt-RF,SMB,HML,RF\n" + "".join(
        f"{d:%Y%m%d},{v[0]},{v[1]},{v[2]},{RF * 100}\n" for d, v in f.items())))
    (tmp_path / "factors" / MOM_ZIP).write_bytes(_zip(",Mom\n" + "".join(
        f"{d:%Y%m%d},{v[3]}\n" for d, v in f.items())))

    def save(symbol, daily):
        px, level = {}, 100.0
        for d in CAL:
            level *= 1 + daily(d)
            px[d] = level
        store.save_prices(symbol, px, date(2022, 1, 1), date(2025, 12, 31))

    save("SPY", lambda d: 0.0)
    for sym in [*LONGS, *SHORTS]:
        # A +50% jump ON the publish date: unreachable, because entry is the next close.
        save(sym, lambda d, s=sym: 0.5 if d == PUBLISHED else
             RF + 1.2 * f[d][0] / 100 + ALPHA[s[0]])
    store.save_listings(Listing(s, f"{n} Corp. - Common Stock", "Q")
                        for s, n in {**LONGS, **SHORTS}.items())
    _save_hearing(store, "CHRG-dev", HELD, PUBLISHED, out=True)
    return path


def run(db, capsys, *args):
    code = cli.main(["--db", str(db), "validate", *args])
    return code, capsys.readouterr().out


def rows(text):
    return {ln.split()[0]: ln.split() for ln in text.splitlines()
            if ln.split() and ln.split()[0] in ("long", "short", "long-short") and "%" in ln}


LLM = ("--scorer", "llm", "--model", MODEL, "--hold", "40")


def test_report_recovers_the_planted_alphas(db, capsys):
    code, out = run(db, capsys, *LLM)
    r = rows(out)
    assert code == 0
    assert "events=24" in out and "hearings=1" in out
    # days, average positions, gross alpha per year = daily alpha x 252
    assert r["long"][1:4] == ["40", "12.0", "12.6%"]
    assert r["short"][1:4] == ["40", "12.0", "-7.6%"]
    assert r["long-short"][1:4] == ["40", "-", "20.2%"]
    # Net: 10 bps on 2 of 40 days per leg, always against the strategy.
    net = {k: float(v[4].rstrip("%")) for k, v in r.items()}
    assert net["long"] < 12.6 and net["short"] > -7.6 and net["long-short"] < 20.2
    assert float(r["long"][6]) == pytest.approx(1.2, abs=0.02)  # market beta
    assert float(r["long-short"][6]) == pytest.approx(0.0, abs=0.02)


def test_costs_are_the_cli_flag(db, capsys):
    _, out = run(db, capsys, *LLM, "--cost-bps", "0")
    assert {k: (v[3], v[4]) for k, v in rows(out).items()} == {
        "long": ("12.6%", "12.6%"), "short": ("-7.6%", "-7.6%"),
        "long-short": ("20.2%", "20.2%")}


def test_contrarian_swaps_the_legs(db, capsys):
    _, out = run(db, capsys, *LLM, "--contrarian")
    r = rows(out)
    assert "(contrarian)" in out
    assert (r["long"][3], r["short"][3], r["long-short"][3]) == ("-7.6%", "12.6%", "-20.2%")


def test_held_timing_trades_from_the_hearing_date(db, capsys):
    # 40 days from March 1 ends before the June 1 jump; 70 days runs through it.
    _, out = run(db, capsys, *LLM, "--timing", "held")
    assert rows(out)["long"][3] == "12.6%"
    _, out = run(db, capsys, *LLM[:-1], "70", "--timing", "held")
    assert rows(out)["long"][3] != "12.6%"


def test_baseline_is_long_every_mentioned_company(db, capsys):
    _, out = run(db, capsys, "--hold", "40")
    assert "scorer=baseline" in out and "events=24" in out
    assert rows(out).keys() == {"long"}
    assert rows(out)["long"][2:4] == ["24.0", "2.5%"]  # mean of +5 and -3 bps, x 252


def test_min_positions_default_is_the_amended_ten(db, capsys):
    store = Store(db)
    store.save_listings(Listing(s, f"{n} Corp. - Common Stock", "Q")
                        for s, n in list(LONGS.items())[:9])
    _, out = run(db, capsys, "--hold", "40")
    assert rows(out) == {} and ">= 10 positions" in out
    _, out = run(db, capsys, "--hold", "40", "--min-positions", "9")
    assert rows(out)["long"][2] == "9.0"


def test_outputs_of_other_models_are_ignored(db, capsys):
    code, out = run(db, capsys, "--scorer", "llm", "--model", "absent.gguf")
    assert code == 1 and "No events generated" in out


def test_dev_split_never_sees_holdout_hearings(db, capsys):
    _save_hearing(Store(db), "CHRG-new", date(2024, 1, 2), date(2024, 2, 1), out=True)
    _, dev = run(db, capsys, *LLM)
    assert "hearings=1 events=24" in dev and "WARNING" not in dev
    _, hold = run(db, capsys, *LLM, "--split", "holdout")
    assert "hearings=1 events=24" in hold and "WARNING: evaluating on the holdout" in hold
    _, both = run(db, capsys, *LLM, "--split", "all")
    assert "hearings=2 events=48" in both and "WARNING" in both


def test_direction_shuffle_and_random_date_placebos(db, capsys):
    _, out = run(db, capsys, *LLM, "--placebo", "19", "--cost-bps", "0")
    p = {ln.split()[0]: float(ln.split()[3]) for ln in out.splitlines() if " p = " in ln}
    # Every long really has the higher alpha, so no relabelling can match it.
    assert p["direction-shuffle"] == pytest.approx(1 / 20)
    assert set(p) == {"direction-shuffle", "random-date"}
    # Baseline has one direction only: nothing to shuffle.
    _, out = run(db, capsys, "--hold", "40", "--placebo", "5")
    assert "direction-shuffle" not in out and "random-date" in out


def test_event_method_reports_market_adjusted_returns(db, capsys):
    _, out = run(db, capsys, *LLM[:4], "--method", "event")
    table = [ln.split() for ln in out.splitlines() if ln.split() and ln.split()[0] in
             ("1d", "5d", "20d")]
    assert [(r[0], r[1]) for r in table] == [("1d", "24"), ("5d", "24"), ("20d", "24")]
    # SPY is flat. Long and short market exposure cancel in day 1's mean: (5 + 3) / 2 = 4 bps.
    assert table[0][2] == "0.04%"
    assert "0 no price data" in out


def test_grid_covers_the_preregistered_cells(db, capsys):
    for i in range(1, 9):  # enough hearings that 5-day windows fill 30+ days
        _save_hearing(Store(db), f"CHRG-dev{i}", HELD + timedelta(7 * i),
                      PUBLISHED + timedelta(7 * i), out=True)
    code, out = run(db, capsys, *LLM[:4], "--grid")
    cells = [ln.split() for ln in out.splitlines() if ln.startswith(("held ", "published "))]
    assert code == 0
    assert {(c[0], c[1]) for c in cells} >= {(t, h) for t in ("held", "published")
                                             for h in ("5", "20")}
    assert f"Holm across {len(cells)} tests" in out
    held20 = {c[2]: c for c in cells if c[:2] == ["held", "20"]}
    assert set(held20) == {"long", "short", "long-short"}


def test_preregistered_defaults():
    # BACKTEST_PLAN.md "Primary hypothesis" and the 2026-12-04 amendment.
    a = cli.build_parser().parse_args(["validate"])
    assert (a.timing, a.split, a.hold, a.cost_bps, a.method, a.benchmark) == (
        "published", "dev", 20, 10.0, "ctp", "SPY")
    assert (a.min_positions, a.sentiment_threshold, a.seed) == (10, 0.5, 0)
    assert not a.contrarian and not a.grid


def test_market_committees_match_the_plan():
    assert {"Financial Services", "Banking", "Energy and Commerce", "Armed Services"} <= set(
        cli.MARKET_COMMITTEES)


def test_short_only_placebo_treats_lower_stock_returns_as_better():
    """For a short-only signal "as good as observed" means the stocks fell at least as much."""
    rng = random.Random(3)
    f = {d: report.Factors(*(rng.gauss(0, 0.01) for _ in range(4)), rf=0.0) for d in CAL}
    bench = {d: 100.0 for d in CAL}
    px, level = {}, 100.0
    for i, d in enumerate(CAL):  # falls only in days 101-140, right after the signal
        level *= 1 + (-0.01 if 101 < i <= 141 else 0.0) + rng.gauss(0, 1e-4)
        px[d] = level
    text = report.ctp_report([Event("A", CAL[100], -1)], {"A": px}, bench, f, hold=40,
                             cost_bps=0, placebo_reps=39)
    p = float(next(ln for ln in text.splitlines() if "random-date" in ln).split()[3])
    assert p <= 0.05


def test_a_leg_that_only_earns_the_riskfree_rate_has_no_sharpe():
    rng = random.Random(3)
    f = {d: report.Factors(*(rng.gauss(0, 0.01) for _ in range(4)), rf=0.0002) for d in CAL}
    px, level = {}, 100.0
    for i, d in enumerate(CAL):
        level *= 1 + 0.0002 + (1e-4 if i % 2 else -1e-4)
        px[d] = level
    text = report.ctp_report([Event("A", CAL[0], 1)], {"A": px}, {d: 1.0 for d in CAL}, f,
                             hold=40, cost_bps=0)
    assert abs(float(rows(text)["long"][-2])) < 1


def test_sharpe_is_excess_for_legs_raw_for_the_spread_and_stops_with_the_factor_data():
    # A earns +3/-1 bps on alternate days, B -1/+1, and cash 1 bp. Over 40 days (ddof=1):
    # A - cash = +2/-2 -> mean 0; B - cash = -2/0 -> mean -1, sd sqrt(40/39);
    # A - B = +4/-2 -> mean 1, sd 3 * sqrt(40/39).
    rng = random.Random(3)
    f = {d: report.Factors(*(rng.gauss(0, 0.01) for _ in range(4)), rf=0.0001) for d in CAL[:42]}
    px = {"A": {}, "B": {}}
    for sym, (odd, even) in {"A": (3e-4, -1e-4), "B": (-1e-4, 1e-4)}.items():
        level = 100.0
        for i, d in enumerate(CAL):
            # A wild stretch after the factor data ends must not count.
            level *= 1 + (0.2 if i >= 42 else odd if i % 2 else even)
            px[sym][d] = level
    events = [Event("A", CAL[0], 1), Event("B", CAL[0], -1)]
    text = report.ctp_report(events, px, {d: 1.0 for d in CAL}, f, hold=60, cost_bps=0)
    got = {k: float(v[-2]) for k, v in rows(text).items()}
    unit = (252 * 39 / 40) ** 0.5
    assert got == pytest.approx({"long": 0.0, "short": -unit, "long-short": unit / 3}, abs=0.01)
