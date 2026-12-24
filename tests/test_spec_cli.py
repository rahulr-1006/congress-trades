"""CLI commands run through ``main([...])``, with a fake model and no network."""

import json
import urllib.error
from datetime import date

import pytest

import congress_trades.llm as llm
from congress_trades import cli
from congress_trades.ingest.people import Participant
from congress_trades.market.tickers import Listing
from congress_trades.models import Filing, Hearing, Statement
from congress_trades.signals.scoring import llm_direction, llm_v0, mention_baseline
from congress_trades.store import Store
from congress_trades.training import dataset

PAD = " This matters a great deal to the committee and to everyone here today." * 4
NVDA = Listing("NVDA", "NVIDIA Corporation - Common Stock", "Q")
KR = Listing("KR", "Kroger Company (The) Common Stock", "N")
GOOD = {"companies": ["Nvidia"], "tickers": ["NVDA", "MSFT"], "sectors": [], "stance": "hostile",
        "score": -0.9, "policy_signal": True, "signal_type": "trade", "direction": "negative",
        "summary": "s"}


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "t.db"
    store = Store(path)
    store.save_listings([NVDA, KR])
    for pid, held in (("DEV", date(2023, 3, 1)), ("HOLD", date(2024, 3, 1))):
        store.save_hearing(Hearing(pid, "Chips", "Commerce", "HOUSE", 118, held, held), [
            Statement(pid, 0, "Mr. Kroger", "Nvidia sells chips." + PAD),
            Statement(pid, 1, "Ms. B", "Nothing relevant." + PAD),
            Statement(pid, 2, "Ms. B", "Nvidia, briefly."),
            Statement(pid, 3, "Ms. B", "As Kroger said, chips." + PAD),  # the speaker, not KR
            Statement(pid, 4, "Mr. C", "Nvidia again." + PAD),
        ], "raw")
        store.save_participants(pid, [Participant("Pat Kroger", "member", "K1", "D", "OH", "H")])
    return path


@pytest.fixture
def engine(monkeypatch):
    """Stands in for llama.cpp. ``replies`` overrides the default answer, call by call."""
    class Fake:
        calls, replies, made = [], [], []

        def __init__(self, path, **kw):
            self.made.append((path, kw))
            self.last_usage = {"prompt_tokens": 10, "completion_tokens": 5}
            self.last_timing = None

        def chat(self, system, user, *, max_tokens=1024, schema=None):
            self.calls.append((user, schema))
            return self.replies.pop(0) if self.replies else json.dumps(GOOD)

    monkeypatch.setattr(llm, "LlamaCppEngine", Fake)
    return Fake


def main(db, *args):
    return cli.main(["--db", str(db), *args])


def logged(db):
    return {(r["package_id"], r["seq"], r["task"], r["model"])
            for r in Store(db).conn.execute("SELECT * FROM model_outputs")}


def test_extract_sends_only_long_statements_that_mention_a_company(db, engine, capsys):
    assert main(db, "extract", "DEV", "--model", "m/x.gguf", "--tasks", "combined") == 0
    assert logged(db) == {("DEV", 0, "combined", "x.gguf"), ("DEV", 4, "combined", "x.gguf")}
    assert engine.made[0][0] == "m/x.gguf"
    [first, _] = Store(db).latency_rows()
    assert first["prompt_tokens"] == 10 and first["latency_ms"] > 0


def test_extract_resumes_and_retries_only_invalid_output(db, engine, capsys):
    engine.replies = ["not json"]
    cmd = ("extract", "DEV", "--model", "x.gguf", "--tasks", "combined")
    main(db, *cmd)
    assert "invalid output" in capsys.readouterr().out
    assert {k[1] for k in logged(db)} == {4}  # bad output is never stored as a signal
    engine.calls.clear()
    main(db, *cmd)
    assert len(engine.calls) == 1 and {k[1] for k in logged(db)} == {0, 4}
    engine.calls.clear()
    main(db, *cmd)
    assert engine.calls == []


def test_extract_options(db, engine, capsys):
    main(db, "extract", "all", "--model", "x.gguf", "--limit", "1")
    assert {(p, s) for p, s, *_ in logged(db)} == {("DEV", 0), ("HOLD", 0)}
    assert {t for *_, t, _ in logged(db)} == {"entities", "sentiment", "signal"}
    main(db, "extract", "DEV", "--model", "y.gguf", "--no-prefilter", "--min-chars", "0",
         "--tasks", "combined")
    assert {s for _, s, _, m in logged(db) if m == "y.gguf"} == {0, 1, 2, 3, 4}
    assert main(db, "extract", "NOPE", "--model", "x.gguf") == 1


def test_latency_percentiles(db, capsys):
    store = Store(db)
    assert main(db, "latency") == 1
    st = Statement("DEV", 0, "a", "b")
    for ms in range(1, 101):
        store.log_output(st, "t", "m", {}, ms * 1000.0, {"completion_tokens": ms * 20})
    capsys.readouterr()
    assert main(db, "latency") == 0
    row = capsys.readouterr().out.splitlines()[-1].split()
    assert row == ["m", "t", "100", "50500", "96000", "20.0"]


# ---------------------------------------------------------------- distillation
def test_teacher_never_labels_holdout_hearings(db, engine, capsys):
    main(db, "distill", "label", "--model", "teach.gguf")
    assert {(p, s) for p, s, *_ in logged(db)} == {("DEV", 0), ("DEV", 4)}
    engine.calls.clear()
    main(db, "distill", "label", "--model", "teach.gguf")
    assert engine.calls == []  # resumable


def test_build_then_eval(db, engine, tmp_path, capsys):
    main(db, "distill", "label", "--model", "teach.gguf", "--limit", "1")
    out = tmp_path / "ds"
    main(db, "distill", "build", "--teacher", "teach.gguf", "--out", str(out),
         "--valid-frac", "1")
    assert "train=0 valid=1 unlabeled=1" in capsys.readouterr().out
    [line] = (out / "valid.jsonl").read_text().splitlines()
    label = json.loads(json.loads(line)["messages"][2]["content"])
    assert label["tickers"] == ["NVDA"]  # MSFT isn't in the statement

    engine.calls.clear()
    cmd = ("distill", "eval", "--teacher", "teach.gguf", "--valid-frac", "1")
    assert main(db, *cmd, "--model", "s.gguf") == 0
    text = capsys.readouterr().out
    assert len(engine.calls) == 1 and engine.calls[0][1] is not None
    # The student repeats the teacher's hallucinated MSFT: 1 hit, 1 false positive -> F1 2/3.
    assert "ticker_f1         0.667" in text and "ticker_recall     1.000" in text
    engine.replies = ["garbage"]
    main(db, *cmd, "--model", "s2.gguf", "--no-schema")
    assert engine.calls[-1][1] is None
    assert "valid_json        0.000" in capsys.readouterr().out
    assert main(db, "distill", "eval", "--teacher", "none", "--model", "s.gguf") == 1


def test_valid_fraction_bounds():
    ids = [f"CHRG-{i}" for i in range(200)]
    assert not any(dataset.is_valid_hearing(i, 0.0) for i in ids)
    assert all(dataset.is_valid_hearing(i, 1.0) for i in ids)
    small = {i for i in ids if dataset.is_valid_hearing(i, 0.1)}
    assert small < {i for i in ids if dataset.is_valid_hearing(i, 0.5)}  # nested, not reshuffled


# ---------------------------------------------------------------- scoring rules (module docs)
def test_llm_direction_threshold_and_fallback():
    def sent(x):
        return {"sentiment": {"score": x}}
    assert [llm_direction(sent(s)) for s in (0.5, 0.49, -0.5, -0.49, None)] == [1, 0, -1, 0, 0]
    assert llm_direction(sent(0.3), sentiment_threshold=0.2) == 1
    assert llm_direction({}) == 0
    pos = {"signal": {"policy_signal": True, "direction": "positive"}, **sent(-0.9)}
    assert llm_direction(pos) == 1  # the signal task outranks sentiment
    none = {"signal": {"policy_signal": True, "direction": "none"}, **sent(-0.9)}
    assert llm_direction(none) == -1


def test_scorers_need_a_date_and_an_output(db):
    store = Store(db)
    index = cli._mention_index(store)
    h = Hearing("DEV", "t", "c", "HOUSE", 118, date(2023, 3, 1), None)  # never published
    items = [(h, st) for st in store.statements("DEV")]
    outs = {("DEV", 0): {"combined": {**GOOD, "tickers": ["nvda"]}}}
    assert mention_baseline(items, index, "published") == []
    assert llm_v0(items, outs, index, "published") == []
    [e] = mention_baseline(items, index, "held")  # Kroger is a speaker here, not a company
    assert (e.ticker, e.direction, e.source) == ("NVDA", 1, "DEV#0")
    [e] = llm_v0(items, outs, index, "held")
    assert (e.ticker, e.direction, e.decision_date) == ("NVDA", -1, date(2023, 3, 1))


# ---------------------------------------------------------------- everything else
def test_hearing_and_ticker_listing_commands(db, capsys, monkeypatch):
    main(db, "hearings", "list")
    lines = capsys.readouterr().out.splitlines()
    assert [ln.split()[3] for ln in lines] == ["HOLD", "DEV"]
    main(db, "hearings", "speakers", "DEV")
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["3", "Ms.", "B", "?"]
    assert any("Mr. Kroger" in ln and "Pat Kroger  D-OH" in ln for ln in out)
    main(db, "mentions", "DEV")
    assert capsys.readouterr().out.splitlines()[-1] == "3/5 statements mention a listed company."
    monkeypatch.setattr(cli.tk, "fetch_listings", lambda: [KR])
    main(db, "tickers", "sync")
    assert Store(db).listings() == [KR]


def test_mentions_without_a_universe_explains_itself(tmp_path):
    with pytest.raises(SystemExit, match="tickers sync"):
        main(tmp_path / "empty.db", "mentions", "X")


def test_hearings_fetch(tmp_path, monkeypatch, capsys):
    def fetch_meta(pid):
        if pid == "BAD":
            raise urllib.error.HTTPError("u", 500, "", {}, None)
        return {"participants": [], "committees": []}
    monkeypatch.setattr(cli.src, "fetch_meta", fetch_meta)
    monkeypatch.setattr(cli.src, "fetch_hearing", lambda pid, meta: (
        Hearing(pid, "t", "c", "HOUSE", 118, date(2023, 1, 1)),
        [] if pid == "EMPTY" else [Statement(pid, 0, "Mr. A", "x")], ""))
    db = tmp_path / "t.db"
    assert main(db, "hearings", "fetch", "OK", "EMPTY") == 0
    assert main(db, "hearings", "fetch", "BAD") == 1
    store = Store(db)
    assert [h.package_id for h in store.hearings()] == ["OK"]
    assert store.skip_reason("EMPTY") == "no transcript text" and store.skip_reason("BAD") is None


def test_prices_command(db, capsys):
    Store(db).save_prices("X", {date(2024, 1, 2): 1.0, date(2024, 1, 3): 2.5},
                          date(2024, 1, 1), date(2024, 1, 31))
    assert main(db, "prices", "x", "--start", "2024-01-01", "--end", "2024-01-31") == 0
    assert "X: 2 days 2024-01-02 -> 2024-01-03, last adj close 2.50" in capsys.readouterr().out
    assert main(db, "prices", "x", "--start", "2024-01-10", "--end", "2024-01-31") == 1


def test_ptr_commands(tmp_path, capsys, monkeypatch):
    db = tmp_path / "t.db"
    assert main(db, "ptr", "top") == 1 and main(db, "ptr", "trades") == 1
    fs = [Filing("1", "Jo", "Doe", "TX02", 2025, date(2025, 2, 3)),
          Filing("2", "Al", "Roe", "CA11", 2025, date(2025, 3, 3)),
          Filing("3", "Al", "Roe", "CA11", 2025, date(2025, 4, 3))]
    monkeypatch.setattr(cli.house_ptr, "fetch_ptrs", lambda year: fs)
    main(db, "ptr", "ingest", "--year", "2025")
    main(db, "ptr", "ingest", "--year", "2025")
    assert ["3 new" in ln for ln in capsys.readouterr().out.splitlines()[-2:]] == [True, False]
    main(db, "ptr", "top")
    assert capsys.readouterr().out.splitlines()[1].split() == [
        "1", "Al", "Roe", "CA11", "2", "2025-04-03"]
    main(db, "ptr", "top", "--since", "2025-04-01", "--limit", "1")
    assert capsys.readouterr().out.splitlines()[1].split()[4] == "1"
