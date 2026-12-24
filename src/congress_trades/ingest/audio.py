"""Hearing audio -> statements with a local Whisper model (whisper.cpp via ``pywhispercpp``).

GovInfo transcripts appear 1.5-18 months after a hearing. Transcribing the public broadcast
gives a signal on the day itself:

    source (file or stream URL) --ffmpeg--> 16 kHz mono WAV chunks --Whisper--> statements

ffmpeg opens stream URLs itself, so this is the one download that does not go through
``http.get``. Only point it at open sessions that are broadcast publicly (COMPLIANCE.md).

Limits: Whisper does not say who is talking, so every statement has the speaker
``UNKNOWN_SPEAKER``, and a statement is a run of sentences rather than one person's turn.
A word that straddles two chunks can be garbled.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import date
from pathlib import Path

from ..models import Statement

LIVE_PREFIX = "LIVE-"  # package IDs of transcribed hearings; GovInfo's start with "CHRG-"
UNKNOWN_SPEAKER = "Unknown"
MIN_CHARS, MAX_CHARS = 800, 2000  # statement size: long enough to carry an argument


def is_live(package_id: str) -> bool:
    return package_id.startswith(LIVE_PREFIX)


def live_package_id(title: str, held_on: date) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-")
    return f"{LIVE_PREFIX}{held_on:%Y%m%d}-{slug or 'hearing'}"


def ffmpeg_command(source: str, out_dir: Path, chunk_seconds: int,
                   max_seconds: int | None = None) -> list[str]:
    limit = ["-t", str(max_seconds)] if max_seconds else []
    return ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", source, *limit,
            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            "-f", "segment", "-segment_time", str(chunk_seconds), str(out_dir / "%06d.wav")]


def audio_chunks(source: str, chunk_seconds: int = 30, max_seconds: int | None = None,
                 poll_seconds: float = 0.5) -> Iterator[Path]:
    """Yield WAV chunks as ffmpeg finishes them. Each file is deleted after its turn."""
    with tempfile.TemporaryDirectory(prefix="hearing-audio-") as tmp:
        out_dir = Path(tmp)
        with open(out_dir / "ffmpeg.log", "w+") as log:
            try:
                proc = subprocess.Popen(
                    ffmpeg_command(source, out_dir, chunk_seconds, max_seconds), stderr=log)
            except FileNotFoundError as e:
                raise RuntimeError("ffmpeg not found; install it to transcribe audio") from e
            try:
                n = 0
                while True:
                    # Read the exit state first: once it is set, no more files can appear.
                    done = proc.poll() is not None
                    chunk, following = (out_dir / f"{i:06d}.wav" for i in (n, n + 1))
                    # A chunk is complete once the next one has been opened, or at the end.
                    if chunk.exists() and (done or following.exists()):
                        yield chunk
                        chunk.unlink()
                        n += 1
                    elif done:
                        break
                    else:
                        time.sleep(poll_seconds)
                if proc.returncode != 0:
                    log.seek(0)
                    raise RuntimeError(f"ffmpeg failed: {log.read().strip()[-500:]}")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait()


class WhisperEngine:
    """Local speech-to-text. ``model_path`` is a ggml Whisper file, e.g. ggml-small.en.bin."""

    def __init__(self, model_path: Path):
        # pywhispercpp downloads a model when given a name, so insist on a file.
        if not Path(model_path).is_file():
            raise RuntimeError(f"no Whisper model at {model_path}")
        try:
            from pywhispercpp.model import Model
        except ImportError as e:
            raise RuntimeError('pywhispercpp not installed: pip install -e ".[audio]"') from e
        self._model = Model(str(model_path), print_progress=False, print_realtime=False)

    def transcribe(self, wav: Path) -> str:
        return " ".join(s.text.strip() for s in self._model.transcribe(str(wav)))


_NOISE = re.compile(r"\[[^\]]*\]|\((?:[a-z ]+)\)|♪+")  # [BLANK_AUDIO], (gavel bangs)


def statements(package_id: str, texts: Iterable[str]) -> Iterator[Statement]:
    """Group chunk texts into statements that end at a sentence where possible."""
    seq, buf = 0, ""
    for text in texts:
        buf = " ".join(f"{buf} {_NOISE.sub(' ', text)}".split())
        while len(buf) >= MIN_CHARS:
            # Search all of ``buf``: in a slice, "3.5" cut after "3." looks like a sentence end.
            ends = (m.end() for m in re.finditer(r"[.?!](?= |$)", buf))
            cut = next((e for e in ends if MIN_CHARS <= e <= MAX_CHARS), None)
            if cut is None:
                if len(buf) < MAX_CHARS:
                    break  # wait for the sentence to finish
                cut = buf.rfind(" ", 0, MAX_CHARS)
                cut = cut if cut > 0 else MAX_CHARS
            yield Statement(package_id, seq, UNKNOWN_SPEAKER, buf[:cut].strip())
            seq, buf = seq + 1, buf[cut:].strip()
    if buf:
        yield Statement(package_id, seq, UNKNOWN_SPEAKER, buf)


def transcribe(package_id: str, chunks: Iterable[Path],
               to_text: Callable[[Path], str]) -> Iterator[Statement]:
    """Statements from audio chunks, yielded as soon as each one is complete."""
    return statements(package_id, (to_text(c) for c in chunks))
