"""Exposure, audio and member-trade behaviour, tested from the docs rather than the code.

Sources: the docstrings of ``llm/exposure.py``, ``ingest/audio.py`` and
``backtest/member_trades.py``, README "Companies nobody named", and hand counting.
"""

import json
import re
import sys
import types
from datetime import date, timedelta
from itertools import product

import pytest

from congress_trades.backtest import member_trades as mt
from congress_trades.backtest.event_study import Event
from congress_trades.ingest import audio
from congress_trades.ingest.ptr_transactions import Transaction
from congress_trades.llm.exposure import trace_exposure
from congress_trades.market.tickers import Listing, MentionIndex, NameResolver
from congress_trades.models import Filing, Hearing, Statement
from congress_trades.signals.exposure import exposure_v0, topics

D = date
H = Hearing("CHRG-9", "Hearing on Sweeteners", "Health", "HOUSE", 118, D(2023, 6, 1))
ST = Statement("CHRG-9", 4, "Ms. Q", "We should ban aspartame in soft drinks.")


class Script:
    """Answers by the fields the schema asks for. Records every prompt."""

    def __init__(self, action="restrict", subject="aspartame", companies=("Maker",),
                 link="producer"):
        self.reply = {"action": {"summary": "sum", "subject": subject, "action": action},
                      "companies": {"companies": list(companies)},
                      "link": {"reason": "because", "link": link}}
        self.prompts, self.systems, self.last_usage = [], [], None

    def chat(self, system, user, *, max_tokens=1024, schema=None):
        assert max_tokens <= 300  # small questions get small answers
        kind = next(k for k in self.reply if k in schema["required"])
        self.prompts.append((kind, user))
        self.systems.append(system)
        n = len(self.prompts)
        self.last_usage = {"prompt_tokens": 10 ** n, "completion_tokens": n, "details": {"x": 1},
                           "note": "text"}
        return json.dumps(self.reply[kind])


def run(model, listed=lambda name: True):
    return trace_exposure(model, H, ST, listed)


# "Restrict" hurts makers and users, "support" helps both. A tariff "helps domestic producers and
# hurts buyers" (README).
EFFECT = {"restrict": ("negative", "negative"), "support": ("positive", "positive"),
          "restrict_imports": ("positive", "negative")}


@pytest.mark.parametrize("action, link", list(product(EFFECT, ("producer", "user", "none"))))
def test_direction_table(action, link):
    out, _ = run(Script(action, link=link))
    if link == "none":
        assert out["exposures"] == []
        assert out["rejected"] == [{"company": "Maker", "mechanism": "because"}]
    else:
        want = EFFECT[action][link == "user"]
        assert out["exposures"] == [{"company": "Maker", "link": link, "direction": want,
                                     "mechanism": "because"}] and out["rejected"] == []


def test_the_questions_are_asked_in_order_and_each_sees_only_what_it_needs():
    model = Script(subject="  aspartame ", companies=["Maker", "Buyer"])
    out, usage = run(model)
    kinds, prompts = zip(*model.prompts, strict=True)
    assert kinds == ("action", "companies", "link", "link")
    assert ST.text in prompts[0] and H.title in prompts[0] and ST.speaker in prompts[0]
    assert prompts[1:] == ("Subject: aspartame", "Company: Maker\nSubject: aspartame",
                           "Company: Buyer\nSubject: aspartame")
    assert len(set(model.systems)) == 3 and all(model.systems)
    assert (out["policy_signal"], out["subject"], out["action"], out["summary"]) == (
        True, "aspartame", "restrict", "sum")
    assert usage == {"prompt_tokens": 11110, "completion_tokens": 10}  # summed over four calls


def test_names_are_trimmed_deduplicated_and_capped_at_five():
    names = [" A ", "A", "", "  ", "B", "C", "D", "E", "F"]
    out, _ = run(Script(companies=names))
    assert [x["company"] for x in out["exposures"]] == list("ABCDE")


def test_a_company_that_is_not_listed_costs_no_call():
    model = Script(companies=["Mars", "Maker"])
    out, _ = run(model, {"Maker": "MKR"}.get)
    assert out["unlisted"] == ["Mars"] and len(model.prompts) == 3


@pytest.mark.parametrize("kw", [{"action": "none"}, {"subject": "   "}])
def test_nobody_is_asked_about_when_there_is_no_action_or_subject(kw):
    model = Script(**kw)
    out, usage = run(model)
    assert len(model.prompts) == 1 and out["policy_signal"] is False
    assert out["exposures"] == out["rejected"] == out["unlisted"] == []
    assert usage == {"prompt_tokens": 10, "completion_tokens": 1}


def test_a_model_without_usage_numbers_still_works():
    class Bare:
        def __init__(self):
            self.inner = Script()

        def chat(self, *a, **k):
            return self.inner.chat(*a, **k)

    assert run(Bare())[1] == {}


# --- Scoring -----------------------------------------------------------------------------

ROWS = [Listing("KO", "Coca-Cola Company (The) Common Stock", "N"),
        Listing("PEP", "PepsiCo, Inc. - Common Stock", "Q")]


def score(text, *pairs, timing="held", published=None):
    st = Statement("CHRG-9", 0, "Ms. Q", text)
    out = {"exposure": {"policy_signal": True, "exposures": [
        {"company": c, "direction": d, "link": "user", "mechanism": ""} for c, d in pairs]}}
    h = Hearing("CHRG-9", "t", "c", "HOUSE", 118, D(2023, 6, 1), published)
    return [(e.ticker, e.direction, e.decision_date) for e in exposure_v0(
        [(h, st)], {("CHRG-9", 0): out}, MentionIndex(ROWS), NameResolver(ROWS), timing)]


def test_exposure_covers_only_companies_nobody_named():
    pairs = [("The Coca-Cola Company", "negative"), ("PepsiCo", "positive")]
    day = D(2023, 6, 1)
    assert score("Ban it.", *pairs) == [("KO", -1, day), ("PEP", 1, day)]
    assert score("Ban it, says Coca-Cola.", *pairs) == [("PEP", 1, day)]


def test_a_name_that_starts_with_a_digit_counts_as_named():
    rows = [*ROWS, Listing("MMM", "3M Company Common Stock", "N")]
    out = {("CHRG-9", 0): {"exposure": {"policy_signal": True, "exposures": [
        {"company": "3M", "direction": "negative", "link": "producer", "mechanism": ""}]}}}

    def tickers(text):
        return [e.ticker for e in exposure_v0([(H, Statement("CHRG-9", 0, "Ms. Q", text))], out,
                                              MentionIndex(rows), NameResolver(rows), "held")]

    assert tickers("Ban PFAS.") == ["MMM"]
    assert tickers("Ban PFAS. Even 3M agrees.") == []


def test_statements_without_an_answer_are_skipped():
    items = [(H, Statement("CHRG-9", i, "Ms. Q", "Ban it.")) for i in range(3)]
    out = {("CHRG-9", 1): {"signal": {"policy_signal": True}},
           ("CHRG-9", 2): {"exposure": {"policy_signal": True, "exposures": [
               {"company": "PepsiCo", "direction": "positive"}]}}}
    [e] = exposure_v0(items, out, MentionIndex(ROWS), NameResolver(ROWS), "held")
    assert (e.ticker, e.source) == ("PEP", "CHRG-9#2")


def test_published_timing_never_uses_the_hearing_date():
    pair = ("PepsiCo", "positive")
    assert score("Ban it.", pair, timing="published") == []
    assert score("Ban it.", pair, timing="published", published=D(2023, 9, 1)) == [
        ("PEP", 1, D(2023, 9, 1))]


@pytest.mark.parametrize("text, expected", [
    ("The tariff on rare earths.", ["batteries and minerals"]),
    ("Glyphosate was approved.", ["chemicals"]), ("PFAS. Ban it.", []),
    ("We phased out HFCs.", ["chemicals"]), ("Bandages contain plastic.", []),
    ("A ban on " + "x" * 200 + " asbestos.", [])])
def test_topic_and_action_share_a_sentence(text, expected):
    assert topics(text) == expected


# --- Audio -------------------------------------------------------------------------------


def words(statements):
    return " ".join(s.text for s in statements).split()


@pytest.mark.parametrize("chunk", [40, 333, 799, 5000])
def test_transcript_text_survives_whatever_the_chunking(chunk):
    text = " ".join(f"Sentence number {i} costs 3.5 dollars." for i in range(400))
    toks = text.split()
    chunks = [" ".join(toks[i:i + chunk]) for i in range(0, len(toks), chunk)]
    got = list(audio.statements("LIVE-x", chunks))
    assert words(got) == toks
    assert [s.seq for s in got] == list(range(len(got)))
    assert all(audio.MIN_CHARS <= len(s.text) <= audio.MAX_CHARS for s in got[:-1])
    assert all(s.text.endswith(".") and s.speaker == "Unknown" for s in got)


@pytest.mark.parametrize("pad", range(1990, 2002))
def test_a_number_at_the_length_limit_is_not_split(pad):
    text = "w" * 9 + " " + "word " * ((pad - 10) // 5) + "z" * ((pad - 10) % 5) + " 3.5 percent"
    assert "3.5" in words(audio.statements("LIVE-x", [text + " more words" * 40]))


def test_noise_is_dropped_but_spoken_asides_with_numbers_stay():
    [s] = audio.statements("LIVE-x", ["[BLANK_AUDIO] We met ♪♪ (gavel bangs) in (2023) today."])
    assert s.text == "We met in (2023) today."
    assert list(audio.statements("LIVE-x", ["[MUSIC]", " "])) == []


def test_live_ids_are_safe_and_never_look_like_govinfo_ids():
    pid = audio.live_package_id("  Oversight of A.I.: Risks & Rewards — " + "long " * 20,
                                D(2026, 1, 5))
    assert re.fullmatch(r"LIVE-20260105-[a-z0-9]+(-[a-z0-9]+)*", pid) and len(pid) <= 54
    assert audio.is_live(pid) and not audio.is_live("CHRG-118hhrg1")
    assert audio.live_package_id("???", D(2026, 1, 5)) == "LIVE-20260105-hearing"


def test_ffmpeg_time_limit_is_optional():
    cmd = audio.ffmpeg_command("in.mp4", audio.Path("o"), 30, 90)
    assert cmd[cmd.index("-t") + 1] == "90" and cmd[cmd.index("-segment_time") + 1] == "30"
    assert "-t" not in audio.ffmpeg_command("in.mp4", audio.Path("o"), 30)


def test_a_chunk_is_held_back_until_the_next_one_starts(monkeypatch):
    """ffmpeg is still writing the newest file, so reading it would cut words off."""
    state = {"waits": 0}

    class Ffmpeg:
        returncode = None

        def __init__(self, cmd, **kw):
            state.update(proc=self, dir=audio.Path(cmd[-1]).parent)
            (state["dir"] / "000000.wav").write_bytes(b"0")

        def poll(self):
            return self.returncode

    def wait(seconds):
        state["waits"] += 1
        if state["waits"] == 1:
            (state["dir"] / "000001.wav").write_bytes(b"1")
        else:
            state["proc"].returncode = 0

    monkeypatch.setattr(audio.subprocess, "Popen", Ffmpeg)
    monkeypatch.setattr(audio.time, "sleep", wait)
    # Chunk 0 comes as soon as chunk 1 exists, and chunk 1 only once ffmpeg has finished.
    assert [(c.name, state["waits"]) for c in audio.audio_chunks("in.mp4")] == [
        ("000000.wav", 1), ("000001.wav", 2)]


def test_whisper_joins_segments_and_stays_quiet(monkeypatch, tmp_path):
    made = []

    class Model:
        def __init__(self, path, **kw):
            made.append((path, kw))

        def transcribe(self, wav):
            segments = (" The hearing ", "will come to order. ")
            return [types.SimpleNamespace(text=t) for t in segments]

    path = tmp_path / "ggml.bin"
    path.write_bytes(b"x")
    monkeypatch.setitem(sys.modules, "pywhispercpp", types.ModuleType("pywhispercpp"))
    monkeypatch.setitem(sys.modules, "pywhispercpp.model",
                        types.SimpleNamespace(Model=Model))
    assert audio.WhisperEngine(path).transcribe(tmp_path / "a.wav") == (
        "The hearing will come to order.")
    assert made == [(str(path), {"print_progress": False, "print_realtime": False})]
    monkeypatch.setitem(sys.modules, "pywhispercpp.model", None)
    with pytest.raises(RuntimeError, match="not installed"):
        audio.WhisperEngine(path)


# --- Members' trades ---------------------------------------------------------------------


def tx(doc, day, kind="P", ticker="KO"):
    return Transaction(doc, 0, "", "Coca-Cola", "ST", ticker, kind, day, day, "", 1, 2)


def filing(doc, day, last="Doe", district="TX01"):
    return Filing(doc, "Jo", last, district, 2023, day)


def test_trades_are_dated_by_first_disclosure_whatever_the_order():
    docs = [filing("a", D(2023, 3, 1)), filing("b", D(2023, 2, 1))]
    txs = [tx("a", D(2023, 1, 5)), tx("b", D(2023, 1, 5)), tx("a", D(2023, 1, 6), "E"),
           tx("a", D(2023, 1, 6), "S (partial)"), tx("a", D(2023, 1, 7), ticker=""),
           tx("missing", D(2023, 1, 8))]
    for order in (txs, txs[::-1]):
        assert [(t.side, t.traded_on, t.disclosed_on) for t in mt.member_trades(order, docs)] == [
            (1, D(2023, 1, 5), D(2023, 2, 1)), (-1, D(2023, 1, 6), D(2023, 3, 1))]


def trade(member, side, offset=0, ticker="KO"):
    day = D(2023, 6, 1) + timedelta(offset)
    return mt.MemberTrade(member, ticker, side, day, day + timedelta(30))


def test_each_member_has_one_vote_however_many_trades():
    e = Event("KO", D(2023, 6, 1), 1)
    busy = [trade("A", 1, i) for i in range(-20, 20)]
    [m] = mt.match([e], [*busy, trade("B", -1), trade("C", -1)], 30)
    assert m.net_side == -1 and len(m.trades) == 42
    [even] = mt.match([e], [trade("A", 1), trade("A", -1, 1), trade("B", 1)], 30)
    assert even.net_side == 1  # A is flat and does not vote


def test_agreement_by_hand():
    signs = [(1, 1), (1, -1), (-1, -1), (-1, -1)]  # (signal, member side): three of four agree
    matches = [mt.Match(Event(f"T{i}", D(2023, 6, 1), s), (trade("A", side, ticker=f"T{i}"),))
               for i, (s, side) in enumerate(signs)]
    got = mt.agreement(matches, reps=4000)
    # Four signals, two of them +1. Only the member side of T0 is +1, so a random assignment
    # agrees 3 of 4 times when T0 is drawn +1 (probability 1/2), else 1 of 4.
    assert got.observed == 0.75 and set(got.null) == {0.75, 0.25}
    assert got.p == pytest.approx(0.5, abs=0.03)
    assert mt.agreement([]) is None
