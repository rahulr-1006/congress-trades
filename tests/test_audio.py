"""Audio -> statements, with ffmpeg and Whisper replaced by fakes."""

import sys
from argparse import Namespace
from datetime import date

import pytest

from congress_trades import cli
from congress_trades.ingest import audio
from congress_trades.models import Hearing, Statement
from congress_trades.store import Store

SENTENCE = "We should ban this additive from every soft drink sold here. "


def test_statements_end_at_sentences_and_lose_nothing():
    text = SENTENCE * 40
    words = text.split()
    chunks = [" ".join(words[i:i + 7]) for i in range(0, len(words), 7)]
    sts = list(audio.statements("LIVE-x", chunks))
    assert len(sts) > 1 and [s.seq for s in sts] == list(range(len(sts)))
    assert all(s.text.endswith(".") for s in sts)
    assert all(audio.MIN_CHARS <= len(s.text) <= audio.MAX_CHARS for s in sts[:-1])
    assert " ".join(s.text for s in sts).split() == words


def test_speech_without_punctuation_is_still_split():
    sts = list(audio.statements("LIVE-x", ["word " * 1000]))
    assert all(len(s.text) <= audio.MAX_CHARS for s in sts)
    assert " ".join(s.text for s in sts).split() == ["word"] * 1000


def test_noise_markers_are_dropped():
    assert list(audio.statements("LIVE-x", ["[BLANK_AUDIO]", " (gavel bangs) "])) == []


def test_statements_are_yielded_before_the_stream_ends():
    def live():
        yield SENTENCE * 20
        raise AssertionError("waited for the next chunk")

    assert next(audio.statements("LIVE-x", live())).seq == 0


def fake_ffmpeg(monkeypatch, script):
    monkeypatch.setattr(audio, "ffmpeg_command",
                        lambda source, out, *a: [sys.executable, "-c", script, str(out)])


def test_audio_chunks_yields_each_finished_file(monkeypatch):
    fake_ffmpeg(monkeypatch, "import sys, pathlib\n"
                "for i in range(3): (pathlib.Path(sys.argv[1]) / f'{i:06d}.wav')"
                ".write_text(str(i))")
    assert [p.read_text() for p in audio.audio_chunks("x", poll_seconds=0.01)] == ["0", "1", "2"]


def test_ffmpeg_failure_is_reported(monkeypatch):
    fake_ffmpeg(monkeypatch, "import sys; sys.exit('no such stream')")
    with pytest.raises(RuntimeError, match="no such stream"):
        list(audio.audio_chunks("x", poll_seconds=0.01))


def test_listen_saves_a_hearing_and_refuses_to_overwrite_it(monkeypatch, capsys):
    class FakeWhisper:
        def __init__(self, path): ...
        def transcribe(self, wav): return wav

    monkeypatch.setattr(audio, "WhisperEngine", FakeWhisper)
    monkeypatch.setattr(audio, "audio_chunks", lambda *a: iter([SENTENCE * 20, "The end."]))
    args = Namespace(source="x", asr_model="m", title="Food Additives", committee="Health",
                     chamber="HOUSE", congress=119, date=date(2026, 12, 1), chunk_seconds=30,
                     max_minutes=None)
    store = Store()
    assert cli._hearings_listen(args, store) == 0
    [h] = store.hearings()
    assert (h.package_id, h.published_on) == ("LIVE-20261201-food-additives", date(2026, 12, 1))
    assert store.statements(h.package_id)[-1].text.endswith("The end.")
    assert cli._hearings_listen(args, store) == 1
    assert "already stored" in capsys.readouterr().out


def test_live_hearings_stay_out_of_the_govinfo_splits():
    store = Store()
    for pid in ("CHRG-1", "LIVE-1"):
        store.save_hearing(Hearing(pid, "t", "c", "HOUSE", 119, date(2026, 1, 5)),
                           [Statement(pid, 0, "Mr. A", "text")], "raw")

    def pool(split):
        return [h.package_id for h in cli._hearing_pool(Namespace(split=split), store)]

    assert pool("holdout") == pool("all") == ["CHRG-1"]
    assert pool("live") == ["LIVE-1"]


def test_ffmpeg_makes_16khz_mono_wav_chunks(tmp_path):
    def option(cmd, name):
        return cmd[cmd.index(name) + 1]

    cmd = audio.ffmpeg_command("hearing.mp4", tmp_path, 30)
    # Whisper needs 16 kHz mono 16-bit PCM.
    assert [option(cmd, o) for o in ("-i", "-ar", "-ac", "-c:a", "-f", "-segment_time")] == [
        "hearing.mp4", "16000", "1", "pcm_s16le", "segment", "30"]
    assert cmd[0] == "ffmpeg" and "-nostdin" in cmd and "-vn" in cmd and "-t" not in cmd
    assert cmd[-1] == str(tmp_path / "%06d.wav")
    assert option(audio.ffmpeg_command("x", tmp_path, 30, 90), "-t") == "90"


def test_live_package_ids():
    day = date(2026, 1, 5)
    assert audio.live_package_id("Food & Drug: Dyes!", day) == "LIVE-20260105-food-drug-dyes"
    assert audio.live_package_id("???", day) == "LIVE-20260105-hearing"
    assert len(audio.live_package_id("a" * 90, day)) == len("LIVE-20260105-") + 40
    assert audio.is_live("LIVE-1") and not audio.is_live("CHRG-1")


def test_missing_whisper_model_is_reported_not_downloaded(tmp_path):
    with pytest.raises(RuntimeError, match="no Whisper model"):
        audio.WhisperEngine(tmp_path / "missing.bin")


def test_missing_ffmpeg_is_reported(monkeypatch):
    monkeypatch.setattr(audio, "ffmpeg_command", lambda *a: ["no-such-program-xyz"])
    with pytest.raises(RuntimeError, match="ffmpeg not found"):
        next(audio.audio_chunks("x"))


def test_chunks_are_deleted_after_use_and_ffmpeg_is_stopped(monkeypatch):
    started = []
    popen = audio.subprocess.Popen
    monkeypatch.setattr(audio.subprocess, "Popen",
                        lambda *a, **k: started.append(popen(*a, **k)) or started[-1])
    fake_ffmpeg(monkeypatch, "import sys, time, pathlib\n"
                "for i in range(3): (pathlib.Path(sys.argv[1]) / f'{i:06d}.wav')"
                ".write_text(str(i))\ntime.sleep(60)")
    chunks = audio.audio_chunks("x", poll_seconds=0.01)
    first = next(chunks)
    assert first.exists() and started[0].poll() is None  # a live stream is still running
    second = next(chunks)
    assert not first.exists() and second.read_text() == "1"
    chunks.close()
    assert started[0].poll() is not None and not second.exists()


def test_one_unbroken_run_of_characters_is_cut_at_the_limit():
    sts = list(audio.statements("LIVE-x", ["x" * 4500]))
    assert [len(s.text) for s in sts] == [2000, 2000, 500]


def test_statement_ends_at_the_first_sentence_after_the_minimum():
    text = "a" * 799 + ". " + "b" * 100 + ". tail"
    assert [len(s.text) for s in audio.statements("LIVE-x", [text])] == [800, 106]
