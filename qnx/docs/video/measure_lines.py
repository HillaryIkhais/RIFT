#!/usr/bin/env python3
"""Measure candidate narration lines with the real speech synthesiser.

The video's length is bounded by the Devpost 3-minute limit, and the
narration is most of it. This script synthesises each candidate line with
the same espeak-ng voice and rate the video uses, and reports how long it
actually takes, so a line can be shortened before it is ever recorded.

Usage:

    python3 qnx/docs/video/measure_lines.py candidates.txt
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import wave

HERE = os.path.dirname(os.path.abspath(__file__))


def speak(text: str, voice: str, rate: int, out_path: str) -> int:
    """Synthesise one line and return its duration in milliseconds."""
    subprocess.run(
        ["espeak-ng", "-v", voice, "-s", str(rate), "-w", out_path, text],
        check=True, capture_output=True, text=True,
    )
    with wave.open(out_path, "rb") as w:
        return int(round(w.getnframes() * 1000.0 / w.getframerate()))


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    candidate_path = sys.argv[1]
    voice = os.environ.get("RIFT_VOICE", "en-us")
    rate = int(os.environ.get("RIFT_RATE", "168"))

    if not shutil.which("espeak-ng"):
        raise SystemExit("measure_lines: espeak-ng is not on PATH")

    with open(candidate_path, encoding="utf-8") as fh:
        lines = [ln.strip() for ln in fh if ln.strip()]

    tmpdir = tempfile.mkdtemp(prefix="rift-lines-")
    total = 0
    try:
        for i, text in enumerate(lines):
            out = os.path.join(tmpdir, "line-%03d.wav" % i)
            ms = speak(text, voice, rate, out)
            total += ms
            print("line %2d  %6d ms  %4d chars  %s"
                  % (i, ms, len(text), text[:60]))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    print("total: %d ms (%.1f s) over %d lines" % (total, total / 1000.0, len(lines)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
