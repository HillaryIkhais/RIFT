# RIFT-QNX demo video — recording rig and regeneration

> **Superseded (2026-12-11):** the submission film is now
> `film/RIFT-DEMO.mp4` (see `film/README.md`) - a directed motion-design
> film built from actual CLI captures. The browser-terminal recording
> documented below is kept as a previous concept and as an alternative
> regeneration path; its rig and honesty rules remain accurate for that
> artefact.

`recording/recording.voiceover.mp4` is the earlier submission video: 130.6 s,
1920×1080, public-video-safe (local `espeak-ng` narration, no music, no
copyrighted material). It records the **real CLI** running in a browser
terminal against the committed fixtures. It is a host-tool demo: no QNX
SDP or QEMU exists on the recording machine, the video says so on screen
and in narration, and the tool itself reports that (`doctor`, and
`replay` exiting 3 instead of inventing a result).

The recording rig enforces two rules so the video cannot lie:

1. **Only whitelisted commands run.** `demo_server.py` holds an explicit
   table of command strings → argv. Anything else is refused, and a
   command is never assembled from browser input.
2. **The headline is derived from real output.** The status strip shows a
   verdict only if the expected marker is present in the command's actual
   combined stdout/stderr; otherwise it says the marker was not found.
   The driver additionally asserts exit codes and headline markers
   per scene (13/13 passed on the committed take).

## Files

| File | Purpose |
|---|---|
| `demo.json` | 13 scenes: narration text (`say`), steps, assertions, `holdMs` |
| `demo_server.py` | Local terminal server (`--port 8765 --log <file>`) |
| `terminal.html` / `card.html` | Terminal UI / title & end cards |
| `synth_lines.py` | Synthesise one `espeak-ng` WAV per scene from `demo.json` |
| `plan_timing.py` | Set each `holdMs` = measured speech + gap (structural fit) |
| `build_narration.py` | Mix narration, write `captions.en.srt` **and** `.ass`, write `fit.en.json` |
| `measure_lines.py` / `measure_typing.py` | Helpers used to size lines / measure the driver's typing cost |
| `recording/` | Take artefacts: `timeline.json`, `lines.json`, `demo-report.json`, `fit.en.json`, captions, narration (gitignored), finished mp4, `verify-sheet.png` |

## Timing model

A scene window is `steps + assertions + hold`. Instead of chasing
machine-dependent step times with a plan (which turned out to be a moving
target on a loaded machine), the narration is **anchored to the end of
the scene's action** — the moment its output is actually on screen — and
each `holdMs` is set to `speech + gap`. A line therefore always finishes
before the next scene starts, on any machine. `fit.en.json` reports the
per-line overrun against the actual take; the committed take has
**0 ms total drift**. Projected duration is reported by `plan_timing.py`
from the last rehearsal's measured action cost.

## Regenerate

Prerequisites: `node` + Playwright (the `record-verified-demo` skill's
driver), `espeak-ng`, `ffmpeg`. **Caption burning needs an ffmpeg built
with libass** — the Homebrew ffmpeg on the recording machine has no
`subtitles` filter. Use the free static binary instead:

```sh
python3 -m pip install --target /tmp/rift-pydeps imageio-ffmpeg
export FFMPEG_BIN=/tmp/rift-pydeps/imageio_ffmpeg/binaries/ffmpeg-macos-aarch64-v9.0
```

> Run pip from a directory without a stray `inspect.py` on `sys.path`
> (one in `/tmp` shadowed the stdlib module during development).

Then:

```sh
# 1. terminal server (whitelisted real CLI commands)
python3 qnx/docs/video/demo_server.py --port 8765 --log /tmp/rift-demo.log &

# 2. speech from the scene script (demo.json is the single source)
python3 qnx/docs/video/synth_lines.py

# 3. hold times from measured speech
python3 qnx/docs/video/plan_timing.py --apply

# 4. rehearse (no video), then record for real
node ~/.config/opencode/skills/record-verified-demo/scripts/driver.mjs \
    qnx/docs/video/demo.json --rehearse
node ~/.config/opencode/skills/record-verified-demo/scripts/driver.mjs \
    qnx/docs/video/demo.json

# 5. narration + captions, anchored to when each result appears on screen
python3 qnx/docs/video/build_narration.py qnx/docs/video/recording en

# 6. mux + burn captions. Burn the ASS, not the SRT: an SRT rendered
#    through libass defaults to a 384x288 PlayRes and the captions fill
#    the frame. The ASS carries its own 1920x1080 PlayRes.
FFMPEG_BIN=$FFMPEG_BIN python3 \
  ~/.config/opencode/skills/record-verified-demo/scripts/finish.py \
  qnx/docs/video/recording --size 1920x1080 \
  --srt qnx/docs/video/recording/captions.en.ass
```

After muxing, read `recording/verify-sheet.png` and `recording/fit.en.json`
and confirm: duration < 180 s, total drift 0 ms, and every scene shows
what its narration line describes.

## Notes / gotchas found while building this

- The driver's hard-coded 3 s assertion poll fails on a busy machine
  (a 0.2 s command can take 10 s under load); the timeout is configurable
  per scene (`expectTimeoutMs` in `demo.json`, 20 s / 30 s for the test
  scene).
- Long commands are entered with `fill`, not `type`: per-character
  typing costs ~21 ms/char idle and far more under load, and it is the
  dominant source of timing variance. `fill` still leaves the exact
  command visible in the terminal, and each scene asserts its echo.
- The skill's `voiceover.py` `amix`+`apad` graph ran away (74 MB for a
  114 s track); `build_narration.py` is a bounded, deterministic,
  stdlib-only mixer instead.
- Do not run rehearsals in parallel: concurrent Chrome instances
  contend and inflate timings (observed: 114 s solo vs 276 s overlapped).
