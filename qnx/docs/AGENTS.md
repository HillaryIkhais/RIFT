# RIFT-QNX — Agent Instructions

**Invariant**: The receive-reserve must never hit zero during active request load. Evidence verifies this, not model inference.

---

## Honesty

### Honesty Table: Real / Real but simplified / Fixture / Not built

| Component | Status | Evidence |
|---|---|---|
| Trace parser | **Real** | Parses QNX SDP 8.0 `traceprinter -f <file>` output: cycle-stamped `t:0x...` timestamps converted via `TRACE_CYCLES_PER_SEC`, `pid:`/`tid:` params, multi-line `PROCESS :PROCCREATE_NAME` records (indented or flush left), COMM labels `SND_MESSAGE`/`REC_MESSAGE`/`REPLY_MESSAGE`/`MSG_ERROR` plus the `SMSG`/`RMSG`/`REPLY` aliases. `test_trace_parser.py` — 12/12, and `test_target_contract.py` — 23/23 against a sample in the documented QNX 8.0 format |
| Identity discovery | **Real** | Target PID by process name, worker TIDs, client PIDs/TIDs derived from the trace; the RM main thread (`tid == pid`) is excluded from reserve accounting. `qnx/host/rift_qnx/analysis/identity.py` |
| Violation detection | **Real** | `test_receive_reserve.py` — 11/11. Emits `RECEIVE_RESERVE_EXHAUSTED`, `CLIENT_SEND_BLOCKING`, `POOL_MAX_EXHAUSTED`, `HANDLER_BLOCKING`, `RESPONSE_BUDGET_BREACH`, `INSUFFICIENT_TRACE` |
| Frozen bundle / hash seal | **Real** | Seal computed over the bytes on disk; tampering with any artifact is detected and blocks replay/verification. Demonstrated live in `qnx/docs/demo.py`; `test_pipeline.py` — 15/15 |
| CLI exit-code contract | **Real** | 0 = pass/fix verified, 1 = verified violation, 2 = insufficient evidence, 3 = tool/environment failure (usage errors included, so they never collide with 2). `test_cli.py` — 16/16 |
| Orchestration pipeline | **Real** | `capture → analyze → freeze → replay → verify-fix → ci` in `qnx/host/rift_qnx/capture/pipeline.py`; `test_pipeline.py` — 15/15 |
| QEMU replay transport | **Real, unexercised against a guest** | `qnx/host/rift_qnx/replay/qemu_replay.py`. The command line is checked by `test_qemu_replay.py` — 14/14: the virtio NIC is attached with the documented `netdev` property (never `netid`, which makes QEMU abort before boot), the host-forwarded ssh port is present, a failed boot never reports a successful replay, a reachable port alone is not a completed replay, a failed push or capture run stops the pipeline, and missing trace artifacts cannot yield success. **Never executed against a real guest** — no QEMU or image on this machine. |
| Deferred-reply exactly-once invariant | **Real** | `qnx/tests/test_request_queue.c` — 23/23. The pending-request queue is plain POSIX, so it is exercised with real threads under contention (4 producers, 4 consumers, a 16-slot queue). Validated by mutation: a lost receive id, an overwritten slot, a pop that ignores shutdown and a shutdown that never broadcasts each make the suite fail. |
| QNX target code | **Real, unexercised** | `qnx/target/resource_manager/` and `qnx/target/clients/` are written against the QNX 8.0 API (`resmgr_attach`, `iofunc_func_init`, `io_funcs.read`/`io_funcs.write`, `iofunc_write_verify`, `thread_pool_create/start`, `MsgReply`, `_RESMGR_NOREPLY`). **They have never been compiled** — this machine has no QNX SDP, so `qcc` is absent. The API contract is nevertheless pinned down by `qnx/tests/test_target_contract.py` (see the next row). |
| QNX 8.0 target API contract | **Real** | `qnx/tests/test_target_contract.py` — 23/23. Checks the target sources against the QNX SDP 8.0 library reference: the I/O table must be filled by `iofunc_func_init()` and **never** written as a positional initializer, the write handler must use the documented return conventions (`_IO_SET_WRITE_NBYTES` + `EOK`, an errno on failure, `_RESMGR_NOREPLY` for a deferred reply), the device must register a real `iofunc_attr_t`, the QNX header order must be `iofunc.h → resmgr.h → dispatch.h`, and the thread-pool functions must be cast as in QNX's own reference example. Validated by mutation: reinstating a positional initializer or the shared-object Makefile each make the suite fail. |
| Two-variant build isolation | **Real** | `rift_resmgr` and `rift_resmgr_deferred` compile into per-variant object directories (`obj/blocking/`, `obj/deferred/`), so the `-DDEFAULT_MODE` of one cannot leak into the other. Proven by running the real Makefile against a recording stub compiler (`test_target_contract.py`) and re-proven in CI, which fails the build if the two binaries hash identically. **This was a real defect:** the previous Makefile shared one object set, so the "corrected" binary was a byte-for-byte copy of the faulty baseline. |
| CI compile path | **Real, unexercised** | `.github/workflows/build-qnx80.yml` installs QNX SDP 8.0 headlessly on a GitHub runner using QNX's documented recipe, activates the licence through an options file, scrubs every credential from the log, releases the activation at the end of the job, compiles all four binaries, and uploads them with their hashes. It skips cleanly until the three myQNX secrets exist. **Never executed**, because the secrets are not in the repository yet. |
| Kernel-trace capture path | **Real, unexercised** | `qnx/target/scripts/capture_run.sh` runs the real `tracelogger -c -w -b 256 -k 8 -f <file> -F1 -F2 -F7` and `traceprinter -f <file> -o <file>` invocations from the QNX 8.0 Utilities Reference, in **linear** mode (ring mode only writes the event file on `SIGINT` and overwrites its kernel buffer as it wraps), with the `PROCESS`/`THREAD`/`COMMUNICATION` classes kept and kernel calls, interrupts and system events **disabled** (`-F` disables a class). Process and thread inventory comes from `pidin`, which is the QNX 8.0 utility — `pidinfo` was its QNX 6.x name and does not exist in QNX 8.0. `traceprinter` checks for a valid QNX licence key before it runs, so when the target has no activated licence the raw `.kev` is preserved and the host normalizes it instead. **Never executed against a live QNX kernel.** |
| QNX host build path | **Real, unexercised** | `qnx/target/scripts/qnx_docker_build.sh` builds the four target binaries inside an x86-64 Linux container (`docker run --platform linux/amd64`) with the SDP mounted read-only, for development on an Apple Silicon Mac. The container's x86-64 userland and toolchain were verified to work; the QNX cross-compiler itself has not been run because no SDP is available here. |
| Environment provenance | **Real** | `qnx/target/scripts/record_environment.sh` records the SDP version, host OS and architecture, `qcc -Vgcc_ntox86_64` version, target variant and QEMU version as JSON. A result is only reproducible if the environment that produced it is known. |
| QEMU replay path | **Real, unexercised** | `qnx/host/rift_qnx/replay/qemu_replay.py` boots a QNX 8.0 guest, pushes the capture script and binaries into it, runs the workload inside the guest and retrieves the fresh trace. **Never executed** — no QEMU or image on this machine. |
| Reproduction | **Real but simplified** | The replay path re-executes the workload on a QNX target through `qnxrun`/`ssh` and compares the fresh trace against the frozen one. In this repo it has only been exercised against the committed fixtures. |
| Fix verification | **Real, fixture-backed** | The *mechanism* is real — the candidate build is re-evaluated against the identical contract and workload. The *evidence* in the demo is the committed deferred-reply fixture, not a live QNX capture. |
| Demo traces | **Fixture** | `qnx/tests/fixtures/*.traceprinter.txt` are synthetic kernel traces written in the exact format QNX 8.0 `traceprinter` produces, regenerated deterministically by `qnx/tests/fixtures/make_fixtures.py`. They are **not** captures of a live QNX run, and every screen that shows them says so. |
| Video demo | **Real, fixture-backed** | Submission film: `qnx/docs/video/film/RIFT-DEMO.mp4` — 160 s, 1920×1080, 30 fps. A directed motion-design film whose product scenes show actual CLI output captured from real runs (`film/evidence/`); narration fit-checked (every line ends ≥1.7 s before the next cue). It labels the trace input a committed fixture and states that no live QNX SDP/QEMU exists on the recording machine, which the tool itself also reports (`doctor`, `replay` → exit 3). It is **not** footage of a live QNX target, and nothing simulates one. The earlier browser-terminal recording (`qnx/docs/video/recording/`, 130.6 s) is superseded. Regeneration steps in `qnx/docs/video/film/README.md`. |

### Known Limits

1. **Nothing has run on QNX yet.** The QNX target C code, the `tracelogger`/`traceprinter` capture script and the `qnxrun`/`ssh` transports are written against the QNX SDP 8.0 documentation but have not been compiled or executed, because this development machine is an Apple M3 Mac with no QNX SDP and no QEMU. Every command that needs QNX exits **3** with an explicit environment error — it never reports success.

   Two things narrow that gap without pretending it is closed. First, the target sources are checked against the QNX SDP 8.0 library reference by `qnx/tests/test_target_contract.py`, which caught two defects that would have made the submission's central claim false: the resource manager's write handler was never installed (the I/O table was a positional initializer, so `write` sat in the `read` slot and the `write` slot was `NULL`), and the two build variants shared one set of object files, so the "corrected" binary was a copy of the faulty baseline. Second, `.github/workflows/build-qnx80.yml` performs the real compile on a GitHub runner with the SDP installed headlessly, so no multi-gigabyte download is needed locally. It has not run yet either: it needs three myQNX repository secrets that are not in the repository.

2. **The fixtures are synthetic.** They are byte-for-byte in real `traceprinter` format, but the scheduling is constructed, not captured. A live capture uses the identical format.

3. **Replay is not schedule-exact.** QEMU/QNX real-time scheduling does not guarantee an identical instruction interleaving. What is reproduced is the *failure class and the measured invariant*, not the nanosecond sequence.

4. **Unknown time base ⇒ no verdict.** A cycle-stamped trace whose header lacks `TRACE_CYCLES_PER_SEC` yields `INSUFFICIENT_TRACE`, never a PASS and never a fabricated duration.

5. **The video is a host-tool demo, not live QNX footage.** A recording of the loop running on a real QNX 8.0 target still requires the SDP; the committed video says so on screen and in its narration rather than implying otherwise.

6. **Not a production deployment.** This is a developer assurance tool. There is no live system it is deployed against.

### Real / Real but simplified / Fixture / Not built

- **Real**: trace parser, identity discovery, invariant detector, hash sealing, tamper detection, exit-code contract, CLI, orchestration pipeline, deterministic verification, deferred-reply exactly-once invariant, environment-provenance recorder, the QNX 8.0 target API contract and build-variant isolation checks, CI log scrubber, recorded demo video (fixture-backed, labelled as such)
- **Real but simplified**: end-to-end replay against a live QNX target (only fixture-backed here)
- **Real, unexercised**: the QNX 8.0 target code, the kernel-trace capture path and the CI compile path (written against the official QNX 8.0 API, never compiled or run)
- **Fixture**: the demo traces (synthetic, real-format, deterministically regenerable)
- **Not built**: QEMU boot image; a live-QNX-target recording (the committed video is fixture-backed and labelled as such)

---

## Non-Discoverable Invariants

1. Raw trace file integrity (SHA-256 over the bytes on disk) must match the sealed manifest — including the raw `.kev` when one exists.
2. Normalized trace events must preserve process and thread identity; identity is discovered from the trace, never assumed.
3. The resource-manager main thread (`tid == pid`) is never counted as receive reserve — it blocks in `thread_pool_start()` and is not a pool worker.
4. A receive-reserve violation is only classified when the zero-reserve interval exceeds the diagnostic budget (50 ms) *and* the interval overlaps an active request window.
5. `CLIENT_SEND_BLOCKING` requires a per-thread SEND duration **greater than** the diagnostic budget; brief queue waits are normal and are not violations.
6. `POOL_MAX_EXHAUSTED` requires *all* observed workers busy (none in RECEIVE) while requests are outstanding — a pool at its configured size is not itself a violation.
7. `min_reserve` is measured over the active request window; the start-up ramp-up is reported separately.
8. No fake numbers, timers, or metrics in the verdict path. Every reported duration is derived from parsed trace timestamps.

---

## Task-Level Definition of Done

Each test under `qnx/tests/fixtures/` must:

1. Parse the fixture file without error
2. Preserve pid/tid identity
3. Emit events with correct ordering
4. Produce deterministic output on re-run

The full demo script under `qnx/docs/demo.py` must:

1. Run every phase and record the outcome
2. Produce exit codes: 0 = all invariants passed, 1 = verified violation, 2 = insufficient evidence, 3 = environment failure
3. Export JUnit XML and HTML report
4. State the provenance of its evidence on screen

The one-command judge gate `python3 qnx/tests/run_all.py` must pass on a clean clone with no QNX SDP, no QEMU, and no third-party Python packages.

---

## Environment

- **Host**: any Python 3.10+ environment (analysis, tests, demo). No third-party dependencies.
- **Target**: QNX SDP 8.0, x86_64, in QEMU (`ntox86_64` boot image) or on physical QNX hardware.
- **Toolchain**: `qcc -Vgcc_ntox86_64` from QNX SDP 8.0; environment sourced with `qnxsdp-env.sh`.
- **QNX toolchain on the host**: optional — the host tests pass against fixtures and report the QNX environment as unavailable rather than silently skipping.
