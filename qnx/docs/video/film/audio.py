#!/usr/bin/env python3
"""Mix the film narration and synthesized sound design, write captions.

Voice: per-scene Kokoro WAVs from synth_kokoro.py, placed at fixed scene
offsets (the film timeline is deterministic, so fit is exact).
Sound design: synthesized in code (no external assets, nothing to license):
  - a restrained low pulse under the hook (0-13 s),
  - a soft tick at each scene change,
  - a quiet two-note success tone when FIX_VERIFIED lands (~108.5 s).
The mix is written un-normalised; loudnorm to -14 LUFS happens in the
final encode (see README.md in this folder).

Also writes RIFT-CAPTIONS.srt from the same lines and offsets, so the
captions can never disagree with the speech.

Usage: python3 audio.py
"""
import array
import json
import math
import os
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
RATE = 44100
TOTAL_S = 160.0
# Scene line start offsets in seconds (matches film.html timeline).
STARTS_S = [1.0, 14.0, 39.0, 57.0, 79.0, 93.0, 119.0, 146.0]


def read_wav(path):
    with wave.open(path, "rb") as w:
        return w.getframerate(), array.array("h", w.readframes(w.getnframes()))


def add_tone(buf, start_s, freq, dur_s, peak, decay=6.0):
    start = int(start_s * RATE)
    n = int(dur_s * RATE)
    for i in range(n):
        pos = start + i
        if pos >= len(buf):
            break
        t = i / RATE
        v = peak * math.sin(2 * math.pi * freq * t) * math.exp(-decay * t)
        buf[pos] = max(-32768, min(32767, buf[pos] + int(v * 32767)))


def main():
    with open(os.path.join(HERE, "voice_durations.json")) as fh:
        vd = json.load(fh)
    lines, durations = vd["lines"], vd["durationsMs"]

    total = int(TOTAL_S * RATE)
    mix = array.array("h", [0]) * total

    for idx, start_s in enumerate(STARTS_S):
        path = os.path.join(HERE, "voice", "line-%02d.wav" % idx)
        rate, samples = read_wav(path)
        assert rate == RATE, (path, rate)
        off = int(start_s * RATE)
        for i, v in enumerate(samples):
            pos = off + i
            if pos >= total:
                break
            mix[pos] = max(-32768, min(32767, mix[pos] + v))

    # Sound design (synthesized, original).
    t = 0.4
    while t < 12.5:  # hook pulse
        add_tone(mix, t, 68.0, 0.35, 0.10, decay=9.0)
        t += 0.85
    for s in [13.0, 38.0, 56.0, 92.0, 118.0, 145.0]:  # scene ticks
        add_tone(mix, s, 1800.0, 0.06, 0.045, decay=60.0)
    add_tone(mix, 108.5, 523.25, 0.9, 0.055, decay=3.5)   # verification tone
    add_tone(mix, 108.5, 783.99, 0.9, 0.04, decay=3.5)

    out = os.path.join(HERE, "mix.wav")
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(mix.tobytes())
    print("audio: wrote %s (%.1f s)" % (out, TOTAL_S))

    def srt_time(ms):
        ms = max(0, int(ms))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return "%02d:%02d:%02d,%03d" % (h, m, s, ms)

    def wrap(text, width=52):
        out_lines, cur = [], ""
        for word in text.split():
            cand = (cur + " " + word).strip()
            if len(cand) > width and cur:
                out_lines.append(cur)
                cur = word
            else:
                cur = cand
        if cur:
            out_lines.append(cur)
        return "\n".join(out_lines)

    srt_path = os.path.join(HERE, "RIFT-CAPTIONS.srt")
    with open(srt_path, "w", encoding="utf-8") as fh:
        for i, (text, ms, start_s) in enumerate(zip(lines, durations, STARTS_S), 1):
            start = int(start_s * 1000)
            fh.write("%d\n%s --> %s\n%s\n\n" % (
                i, srt_time(start), srt_time(start + ms), wrap(text)))
    print("audio: wrote %s" % srt_path)

    # Fit report: every line must end before the next starts (or film end).
    ok = True
    for i, (ms, start_s) in enumerate(zip(durations, STARTS_S)):
        nxt = STARTS_S[i + 1] if i + 1 < len(STARTS_S) else TOTAL_S
        slack = int(nxt * 1000) - (int(start_s * 1000) + ms)
        print("  line %d ends %+d ms relative to next cue" % (i, slack))
        ok = ok and slack >= 0
    print("audio: fit", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
