#!/usr/bin/env python3
"""Derive each scene's hold time so the narration fits.

The recording driver lays one narration line per scene. A line must finish
before the next line starts, otherwise the speech overlaps the next line
and the captions drift out of sync.

The scene window is:

    window(i) = steps(i) + assertions(i) + hold(i)

`steps` and `assertions` depend on the machine the recording runs on, so
chasing them with a timing plan is a race: the plan is computed from one
rehearsal and then invalidated by the next one. This script removes the
race instead.

The narration for a scene is anchored to the *end of that scene's action* --
the instant its subject is actually on screen (see `build_narration.py`).
With that anchor, the fit condition is:

    hold(i) >= speech(i) + gap

which does not depend on the machine at all: a slow machine makes the
action part longer, which only adds silence *after* the line has finished.
So the hold is set from the measured speech length, and the fit is
structural rather than timed.

The projected duration still depends on the machine, because the action
part does. That is measured from the last rehearsal and reported, so a
take that would exceed the Devpost 3-minute limit is caught before the
recording, not after it.

Usage:

    python3 qnx/docs/video/plan_timing.py --apply
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# The Devpost video rule: under 3 minutes.
LIMIT_MS = 180000


def speech_durations(recording_dir: str, tag: str = "en"):
    """Measured duration of every synthesised narration line, in ms."""
    tts_dir = os.path.join(recording_dir, ".source", "tts-%s" % tag)
    out = []
    index = 0
    while True:
        path = os.path.join(tts_dir, "line-%03d.wav" % index)
        if not os.path.exists(path):
            break
        with wave.open(path, "rb") as w:
            ms = int(round(w.getnframes() * 1000.0 / w.getframerate()))
        out.append(ms)
        index += 1
    if not out:
        raise SystemExit(
            "plan_timing: no speech found in %s -- synthesise it first "
            "(python3 qnx/docs/video/synth_lines.py)" % tts_dir
        )
    return out


def measured_action_cost(recording_dir: str):
    """Sum of the measured action cost (steps + assertions) of a rehearsal.

    Only used to project the total duration. It never feeds back into the
    hold times, because that is what turns the plan into a moving target.
    """
    report_path = os.path.join(recording_dir, "demo-report.json")
    if not os.path.exists(report_path):
        return None
    with open(report_path, encoding="utf-8") as fh:
        report = json.load(fh)
    total = 0
    found = False
    for entry in report.get("assertions", []):
        if "stepsMs" in entry and "assertMs" in entry:
            total += entry["stepsMs"] + entry["assertMs"]
            found = True
    return total if found else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recording", default=os.path.join(HERE, "recording"))
    parser.add_argument("--config", default=os.path.join(HERE, "demo.json"))
    parser.add_argument("--gap-ms", type=int, default=600,
                        help="silence wanted between one line's end and the next")
    parser.add_argument("--min-hold-ms", type=int, default=400)
    parser.add_argument("--apply", action="store_true",
                        help="write the corrected holdMs values into the config")
    args = parser.parse_args()

    with open(args.config, encoding="utf-8") as fh:
        config = json.load(fh)
    spoken = speech_durations(args.recording)
    scenes = config["scenes"]
    if len(spoken) != len(scenes):
        raise SystemExit(
            "plan_timing: %d speech lines but %d scenes" % (len(spoken), len(scenes))
        )

    total_speech = 0
    total_hold = 0
    for scene, speech in zip(scenes, spoken):
        hold = max(args.min_hold_ms, speech + args.gap_ms)
        scene["holdMs"] = int(hold)
        total_speech += speech
        total_hold += hold

    action = measured_action_cost(args.recording)
    print("plan_timing: %d scenes, %d ms of speech, gap %d ms"
          % (len(scenes), total_speech, args.gap_ms))
    print("plan_timing: holds are set from the speech, so every line fits "
          "on any machine")

    if action is None:
        print("plan_timing: no measured action cost yet -- duration unknown "
              "until the first rehearsal")
    else:
        projected = action + total_hold
        print("plan_timing: measured action cost %d ms, projected duration "
              "%d ms (%.1f s)" % (action, projected, projected / 1000.0))
        if projected > LIMIT_MS:
            print("plan_timing: WARNING -- projected duration exceeds the "
                  "3-minute limit by %d ms" % (projected - LIMIT_MS))
        else:
            print("plan_timing: %.1f s of headroom under the 3-minute limit"
                  % ((LIMIT_MS - projected) / 1000.0))

    if args.apply:
        with open(args.config, "w", encoding="utf-8") as fh:
            json.dump(config, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        print("plan_timing: wrote %s" % args.config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
