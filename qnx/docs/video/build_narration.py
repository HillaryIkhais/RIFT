#!/usr/bin/env python3
"""Build the RIFT-QNX demo narration track, captions and fit report.

This replaces the skill's `voiceover.py` mixing step, whose `amix`+`apad`
filter graph ran away on this machine and produced an unbounded narration
file. The mixer here is deterministic, bounded and stdlib-only.

Where a line is placed
----------------------

The narration is not laid on a fixed grid. Each line is anchored to the
moment its subject is actually on screen:

  * a scene that runs a command anchors its line to the instant the
    command's output has finished rendering -- the driver records how long
    that scene's steps and assertions took, and the terminal only sets the
    exit code after the last output line is drawn;
  * a scene that only shows a card (the title card, the end card) anchors
    its line to the start of the scene, because the card is the subject.

Because the hold time of a scene is set to the length of its line plus a
gap (see `plan_timing.py`), a line always finishes before the next scene
begins -- no matter how long the machine takes to run the command. The fit
is structural, not a race against a stopwatch.

The captions are generated from the same script as the speech, so they can
never disagree with it, and the fit report compares each line's *spoken*
length against the time available before the next line starts, so an
overrunning line is reported rather than silently overlapping the next one.

Usage:

    python3 qnx/docs/video/build_narration.py qnx/docs/video/recording
"""
from __future__ import annotations

import array
import json
import os
import shutil
import subprocess
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))


def _read_wav(path: str):
    with wave.open(path, "rb") as w:
        params = w.getparams()
        frames = w.readframes(w.getnframes())
    return params, frames


def speech_durations(tts_dir: str):
    """Measured duration of every synthesised narration line, in ms."""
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
    return out


def build_mix(lines, tts_dir: str, total_ms: int, rate: int):
    """Mix every line at its offset into one mono 16-bit buffer."""
    total_frames = int(round(total_ms / 1000.0 * rate))
    mixed = array.array("h", [0]) * total_frames

    for index, line in enumerate(lines):
        path = os.path.join(tts_dir, "line-%03d.wav" % index)
        if not os.path.exists(path):
            raise SystemExit("build_narration: missing speech file: %s" % path)
        params, frames = _read_wav(path)
        if params.nchannels != 1 or params.sampwidth != 2:
            raise SystemExit(
                "build_narration: expected mono 16-bit speech, got %d channels "
                "/ %d bytes" % (params.nchannels, params.sampwidth)
            )
        if params.framerate != rate:
            raise SystemExit(
                "build_narration: speech rate %d does not match %d"
                % (params.framerate, rate)
            )

        samples = array.array("h")
        samples.frombytes(frames)
        offset = int(round(line["atMs"] / 1000.0 * rate))
        for i, value in enumerate(samples):
            pos = offset + i
            if pos >= total_frames:
                break
            # Saturating add, so overlapping lines cannot wrap around.
            current = mixed[pos] + value
            if current > 32767:
                current = 32767
            elif current < -32768:
                current = -32768
            mixed[pos] = current

    return mixed


def write_wav(path: str, samples, rate: int) -> None:
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())


def srt_time(ms: int) -> str:
    ms = max(0, int(ms))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def wrap_caption(text: str, width: int = 52) -> str:
    """Greedy word-wrap to at most `width` characters per line.

    Every word is kept, in order. (An earlier version capped the output
    at two lines and reconstructed the overflow with a set difference,
    which silently dropped any repeated word such as "in" or "the".)
    """
    lines, current = [], ""
    for word in text.split():
        candidate = (current + " " + word).strip()
        if len(candidate) > width and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return "\n".join(lines)


def ass_time(ms: int) -> str:
    """ASS timestamps are centiseconds: H:MM:SS.cc"""
    ms = max(0, int(ms))
    cs, ms = divmod(ms, 10)
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return "%d:%02d:%02d.%02d" % (h, m, s, cs)


def write_ass(path: str, placed, total_ms: int) -> None:
    """Write captions as ASS pinned to a 1920x1080 PlayRes.

    Rendering an SRT through libass without a PlayRes makes libass assume
    384x288, which scales a nominal 26pt font to fill the 1080p frame.
    An ASS file carries its own PlayRes, so the font size here is in
    true 1080p pixels.
    """
    header = (
        "[Script Info]\n"
        "Title: RIFT-QNX demo captions\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1920\n"
        "PlayResY: 1080\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,38,&H00FFFFFF,&H00FFFFFF,&H00000000,"
        "&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,80,80,150,1\n"
        # The title/end cards are centred vertically and carry the
        # fixture-disclosure box low on the frame, so their captions go
        # at the top, where the card is empty. Alignment 8 = top-centre.
        "Style: Top,Arial,38,&H00FFFFFF,&H00FFFFFF,&H00000000,"
        "&H80000000,-1,0,0,0,100,100,0,0,1,3,1,8,80,80,70,1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text\n"
    )
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(header)
        for idx, line in enumerate(placed):
            start = line["atMs"]
            end = min(start + line["spokenMs"], total_ms)
            text = wrap_caption(line["text"], width=58).replace("\n", "\\N")
            # First and last lines narrate the title/end cards.
            style = "Top" if idx in (0, len(placed) - 1) else "Default"
            fh.write("Dialogue: 0,%s,%s,%s,,0,0,0,,%s\n"
                     % (ass_time(start), ass_time(end), style, text))


def scene_anchors(recording_dir: str, scenes, hints=None):
    """When each scene's subject becomes visible, in ms from the take start.

    A scene that runs a command anchors to the end of its assertion: the
    terminal sets the exit code only after the last output line has been
    drawn, so that is exactly when the result is on screen. A scene marked
    `sceneStart` in the config (a title or end card) anchors to its own
    start, because the card is the subject of the line.
    """
    report_path = os.path.join(recording_dir, "demo-report.json")
    costs = {}
    if os.path.exists(report_path):
        with open(report_path, encoding="utf-8") as fh:
            report = json.load(fh)
        for entry in report.get("assertions", []):
            if "stepsMs" in entry and "assertMs" in entry:
                costs[entry["scene"]] = entry["stepsMs"] + entry["assertMs"]

    anchors = []
    for i, scene in enumerate(scenes):
        at = int(scene["atMs"])
        hint = (hints or {}).get(i, {})
        if hint.get("anchor") == "sceneStart":
            anchors.append(at)
            continue
        cost = costs.get(i)
        anchors.append(at if cost is None else at + cost)
    return anchors


def load_anchor_hints(config_path: str):
    """Per-scene anchor hints from the recording config, keyed by index."""
    if not config_path or not os.path.exists(config_path):
        return {}
    with open(config_path, encoding="utf-8") as fh:
        config = json.load(fh)
    hints = {}
    for index, scene in enumerate(config.get("scenes", [])):
        if scene.get("anchor"):
            hints[index] = {"anchor": scene["anchor"]}
    return hints


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    root = os.path.abspath(sys.argv[1])
    tag = sys.argv[2] if len(sys.argv) > 2 else "en"
    config_path = sys.argv[3] if len(sys.argv) > 3 else os.path.join(HERE, "demo.json")

    with open(os.path.join(root, "lines.json"), encoding="utf-8") as fh:
        lines_doc = json.load(fh)
    with open(os.path.join(root, "timeline.json"), encoding="utf-8") as fh:
        timeline = json.load(fh)

    lines = lines_doc["lines"]
    scenes = timeline["scenes"]
    total_ms = int(timeline["durationMs"])

    tts_dir = os.path.join(root, ".source", "tts-%s" % tag)
    if not os.path.isdir(tts_dir):
        raise SystemExit("build_narration: no speech directory: %s" % tts_dir)

    first = os.path.join(tts_dir, "line-000.wav")
    params, _ = _read_wav(first)
    rate = params.framerate
    spoken = speech_durations(tts_dir)
    if len(spoken) != len(lines):
        raise SystemExit("build_narration: %d speech files but %d lines"
                         % (len(spoken), len(lines)))

    # Anchor every line to the moment its subject is on screen.
    hints = load_anchor_hints(config_path)
    anchors = scene_anchors(root, scenes, hints)
    placed = []
    for i, line in enumerate(lines):
        placed.append({
            "atMs": max(int(line["atMs"]), anchors[i]),
            "text": line["text"],
            "spokenMs": spoken[i],
        })

    mixed = build_mix(placed, tts_dir, total_ms, rate)
    wav_path = os.path.join(root, "narration.%s.wav" % tag)
    write_wav(wav_path, mixed, rate)

    m4a_path = os.path.join(root, "narration.%s.m4a" % tag)
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        subprocess.run(
            [ffmpeg, "-y", "-i", wav_path, "-c:a", "aac", "-b:a", "160k",
             "-t", "%.3f" % (total_ms / 1000.0), m4a_path],
            check=True, capture_output=True, text=True,
        )
    os.remove(wav_path)

    # ---- captions, from the same script as the speech ------------------
    srt_path = os.path.join(root, "captions.%s.srt" % tag)
    with open(srt_path, "w", encoding="utf-8") as fh:
        for index, line in enumerate(placed, start=1):
            start = line["atMs"]
            end = min(start + line["spokenMs"], total_ms)
            fh.write("%d\n" % index)
            fh.write("%s --> %s\n" % (srt_time(start), srt_time(end)))
            fh.write(wrap_caption(line["text"]) + "\n\n")

    # ASS twin of the SRT, with a true 1920x1080 PlayRes. This is the file
    # finish.py should burn: `finish.py --srt captions.en.ass`.
    ass_path = os.path.join(root, "captions.%s.ass" % tag)
    write_ass(ass_path, placed, total_ms)

    # ---- fit report ----------------------------------------------------
    report = []
    total_drift = 0
    for index, line in enumerate(placed):
        start = line["atMs"]
        spoken_ms = line["spokenMs"]
        end = start + spoken_ms
        if index + 1 < len(placed):
            next_start = placed[index + 1]["atMs"]
            available = next_start - start
        else:
            available = total_ms - start
        overrun = spoken_ms - available
        if overrun > 0:
            total_drift += overrun
        report.append({
            "index": index,
            "text": line["text"],
            "atMs": start,
            "sceneAtMs": int(lines[index]["atMs"]),
            "spokenMs": spoken_ms,
            "availableMs": available,
            "overrunMs": overrun,
        })

    fit_path = os.path.join(root, "fit.%s.json" % tag)
    with open(fit_path, "w", encoding="utf-8") as fh:
        json.dump({"tag": tag, "totalDriftMs": total_drift, "lines": report},
                  fh, indent=2)

    print("build_narration: %s" % m4a_path)
    print("build_narration: %s" % srt_path)
    print("build_narration: %s" % ass_path)
    print("build_narration: %d lines, %d ms track, total drift %d ms"
          % (len(placed), total_ms, total_drift))
    for item in report:
        flag = "  <-- OVERRUN" if item["overrunMs"] > 0 else ""
        print("  line %2d  at %6d ms  spoken %6d ms  available %6d ms  overrun %+5d ms%s"
              % (item["index"], item["atMs"], item["spokenMs"],
                 item["availableMs"], item["overrunMs"], flag))
    return 1 if total_drift > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
