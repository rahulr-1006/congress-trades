"""Behaviours that mutation testing showed no other test would notice breaking.

The *choice* of what to test here came from surviving mutants (scripts/mutation_test.py). The
expected values did not: they are worked out by hand or follow from the docs.
"""

import json
import math
import random
from datetime import date, timedelta

import pytest

from congress_trades.backtest import report
from congress_trades.backtest.event_study import Event, abnormal_return
from congress_trades.backtest.portfolio import calendar_time, factor_alpha
from congress_trades.backtest.stats import ols
from congress_trades.ingest.hearings import build_hearing, parse_committee, parse_statements
from congress_trades.ingest.people import parse_witness
from congress_trades.llm.tasks import format_statement, parse_json, split_combined
from congress_trades.market.factors import Factors
from congress_trades.market.tickers import Listing, MentionIndex
from congress_trades.models import Hearing, Statement
from congress_trades.signals.scoring import llm_direction, llm_v0
from congress_trades.store import Store
from congress_trades.training import dataset
from congress_trades.training.evaluate import Agreement

DAYS = [date(2024, 1, 1) + timedelta(days=i) for i in range(80)]


def _shuffled(d, seed=0):
    items = list(d.items())
    random.Random(seed).shuffle(items)
    return dict(items)


# ---------------------------------------------------------------- backtest
def test_results_do_not_depend_on_the_order_rows_come_back_from_sqlite():
    rng = random.Random(1)
    px = {d: 100 * math.exp(rng.gauss(0, 0.03)) for d in DAYS}
    bench = {d: 100 * math.exp(rng.gauss(0, 0.01)) for d in DAYS}
    f = {d: Factors(*(rng.gauss(0, 0.01) for _ in range(5))) for d in DAYS}
    ev = [Event("A", DAYS[3], 1)]
    mixed_px, mixed_bench = _shuffled(px), _shuffled(bench, 1)
    assert abnormal_return(mixed_px, mixed_bench, DAYS[3], 5, 1) == abnormal_return(
        px, bench, DAYS[3], 5, 1)
    a, b = (calendar_time(ev, {"A": p}, bn, hold=60).long for p, bn in
            ((px, bench), (mixed_px, mixed_bench)))
    assert a == b and a.series() == [a.returns[d] for d in sorted(a.returns)]
    fits = [factor_alpha(r, f, nw_lags=10).fit for r in (a.returns, _shuffled(a.returns, 2))]
    assert fits[0] == fits[1]
    text = [report.ctp_report(ev, {"A": p}, bn, f, 60, 10, placebo_reps=5) for p, bn in
            ((px, bench), (mixed_px, mixed_bench))]
    assert text[0] == text[1]


def test_days_the_benchmark_did_not_trade_are_not_trading_days():
    px = dict(zip(DAYS, [10, 10, 99, 11, 12], strict=False))
    bench = {d: 100.0 for d in DAYS[:5] if d != DAYS[2]}
    assert abnormal_return(px, bench, DAYS[0], 1, 1) == pytest.approx(0.10)


def test_newey_west_uses_every_lag_the_sample_allows():
    # Residuals -1.5 -.5 .5 1.5. Autocovariance sums: 5, 1.25, -1.5, -2.25.
    # Bartlett weights for L=3: 3/4, 1/2, 1/4 -> 5 + 2(.9375 - .75 - .5625) = 4.25
    fit = ols([1.0, 2.0, 3.0, 4.0], [[], [], [], []], nw_lags=3)
    assert fit.se[0] == pytest.approx(math.sqrt(4.25 / 16))


def test_constant_series_fits_without_dividing_by_zero():
    fit = ols([2.0] * 6, [[float(i)] for i in (0, 1, 0, 1, 1, 0)])
    assert fit.coef == pytest.approx([2.0, 0.0]) and fit.r2 == 0
    flat = ols([0.0] * 6, [[float(i)] for i in (0, 1, 0, 1, 1, 0)])
    assert flat.t == [0, 0] and flat.p == [1, 1]


def test_report_columns_line_up_with_the_carhart_factors_and_skips_are_counted():
    rng = random.Random(4)
    f = {d: Factors(*(rng.gauss(0, 0.01) for _ in range(4)), rf=0.0) for d in DAYS}
    px, level = {}, 100.0
    for d in DAYS:
        level *= 1 + 0.4 * f[d].mkt_rf + 0.1 * f[d].smb + 0.2 * f[d].hml + 0.3 * f[d].mom
        px[d] = level
    events = [Event("A", DAYS[0], 1), Event("GONE", DAYS[0], 1), Event("A", DAYS[-1], 1),
              Event("A", DAYS[-1], 1)]
    text = report.ctp_report(events, {"A": px}, {d: 1.0 for d in DAYS}, f, 60, 0)
    row = next(ln.split() for ln in text.splitlines() if ln.startswith("long "))
    assert row[6:10] == ["0.40", "0.10", "0.20", "0.30"]  # Mkt, SMB, HML, MOM
    assert "1 no price data" in text and "2 too recent" in text and "25% of events" in text
    assert f"factor data ends {DAYS[-1]}" in text
    assert "too few days" in next(ln for ln in text.splitlines() if ln.startswith("short "))


def test_grid_and_placebo_say_so_when_there_is_too_little_data():
    f = {d: Factors(0.0, 0.0, 0.0, 0.0, 0.0) for d in DAYS}
    px, bench = {"A": {d: 1.0 for d in DAYS}}, {d: 1.0 for d in DAYS}
    ev = [Event("A", DAYS[0], 1)]
    assert "no cell had enough days" in report.grid_report({"held": ev}, px, bench, f, (1,), 0)
    assert "placebo: skipped" in report.ctp_report(ev, px, bench, f, 1, 0, placebo_reps=3)


# ---------------------------------------------------------------- scoring
def test_direction_needs_the_policy_signal_flag():
    sentiment = {"sentiment": {"score": -0.8}}
    unflagged = {"signal": {"policy_signal": False, "direction": "positive"}, **sentiment}
    assert llm_direction(unflagged) == -1  # falls back to sentiment


NAMES = MentionIndex([Listing("GOOGL", "Alphabet Inc. - Class A Common Stock", "Q"),
                      Listing("GOOG", "Alphabet Inc. - Class C Capital Stock", "Q"),
                      Listing("META", "Meta Platforms, Inc. - Class A Common Stock", "Q")])


@pytest.mark.parametrize("text, said, expected", [
    ("Google did this.", "GOOGL", "GOOGL"),
    ("Google did this.", "GOOG", "GOOGL"),
    ("Facebook did this.", "FB", "META"),
])
def test_grounding_is_by_company(text, said, expected):
    # README: LLM tickers count "if the deterministic pre-filter also found that company".
    h = Hearing("P", "t", "c", "HOUSE", 118, date(2023, 1, 2))
    st = Statement("P", 0, "Mr. X", text)
    out = {("P", 0): {"combined": {"tickers": [said], "policy_signal": True,
                                   "direction": "negative"}}}
    assert [e.ticker for e in llm_v0([(h, st)], out, NAMES, "held")] == [expected]


# ---------------------------------------------------------------- student-vs-teacher metrics
def test_agreement_metrics_against_a_hand_counted_table():
    def label(tickers, stance, direction, flag):
        return {"tickers": tickers, "stance": stance, "direction": direction,
                "policy_signal": flag}
    a = Agreement(latencies_ms=[50, 10, 30, 20, 40])
    a.add(label(["A", "B"], "hostile", "negative", True), label(["a"], "hostile", "none", True))
    a.add(label(["C"], "neutral", "none", False), label(["D", "E"], "mixed", "none", True))
    a.add(label([], "neutral", "none", True), label([], "neutral", "none", False))
    a.add(label(["F"], "hostile", "negative", True), label(["F"], "neutral", "negative", True))
    a.add(label(["G"], "hostile", "negative", True), None)
    s = a.summary()
    # Tickers: hits A F; wrong D E; missed B C G.
    assert s["ticker_precision"] == 2 / 4 and s["ticker_recall"] == 2 / 5
    assert s["ticker_f1"] == pytest.approx(2 * 0.5 * 0.4 / 0.9)
    # Flags: hits 1, 4; false alarm 2; missed 3 and the invalid 5.
    assert s["signal_f1"] == pytest.approx(2 * 2 / (2 * 2 + 1 + 2))
    assert (s["stance_acc"], s["direction_acc"]) == (2 / 5, 3 / 5)
    assert s["valid_json"] == pytest.approx(4 / 5) and s["p50_ms"] == 30
    empty = Agreement().summary()
    assert (empty["n"], empty["stance_acc"], empty["valid_json"], empty["p50_ms"]) == (0, 0, 0, 0)


def test_candidates_start_at_exactly_two_hundred_characters():
    store = Store()
    index = MentionIndex([Listing("KR", "Kroger Company (The) Common Stock", "N")])
    texts = [("Kroger " + "x" * 300)[:n] for n in (199, 200)]
    store.save_hearing(Hearing("P", "t", "c", "HOUSE", 118, date(2023, 1, 1)),
                       [Statement("P", i, "Mr. A", t) for i, t in enumerate(texts)], "")
    assert [st.seq for _, st in dataset.candidates(store, index)] == [1]


# ---------------------------------------------------------------- parsing
def test_model_output_must_contain_an_object():
    for text in ("no json", "only { open", "only } close", ""):
        with pytest.raises(ValueError):
            parse_json(text, ())
    assert parse_json('note: {"a": {"b": 1}} done', ("a",)) == {"a": {"b": 1}}


def test_prompt_truncates_long_statements_and_split_fills_defaults():
    h = Hearing("P", "t", "c", "HOUSE", 118, date(2023, 1, 2))
    body = format_statement(h, Statement("P", 0, "x", "y" * 7000)).split("Statement:\n")[1]
    assert body == "y" * 6000
    parts = split_combined({})
    assert parts["entities"] == {"companies": [], "tickers": [], "sectors": []}
    assert parts["sentiment"]["score"] == 0


def test_mods_timestamps_and_missing_fields():
    meta = {"title": "t", "held_dates": ["2023-05-01T10:00:00Z"], "date_issued": "2023-05-09",
            "date_ingested": "2023-08-01T01:02:03Z", "chamber": "HOUSE", "congress": "",
            "committees": []}
    h = build_hearing("P", meta, "")
    assert (h.held_on, h.published_on, h.congress) == (date(2023, 5, 1), date(2023, 8, 1), 0)


def test_transcript_edges():
    text = "Title page\n    Mr. Hill. One\n    more line.\n[Whereupon, done]\nAppendix Pfizer\n"
    assert parse_statements("P", text) == [Statement("P", 0, "Mr. Hill", "One more line.")]
    assert parse_statements("P", "no speakers at all") == []
    assert parse_committee("COMMITTEE ON FINANCE\nSUBCOMMITTEE ON TAXATION AND\nIRS OVERSIGHT") \
        == "Subcommittee On Taxation And Irs Oversight"


def test_witness_with_only_a_name():
    w = parse_witness("Jane Doe")
    assert (w.name, w.description) == ("Jane Doe", "")
    assert parse_witness("Dr. Cher").name == "Cher"


def test_company_names_are_matched_whole_up_to_five_words():
    rows = [Listing("LONG", "Alpha Zorvex Beta Quandrel Gamma Corp. - Common Stock", "Q"),
            Listing("SIX", "Alphb Zorvex Beta Quandrel Gamma Delta Corp. - Common Stock", "Q"),
            Listing("FOUR", "Zorv Inc. - Common Stock", "Q"),
            Listing("TINY", "Zor Inc. - Common Stock", "Q"),
            Listing("BOTH", "Zorvex Quandrel Inc. - Common Stock", "Q"),
            Listing("NONE", "Inc. - Common Stock", "Q")]
    idx = MentionIndex(rows)
    assert idx.find("Alpha Zorvex Beta Quandrel Gamma spoke.").keys() == {"LONG"}
    assert idx.find("Alphb Zorvex Beta Quandrel Gamma Delta spoke.") == {}
    assert idx.find("We saw Zorv there.") == {"FOUR": "Zorv"}
    assert idx.find("We saw Zor there.") == {}  # three letters: too ambiguous
    assert idx.find("so Zorvex Quandrel") == {"BOTH": "Zorvex Quandrel"}  # ends the text


def test_labels_keep_non_ascii_text_readable(tmp_path):
    store = Store()
    st = Statement("P", 0, "Ms. Barragán", "Kroger " + "ñ" * 250)
    store.save_hearing(Hearing("P", "t", "c", "HOUSE", 118, date(2023, 1, 1)), [st], "")
    store.log_output(st, "combined", "t.gguf", {"tickers": ["KR"], "summary": "ñ"})
    index = MentionIndex([Listing("KR", "Kroger Company (The) Common Stock", "N")])
    dataset.build(store, index, "t.gguf", tmp_path / "a" / "b", valid_frac=0.0)
    line = (tmp_path / "a" / "b" / "train.jsonl").read_text().splitlines()[0]
    assert "Barragán" in line and json.loads(line)["messages"][2]["content"].count("ñ") == 1


def test_teacher_labels_are_grounded_by_company():
    label = {"tickers": ["FB", "GOOG", "MSFT"], "stance": "neutral"}
    found = NAMES.find("Facebook and Google did this.")
    assert dataset.clean_label(label, found, NAMES.canonical)["tickers"] == ["META", "GOOGL"]
