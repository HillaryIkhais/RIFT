# RIFT-QNX demo film - production notes

## What this is

`RIFT-DEMO.mp4` (160 s, 1920x1080, 30 fps, H.264 + AAC) is the Devpost
submission film. It replaces the earlier screen-recording concept
(`../recording/`, a browser-terminal capture). Composition, motion and
sound design are code (`film.html` deterministic `seek(t)` engine,
`render.mjs`, `audio.py`); nothing is a flattened, uneditable render.

## Runtime and evidence captured

All numbers and CLI lines on screen were captured from real runs of the
tool on the recording machine (Apple M3, macOS) on 2026-12-11 and stored
verbatim in `evidence/`:

| Evidence | Command | Result |
|---|---|---|
| `doctor.txt` | `rift-qnx doctor` | exit 0; `qcc`/`qnxrun`/`traceprinter`/QEMU `not on PATH`; host analysis available |
| `analyze_blocking.txt` | `rift-qnx analyze --trace sample_blocking... --pool-maximum 4` | exit 1; `RECEIVE_RESERVE_EXHAUSTED`; min reserve 0; 248.1 ms at zero reserve (budget 50.0 ms) |
| `analyze_deferred.txt` | same, deferred fixture | exit 0; `PASS`; min reserve 3 |
| `freeze.txt` | `rift-qnx freeze ... RIFT-QNX-INC-DEMO` | exit 0; manifest SHA-256; integrity intact |
| `verify_fix.txt` | `rift-qnx verify-fix ... deferred_handler` | exit 0; `FIX_VERIFIED` |
| `replay.txt` | `rift-qnx replay ...` | exit 3; `INSUFFICIENT` (`qnxrun` not found) |
| `rm_source_grep.txt` | `grep` on `resmgr_main.c` | `resmgr_attach`, `thread_pool_start`, `_RESMGR_NOREPLY`, `MsgReply(pending.rcvid, pending.nbytes)` |
| `capture_grep.txt` | `grep` on `capture_run.sh` | real `tracelogger -r ... -F1 -F2 -F7`, `traceprinter -f`, `pidinfo -T` |

Test suite at capture time: `python3 qnx/tests/run_all.py` - 91 checks
(68 Python + 23 C), all passing (the closing frame states this).

## Scenario choice (and a rejected alternative)

The brief suggested the original RIFT incident scenarios (incorrect
refund, unauthorised email, cancellation after shipment). Those exist
only in the original `rift/` project, not in the QNX submission, so
using them would misrepresent the QNX entry. The film uses the QNX
project's real, implemented scenario instead: a blocking resource-manager
handler exhausts the receive reserve under load, and the deferred-reply
correction is verified against the same trace, pool and contract.

## QNX connection - what is shown, what is not

Shown, genuinely:

- The host tool analysing a trace in real QNX 8.0 `traceprinter` format.
- The actual QNX target source (`qnx/target/resource_manager/`), written
  against the QNX 8.0 resource-manager API.
- The real capture commands from `qnx/target/scripts/capture_run.sh`.

Not shown, because it did not happen:

- No live QNX SDP 8.0 target or QEMU guest was booted on the recording
  machine (Apple Silicon, no SDP, no QEMU). The film says this on screen
  (Scene 06 strip) and the tool itself reports it (`doctor` output,
  `replay` returning INSUFFICIENT with exit 3). No simulated boot,
  terminal or QNX footage is presented as real.
- The traces are committed fixtures in exact `traceprinter -f` format,
  labelled as such in Scene 04. A live capture would use the identical
  format through the capture script shown in Scene 06.

This is the eligible host-based-tool route: a tool that genuinely
analyses and verifies software targeting QNX 8.0. It does not claim the
whole application runs natively on QNX; the resource manager and clients
under `qnx/target/` are the QNX-side components, and they have not yet
been compiled (no `qcc` on this machine) - see `qnx/docs/AGENTS.md`.

## Sound

- Narration: Kokoro-82M `af_bella` voice (free, open-source neural TTS,
  Apache-2.0; model from `hexgrad/Kokoro-82M` on Hugging Face, then fully
  offline). It replaced espeak-ng and the macOS Samantha voice, which
  sounded robotic. No API key, no cloud TTS, no copyrighted audio.
- Pulse, ticks and the verification tone: synthesised in `audio.py`
  (decaying sine bursts). Original work, no external media.
- Final mix loudnormed to -14 LUFS at encode time (see README).

## Assets and licensing

| Asset | Source | Rights |
|---|---|---|
| CLI output, source lines, numbers | Captured from this repository at production time (`evidence/`) | MIT (this repo) |
| Narration voice | Kokoro-82M `af_bella` (Apache-2.0, weights included) | Free for commercial use under Apache-2.0; runs locally, model downloaded from Hugging Face |
| Pulse / ticks / tone | Synthesised in `audio.py` | Original work |
| Fonts | System fonts (SF/system-ui, SF Mono/Menlo) rendered by Chromium on macOS | System fonts |
| Music | None (synthesized pulse only) | n/a |

No stock footage, no AI imagery, no third-party logos, no copyrighted
music.
