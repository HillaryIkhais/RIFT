#!/usr/bin/env python3
"""Measure the driver's per-character typing cost, so timing can be planned.

The recording driver types one character at a time and reads the caret
position back after each keystroke, so the wall-clock cost of a `type` step
is more than its nominal per-character delay.

This script drives the real terminal page with the real driver action
semantics (one key event per character, with the configured delay) and
reports the measured cost per character. The result feeds
`plan_timing.py`, which needs to know how long a scene's typing step takes
before it can decide how much hold time the scene needs.

Usage:

    python3 qnx/docs/video/measure_typing.py
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.expanduser("~/.config/opencode/skills/record-verified-demo")

DRIVER = os.path.join(SKILL, "scripts", "driver.mjs")


def main() -> int:
    if not os.path.exists(DRIVER):
        raise SystemExit("measure_typing: driver not found at %s" % DRIVER)

    # The driver is the only thing that can produce the real keystroke
    # timings, so this script drives a throwaway config through it and then
    # reads the keystroke events it recorded.
    config_path = os.path.join(HERE, "typing_probe.json")
    probe = {
        "url": "http://127.0.0.1:8765",
        "viewport": {"width": 1280, "height": 720},
        "scenes": [
            {
                "say": "typing probe",
                "steps": [
                    {"action": "navigate", "url": "/", "waitUntil": "domcontentloaded"},
                    {"action": "click", "selector": "#cmd"},
                    {"action": "type", "selector": "#cmd",
                     "text": "x" * 60, "delay": 7},
                ],
                "expect": {"visible": ["#cmd"]},
                "holdMs": 200,
            }
        ],
        "recipe": {"zoom": 1.0, "size": "1280x720"},
    }
    with open(config_path, "w", encoding="utf-8") as fh:
        json.dump(probe, fh, indent=2)

    out_dir = os.path.join(HERE, ".typing-probe")
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)

    try:
        proc = subprocess.run(
            ["node", DRIVER, config_path, "--out", out_dir],
            cwd=SKILL, capture_output=True, text=True, timeout=180,
        )
    finally:
        try:
            os.remove(config_path)
        except OSError:
            pass

    # The driver names its sidecars after the output directory's basename.
    events_path = os.path.join(out_dir, ".source", "typing_probe.events.json")
    if not os.path.exists(events_path):
        candidates = [
            os.path.join(out_dir, ".source", name)
            for name in os.listdir(os.path.join(out_dir, ".source"))
            if name.endswith(".events.json")
        ]
        if candidates:
            events_path = candidates[0]
    if not os.path.exists(events_path):
        print(proc.stdout[-2000:], file=sys.stderr)
        print(proc.stderr[-2000:], file=sys.stderr)
        raise SystemExit("measure_typing: no events sidecar was produced")

    with open(events_path, encoding="utf-8") as fh:
        events = json.load(fh)
    keys = [e for e in events if e.get("type") == "key"]
    if len(keys) < 10:
        raise SystemExit("measure_typing: only %d keystrokes recorded" % len(keys))

    span = keys[-1]["t"] - keys[0]["t"]
    per_char = span / max(1, len(keys) - 1)
    result = {
        "chars": len(keys),
        "spanMs": span,
        "perCharMs": round(per_char, 2),
        "configuredDelayMs": 7,
        "overheadMs": round(per_char - 7, 2),
    }
    print("measure_typing: %d keystrokes in %d ms -> %.1f ms/char "
          "(%.1f ms overhead beyond the %d ms delay)"
          % (len(keys), span, per_char, per_char - 7, 7))

    path = os.path.join(HERE, "typing_cost.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
        fh.write("\n")
    print("measure_typing: wrote %s" % path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
