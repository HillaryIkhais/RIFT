# RIFT-QNX — Hackathon Changelog

## Branch Isolation

All QNX-specific development occurs on `qnx/resource-manager-assurance`,
branched from `origin/main`. The original RIFT branch (`main`) receives no
QNX commits and is left completely untouched.

```
$ git branch --show-current
qnx/resource-manager-assurance

$ git diff main -- rift/ demo_rift.py test_rift.py
(no output — byte-identical)
```

---

## Changes Since Fork (Nov 24, 2026)

### Core Architecture

| Component | Status |
|---|---|
| `qnx/target/` | QNX SDP 8.0 x86_64 source (resource manager, clients, scenarios, capture scripts) |
| `qnx/host/rift_qnx/` | Host-side Python tool (trace adapter, identity discovery, contract detector, capture pipeline, CLI, reports) |
| `qnx/tests/` | 114 checks across 6 Python suites + 1 C suite + a fixture generator |
| `qnx/docs/` | PRD.md, AGENTS.md (honesty table), demo.py |

### QNX Target

| File | Purpose |
|---|---|
| `qnx/target/resource_manager/src/resmgr_main.c` | Dual-mode resource manager: `resmgr_attach()` registers `/dev/rift_resmgr`; `thread_pool_create()`/`thread_pool_start()` build the pool; `blocking_handler()` (fault) vs `deferred_handler()` (fix); `completion_worker()` replies with `MsgReply()`; `iofunc_*` handlers |
| `qnx/target/resource_manager/src/request_queue.c` | Thread-safe pending-request queue (mutex + condvar); a freed slot is marked `rcvid == -1`; each receive id is replied exactly once |
| `qnx/target/resource_manager/include/request_queue.h` | Queue interface |
| `qnx/target/resource_manager/include/resmgr_main.h` | RM interface, modes and pool attributes |
| `qnx/target/resource_manager/Makefile` | Builds `rift_resmgr` (blocking) and `rift_resmgr_deferred` with `qcc -Vgcc_ntox86_64`; fails loudly without the toolchain. Each variant compiles its own copy of the shared sources into `obj/blocking/` and `obj/deferred/`, so the `-DDEFAULT_MODE` of one cannot leak into the other |
| `qnx/target/clients/src/load_client.c` | Concurrent client: N worker threads, each with its own `open()`, unique `op_id`, JSONL output, `budget_ns` |
| `qnx/target/clients/src/workload_controller.c` | Forks N client processes and merges their JSONL output |
| `qnx/target/clients/include/load_client.h` | Client interface |
| `qnx/target/clients/Makefile` | Builds `load_client` and `workload_controller` with `qcc -Vgcc_ntox86_64` |
| `qnx/target/scenarios/blocking-handler.yaml` | Baseline scenario, with `expected_diagnosis` for the CI gate |
| `qnx/target/scenarios/deferred-reply.yaml` | Corrected scenario, same workload |
| `qnx/target/scripts/capture_run.sh` | **Live kernel-trace capture**: `tracelogger -c -w -b 256 -k 8 -f "$KEV" -F1 -F2 -F7` (linear mode; `-F` *disables* a class), RM + workload launch, `pidin info` / `pidin threads`, `traceprinter -f "$KEV" -o "$TP"` (best effort — it needs an activated licence, so the raw `.kev` is always preserved for host-side normalization), `RIFT_CAPTURE_OK` trailer |
| `qnx/target/scripts/capture_trace.sh` | Standalone capture window; correct `-f` flags and SIGINT flush |
| `qnx/target/scripts/scrub_qnx_log.py` | Removes the myQNX password, the account e-mail (including the Software Center's `name_example_com` spelling) and every licence-key shape from QNX Software Center output before it is printed, because the CI log of a public repository is public |
| `qnx/target/scripts/run_qemu.sh` | Boots QNX 8.0 x86_64 in QEMU (`qemu-system-x86_64`) |
| `qnx/target/scripts/qnx_docker_build.sh` | Builds the four target binaries inside an x86-64 Linux container (`docker run --platform linux/amd64`) with the SDP mounted read-only — for development on an Apple Silicon Mac. The SDP is never copied into the repository. |
| `qnx/target/scripts/record_environment.sh` | Records the SDP version, host OS and architecture, `qcc -Vgcc_ntox86_64` version, target variant and QEMU version as JSON. A result is only reproducible if the environment that produced it is known. |

### Host Tool

| File | Purpose |
|---|---|
| `qnx/host/rift_qnx/adapters/traceprinter.py` | Parses **real** QNX SDP 8.0 `traceprinter -f` output: cycle stamps → µs via `TRACE_CYCLES_PER_SEC`, `pid:`/`tid:` params, multi-line `PROCESS :PROCCREATE_NAME`, COMM aliases (`SMSG`/`RMSG`/`REPLY`); refuses a verdict when the time base is unknown |
| `qnx/host/rift_qnx/analysis/identity.py` | Discovers the RM PID by process name, worker TIDs and client PIDs/TIDs **from the trace**; excludes the RM main thread (`tid == pid`) from reserve accounting |
| `qnx/host/rift_qnx/analysis/receive_reserve.py` | The contract detector. Corrected interval construction (between-transition intervals were dropped), false-green guard, budget in µs, `POOL_MAX_EXHAUSTED` redefined, `CLIENT_SEND_BLOCKING` requires > budget, reserve measured over the active request window |
| `qnx/host/rift_qnx/capture/trace_capture.py` | `CaptureStore` (runs/incidents/exports/ci under `.rift_store/qnx/`), `QnxrunTransport`, `SshTransport`, `QnxTargetRunner`, `CaptureEnvironmentError` |
| `qnx/host/rift_qnx/capture/pipeline.py` | The orchestration core: `analyze_trace` / `analyze_file` / `freeze_capture` / `replay_incident` / `verify_fix` / `run_ci`, plus JUnit + JSON + HTML artifact emission |
| `qnx/host/rift_qnx/capture/incident_bundle.py` | Hash-sealed bundle; the seal is computed over the bytes on disk, so re-opening and recomputing is meaningful; tamper detection; honest raw-trace naming (`trace.kev` vs `trace.traceprinter-source.txt`) |
| `qnx/host/rift_qnx/capture/target_manifest.py` | Records the target environment; `captured_at` is restored on load so the seal still verifies after a reload |
| `qnx/host/rift_qnx/capture/scenario.py` | Dependency-free YAML-subset scenario loader |
| `qnx/host/rift_qnx/cli.py` | The CLI: `doctor`, `build`, `run`, `analyze`, `freeze`, `replay`, `verify-fix`, `ci`; explicit exit codes; no command returns 0 without doing the work |
| `qnx/host/rift_qnx/reports/html_report.py` | Interactive HTML incident report |
| `qnx/host/rift_qnx/reports/junit_report.py` | JUnit XML; insufficient evidence is reported as skipped/error, never as a pass |
| `qnx/host/rift_qnx/capture/qemu_runner.py` | Boots a QNX 8.0 guest in QEMU and drives it over its forwarded sshd; implements the same runner interface, so replay / verify-fix / CI work unchanged over QEMU |
| `qnx/host/rift_qnx/replay/qemu_replay.py` | The QEMU replay itself: boot → wait for the guest → push the script and binaries → run the workload *inside* the guest with `tracelogger` attached → retrieve the fresh `.kev`, normalized trace and measurements. The virtio NIC is attached with the documented `netdev` property; the result tracks `guest_reachable`, `workload_executed` and `evidence_retrieved` separately, so a reachable port can never be mistaken for a completed replay |
| `qnx/host/rift_qnx/replay/verify_fix.py` | Deterministic remediation engine: cause classification (A = pool capacity, B = blocking handler) and bounded candidate selection. Wired into the live pipeline — the frozen diagnosis records the cause class |
| `qnx/host/rift_qnx/contracts/recovery_contract.py` | Pre-registered recovery contract, rollback plan and approval gate |

### Entry Points and Tooling

| File | Purpose |
|---|---|
| `qnx/bin/rift-qnx` | Executable wrapper — runs the CLI from a clone, no installation |
| `qnx/Makefile` | `make verify` (one-command judge gate), `make demo`, `make fixtures`, `make doctor`, `make ctest`, `make clean` |

### Tests

| File | Covers |
|---|---|
| `qnx/tests/run_all.py` | One-command suite runner (host tests + the original RIFT suite + the demo); prints the exact check total |
| `qnx/tests/test_trace_parser.py` | 12/12 — real `traceprinter` format, header, cycle→µs conversion, identity, COMM aliases, malformed input, unknown time base |
| `qnx/tests/test_receive_reserve.py` | 11/11 — detection, false-green guards, transient dips, dead workers, unknown time base, both fixtures |
| `qnx/tests/test_cli.py` | 16/16 — the exit-code contract, environment failures, tamper refusal, the QEMU transport |
| `qnx/tests/test_pipeline.py` | 15/15 — store, candidates, freeze/reload integrity, cause classification, replay, verify-fix, CI artifacts |
| `qnx/tests/test_qemu_replay.py` | 14/14 — the QEMU command line, the environment checks, a failed boot, a reachable port without a workload run, a failed push, a failed capture script, missing trace artifacts |
| `qnx/tests/test_request_queue.c` | 23/23 — the deferred-reply exactly-once invariant under contention; a shutdown that never releases a blocked consumer |
| `qnx/tests/fixtures/make_fixtures.py` | Deterministic fixture generator (byte-identical on re-run) |
| `qnx/tests/fixtures/sample_blocking.traceprinter.txt` | Baseline fixture — synthetic trace, real `traceprinter` format |
| `qnx/tests/fixtures/sample_deferred.traceprinter.txt` | Corrected fixture — same workload, deferred handler |

### Documentation

| File | Purpose |
|---|---|
| `qnx/README.md` | Entry point: the QNX connection, build & run instructions, the one-command verify, the exit-code contract |
| `qnx/docs/PRD.md` | Build-against product requirements and the binary definition of done |
| `qnx/docs/AGENTS.md` | Agent instructions, the full honesty table, and the known limits |
| `qnx/docs/demo.py` | The hero demo — every number comes from the real contract; it demonstrates tamper detection live |
| `qnx/HACKATHON_CHANGELOG.md` | This file |

---

## What is **not** real yet — stated plainly

| Item | State |
|---|---|
| QNX target binaries | **Never compiled.** This machine has no QNX SDP, so `qcc` is absent. The Makefiles fail loudly rather than producing a bad binary. |
| Live `.kev` capture | **Never executed.** `capture_run.sh` uses the invocations from the QNX 8.0 Utilities Reference, but no live kernel was traced here. |
| QNX target / replay / verify-fix against real evidence | **Not exercised.** Every such command exits **3** with an explicit environment error. |
| Demo traces | **Fixtures.** Synthetic, in real `traceprinter` format, deterministically regenerable. |
| Recorded video | **Not built.** `qnx/docs/demo.py` is a terminal demo. |

The full honesty table with evidence for each line is in
[`qnx/docs/AGENTS.md`](docs/AGENTS.md).

---

## Preserved Files (Unmodified)

The following RIFT 2.0 files are byte-identical to `main`:

- `rift/` — incident reconstruction engine (sim, recorder, miner, engine, llm adapter, board)
- `delta/` — side-effect firewall
- `demo_rift.py`, `demo_delta.py`, `demo_llm.py` — demos
- `test_rift.py`, `test_llm_adapter.py`, `test_delta.py` — existing tests
- `cli.py`, `mcp.py` — DELTA surface
- `SUBMISSION.md`

The root `README.md` gained a RIFT-QNX section (commit `0b7b99f`) and its
RIFT-QNX wording was corrected for accuracy on this branch; the RIFT and
DELTA sections are unchanged.

---

## Judge Questions — short answers, no spin

**Q: What exactly fails?**
A: A QNX resource manager whose handler blocks on I/O keeps every pool worker
busy, so no worker remains `RECEIVE`-blocked. Clients then `SEND`-block. The
contract RIFT-QNX checks is *minimum receive-blocked workers ≥ 1 during active
request load*.

**Q: Where is the QNX 8.0 connection?**
A: `qnx/target/resource_manager/src/resmgr_main.c` (`resmgr_attach()`,
`thread_pool_create()`/`thread_pool_start()`, `MsgReply()`,
`_RESMGR_NOREPLY`, `iofunc_write_verify()`),
`qnx/target/clients/src/load_client.c`,
`qnx/target/scripts/capture_run.sh` (`tracelogger`/`traceprinter`/`pidin`),
and `qnx/host/rift_qnx/adapters/traceprinter.py`, which parses what
`traceprinter -f` actually prints.

**Q: What QNX version, target and toolchain?**
A: QNX SDP 8.0, x86_64, in QEMU (`ntox86_64` image) or physical hardware.
Toolchain `qcc -Vgcc_ntox86_64`, environment from `qnxsdp-env.sh`.

**Q: Has this run on QNX?**
A: **No, and the repository says so everywhere.** This machine has no QNX SDP
and no QEMU, so the target binaries were never compiled and no live `.kev` was
captured. Every command that needs QNX exits **3** with an explicit reason.
The host tool is real and has 114 passing checks. The target sources are
checked against the QNX SDP 8.0 library reference by
`qnx/tests/test_target_contract.py`, and `.github/workflows/build-qnx80.yml`
performs the real compile on a GitHub runner once the three myQNX secrets are
added.

**Q: Then what is the demo actually showing?**
A: The host tool doing real work on committed fixtures: parsing a trace in
real `traceprinter` format, evaluating the contract, sealing the evidence,
**detecting tampering live**, re-evaluating the frozen trace, and verifying
the corrected build against the identical contract and workload. Every number
on screen is produced by the code in front of you, and the demo labels its
traces as fixtures.

**Q: How do I verify in under a minute?**
A: `python3 qnx/tests/run_all.py` — 114 checks (91 Python tests + 23 C
concurrency checks), the original RIFT suite and the demo. No QNX, no QEMU, no
network, no third-party packages.

**Q: How do I know the tool can't fake a PASS?**
A: Exit code 2 means "insufficient evidence" and is never used for anything
else; usage errors exit 3. `INSUFFICIENT_TRACE` is returned when identity
cannot be established, when no client activity is observed, or when the trace
has no known time base. `test_receive_reserve.py` contains explicit false-green
guards for each of those cases.

**Q: What prevents the evidence from being edited after the fact?**
A: The incident seal is a SHA-256 over the bytes on disk, covering the raw
trace, the normalized trace, the manifest, the measurements and the diagnosis.
The demo appends one line to a frozen trace and shows the tool refusing to
replay it. `test_cli.py` asserts the refusal.

**Q: Is the correction a real QNX pattern, or something invented?**
A: It is the pattern QNX's own documentation prescribes: preserve the receive
id, return `_RESMGR_NOREPLY`, and reply with `MsgReply()` when the data is
ready. The RM implements both variants against the same pool configuration.

**Q: What is genuinely novel here?**
A: Not the trace parser and not the dashboard — other projects do those. The
claim is that **incident capture, reproducible replay, root-cause analysis and
fix verification are one evidence-preserving workflow**, where the evidence
that produced the verdict is the same evidence used to verify the correction.

**Q: What is the weakest part?**
A: The live-execution chain. `capture_run.sh`, the QEMU replay and the
`qnxrun`/`ssh` transports are written against the official QNX 8.0 API and
utilities but have not been executed. That is the first thing to fix with a
real SDP, and the repository is structured so that fixing it produces real
artifacts in `.rift_store/qnx/` with no code changes.

---

## Verification Commands

```bash
python3 qnx/tests/run_all.py          # 114 checks + original RIFT suite + demo
make -C qnx verify                     # the same, via make
make -C qnx ctest                      # the deferred-reply queue concurrency test alone
./qnx/bin/rift-qnx doctor             # environment report
./qnx/bin/rift-qnx analyze --trace qnx/tests/fixtures/sample_blocking.traceprinter.txt \
    --pool-maximum 4 --response-budget-ns 100000000
```

Exit-code contract: `0` pass/verified · `1` verified violation ·
`2` insufficient evidence · `3` tool or environment failure.
