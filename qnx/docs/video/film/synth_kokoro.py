#!/usr/bin/env python3
"""Synthesise the film narration with Kokoro-82M (free, natural, offline).

Kokoro is an open-source neural TTS (Apache-2.0 code and weights,
hexgrad/Kokoro-82M on Hugging Face). It replaced the macOS Samantha voice
and the earlier espeak-ng voice, which sounded robotic. The `af_bella`
voice is a warm American female voice that reads conversationally.

Requires Python 3.10-3.12 with the `kokoro` and `soundfile` packages
(the system Python 3.14 is too new for kokoro's torch pin). On the
production machine it runs from an isolated venv:

    uv venv --python python3.12 /tmp/kokoro-venv
    VIRTUAL_ENV=/tmp/kokoro-venv uv pip install kokoro soundfile
    /tmp/kokoro-venv/bin/python synth_kokoro.py

Output: one 44.1 kHz WAV per line in ./voice plus voice_durations.json,
the same contract audio.py already consumes. The model downloads itself
from Hugging Face on first use (~330 MB) and then works fully offline.
"""
import json
import os
import subprocess
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
VOICE = "af_bella"
SPEED = 0.95

LINES = [
    "Your software says the bug is fixed. Great. But how would you actually know?",
    "Here's the nightmare. A busy QNX system freezes. Work piles up. Clients "
    "wait. Then the moment passes, everything restarts, and nobody can ever "
    "reproduce it again. So was it fixed? Nobody knows.",
    "That's the hole RIFT-QNX fills. It catches the failure as it happened, "
    "locks the evidence away untouched, then tests your fix under the exact "
    "same conditions. Not a new test. The original failure.",
    "Watch it work. First, it tells you the truth about this machine. No QNX "
    "toolkit here, and it won't pretend otherwise. Then it opens the failing "
    "trace. Zero workers ready. Two hundred and forty eight milliseconds "
    "stuck. Exit one. The failure, reproduced on demand.",
    "And the evidence is sealed. Touch one byte, and the next check refuses "
    "to run. No quiet edits.",
    "Now the fix. The worker stops holding everything up and replies when the "
    "work is done. Same load. Same rules. Reserve never hits zero again. And "
    "crucially, it's checked against the original failure, not some easier "
    "rerun.",
    "And this runs against real QNX software, built for the real QNX resource "
    "manager. When there's no live QNX machine to replay on, it says so and "
    "stops, instead of inventing a pass. That's the whole point. Proof, not "
    "promises.",
    "A fix isn't proven because someone says it worked. It's proven when the "
    "failure is tested again, and fails to happen. RIFT-QNX. Make remediation "
    "testable.",
]


def duration_ms(path):
    with wave.open(path, "rb") as w:
        return int(round(w.getnframes() * 1000.0 / w.getframerate()))


def main():
    import soundfile as sf
    from kokoro import KPipeline

    out_dir = os.path.join(HERE, "voice")
    os.makedirs(out_dir, exist_ok=True)
    pipeline = KPipeline(lang_code="a")  # American English

    durations = []
    for i, text in enumerate(LINES):
        chunks = []
        for _graphemes, _phonemes, audio in pipeline(
                text, voice=VOICE, speed=SPEED, split_pattern=r"\n+"):
            chunks.append(audio)
        if not chunks:
            raise SystemExit("synth_kokoro: no audio for line %d" % i)
        import numpy as np
        samples = np.concatenate(chunks)
        raw = os.path.join(out_dir, "line-%02d-raw.wav" % i)
        sf.write(raw, samples, 24000)
        wav = os.path.join(out_dir, "line-%02d.wav" % i)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", raw,
                        "-ar", "44100", "-ac", "1", wav], check=True)
        os.remove(raw)
        ms = duration_ms(wav)
        durations.append(ms)
        print("line %d  %6d ms  %3d words  %s" % (i, ms, len(text.split()), text[:60]))

    total = sum(durations)
    print("synth_kokoro: %d lines, %d ms speech (%.1f s), voice=%s speed=%s"
          % (len(durations), total, total / 1000.0, VOICE, SPEED))
    with open(os.path.join(HERE, "voice_durations.json"), "w") as fh:
        json.dump({"voice": VOICE, "engine": "Kokoro-82M", "speed": SPEED,
                   "lines": LINES, "durationsMs": durations}, fh, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
