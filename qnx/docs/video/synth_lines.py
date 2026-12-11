#!/usr/bin/env python3
"""Synthesise one narration line per scene, from the recording config.

The speech is generated from `demo.json`'s `say` fields, so the narration
can never drift from the script that is actually recorded: change a line
in the config, re-run this, and the audio follows.

The synthesiser is `espeak-ng`, which is local and free, so the video
needs no API key, no cloud service and no copyrighted material.

Usage:

    python3 qnx/docs/video/synth_lines.py --recording qnx/docs/video/recording
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))

# The voice and rate are fixed here so that re-running this script
# produces byte-identical audio for the same text.
VOICE = "en-us"
RATE = 168


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recording", default=os.path.join(HERE, "recording"))
    parser.add_argument("--config", default=os.path.join(HERE, "demo.json"))
    parser.add_argument("--tag", default="en")
    args = parser.parse_args()

    if not shutil.which("espeak-ng"):
        raise SystemExit("synth_lines: espeak-ng is not on PATH")

    with open(args.config, encoding="utf-8") as fh:
        config = json.load(fh)
    scenes = config["scenes"]
    if not scenes:
        raise SystemExit("synth_lines: no scenes in %s" % args.config)

    tts_dir = os.path.join(args.recording, ".source", "tts-%s" % args.tag)
    if os.path.isdir(tts_dir):
        shutil.rmtree(tts_dir)
    os.makedirs(tts_dir, exist_ok=True)

    total_ms = 0
    for index, scene in enumerate(scenes):
        text = (scene.get("say") or "").strip()
        if not text:
            raise SystemExit("synth_lines: scene %d has no `say` text" % index)
        wav = os.path.join(tts_dir, "line-%03d.wav" % index)
        subprocess.run(
            ["espeak-ng", "-v", VOICE, "-s", str(RATE), "-w", wav, text],
            check=True, capture_output=True, text=True,
        )
        with wave.open(wav, "rb") as w:
            ms = int(round(w.getnframes() * 1000.0 / w.getframerate()))
        total_ms += ms
        print("  line %2d  %6d ms  %4d chars  %s"
              % (index, ms, len(text), text[:56]))

    print("synth_lines: %d lines, %d ms of speech (%.1f s), voice=%s rate=%d"
          % (len(scenes), total_ms, total_ms / 1000.0, VOICE, RATE))
    print("synth_lines: wrote %s" % tts_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
