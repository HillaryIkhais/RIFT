# RIFT-QNX — QNX Resource Manager Incident Replay & Assurance

**Don't just inspect the trace. Reproduce the stall. Prove the fix.**

A QNX 8.0 resource manager can stall under concurrent load: every pool worker
is busy inside a slow handler, no worker is left `RECEIVE`-blocked, and clients
pile up in `SEND`. A developer looking at the trace afterwards sees *events*,
not *the sequence that caused the failure* — and cannot prove that a fix
actually removes it.

RIFT-QNX closes that gap with one deterministic loop:

```
CAPTURE → FREEZE → REPRODUCE → DIAGNOSE → FIX → VERIFY → RESOLVE
```

**Model proposes. RIFT decides. Evidence verifies.** No model is in the
verdict path, and missing evidence is never converted into a PASS.

---

## Read this first: the honest status

| | |
|---|---|
| **Host tool (parser, detector, sealing, CLI, pipeline)** | **Real and exercised** — 114 checks (91 Python tests + 23 C concurrency checks), one command, no QNX needed |
| **QNX target code + kernel-trace capture path** | **Real, written against the QNX 8.0 API — but never compiled or run here.** The API contract is regression-tested (`qnx/tests/test_target_contract.py`) and the real compile runs in CI (`.github/workflows/build-qnx80.yml`) once the myQNX secrets are added. |
| **Demo evidence** | **Fixture**: synthetic kernel traces in the exact format QNX 8.0 `traceprinter -f` produces |

This repository was developed on an Apple M3 Mac with **no QNX SDP and no
QEMU**, so the QNX binaries could not be built and no genuine `.kev` could be
captured. Rather than fake it, every command that needs QNX exits **3** with
an explicit environment error, and every screen that shows a fixture says it
is a fixture. The QNX-specific code is written against the documented QNX 8.0
API and **has not been compiled**, so it cannot be called API-correct; it
needs a QNX SDP 8.0 host to exercise. See
[`qnx/docs/AGENTS.md`](docs/AGENTS.md) for the full honesty table.

---

## Where the QNX 8.0 connection lives

This is a host-side tool **for QNX 8.0**, not a generic trace viewer. Every
link to QNX is in a specific, named place:

| QNX concept | File | Symbol / call | What it proves |
|---|---|---|---|
| Resource-manager registration | `qnx/target/resource_manager/src/resmgr_main.c` | `resmgr_attach()` in `main()` → `/dev/rift_resmgr` | Real QNX RM, real path |
| Thread-pool attributes (`lo_water`, `increment`, `hi_water`, `maximum`) | same | `resmgr_attr_t`, `thread_pool_create()`, `thread_pool_start()` | The exhaustion knob under test |
| Blocking handler (the fault) | same | `blocking_handler()` — sleeps for the device latency, then `_IO_SET_WRITE_NBYTES()` + `return EOK` so the library replies | Why the worker never returns to RECEIVE |
| Deferred handler (the fix) | same | `deferred_handler()` — saves `rcvid`, returns `_RESMGR_NOREPLY` | The correction, in QNX terms |
| Completion path | same | `completion_worker()` — `MsgReply(pending.rcvid, pending.nbytes, NULL, 0)` | Exactly-one reply per receive id |
| I/O plumbing | same | `iofunc_func_init()` defaults, overridden `io_funcs.read` / `io_funcs.write`, `iofunc_write_verify`, `iofunc_read_verify` | Standard QNX iofunc layer; `EAGAIN` under `O_NONBLOCK` |
| Pending-request queue | `qnx/target/resource_manager/src/request_queue.c` | `pthread_mutex_t` + `pthread_cond_t` | Deferred replies are thread-safe |
| Concurrent workload | `qnx/target/clients/src/load_client.c` | `open("/dev/rift_resmgr")`, `write()`, per-thread `pthread` workers | The load that exhausts the pool |
| Multi-process load driver | `qnx/target/clients/src/workload_controller.c` | `fork()` + JSONL merge | The workload the replay re-runs |
| **Kernel trace capture** | `qnx/target/scripts/capture_run.sh` | `tracelogger -c -w -b 256 -k 8 -f "$KEV" -F1 -F2 -F7`, then `traceprinter -f "$KEV" -o "$TP"`, `pidin info` / `pidin threads` | The real QNX 8.0 Utilities Reference invocations (the event file is `-f`, **not** `-o`; `-F` *disables* a class; linear mode, not ring mode) |
| **Trace normalization** | `qnx/host/rift_qnx/adapters/traceprinter.py` | `parse_traceprinter()` — cycle stamps → µs via `TRACE_CYCLES_PER_SEC`, `pid:`/`tid:`, multi-line `PROCESS :PROCCREATE_NAME`, COMM `SND_MESSAGE`/`REC_MESSAGE`/`REPLY_MESSAGE` (plus the `SMSG`/`RMSG`/`REPLY` aliases) | Reads what `traceprinter -f` actually prints |
| Trace class semantics | `qnx/host/rift_qnx/analysis/receive_reserve.py` | THREAD-class states (`THRECEIVE`, `THSEND`, `THRUNNING`, …) | QNX thread-state model, not an invented one |

**Show a judge:** `qnx/target/resource_manager/src/resmgr_main.c` (the QNX
resource manager itself), `qnx/target/scripts/capture_run.sh` (the live
kernel-trace capture), and `qnx/host/rift_qnx/adapters/traceprinter.py` (the
reader for that trace).

---

## Requirements

### Host (analysis, tests, demo)

- Python **3.10+** — no third-party packages, no install step.
- Works on Linux, macOS, Windows.

### QNX target (build, capture, replay)

| | |
|---|---|
| **QNX version** | **QNX SDP 8.0** |
| **Target** | x86_64 — QEMU (`ntox86_64` boot image, `qemu-system-x86_64`) or physical QNX 8.0 x86_64 hardware |
| **Toolchain** | `qcc -Vgcc_ntox86_64` from QNX SDP 8.0 |
| **Environment** | source `qnxsdp-env.sh` from the SDP install |
| **Dev host** | x86_64 Linux or Windows (the SDP is not available for Apple Silicon) |
| **Target utilities** | `tracelogger`, `traceprinter`, `pidin` (SDP + instrumented kernel) |

---

## Build and run

### 1. Host tool — no build required

```bash
cd <repo>
./qnx/bin/rift-qnx doctor          # report host + QNX environment
```

### 2. QNX target binaries (on a QNX SDP 8.0 host)

```bash
# . /path/to/qnx800/qnxsdp-8.0.0/qnxsdp-env.sh

make -C qnx/target/resource_manager          # rift_resmgr, rift_resmgr_deferred
make -C qnx/target/clients                   # load_client, workload_controller
```

Both Makefiles use `qcc -Vgcc_ntox86_64` and **fail loudly** if `qcc` is
missing rather than producing a bad binary.

### 3. Boot the target (QEMU)

```bash
QNX_IMAGE=path/to/qnx800-x86_64.img ./qnx/target/scripts/run_qemu.sh
```

The script boots `qemu-system-x86_64` with the QNX 8.0 image and forwards
port 2222 for ssh.

### 4. Run the full loop on the target

```bash
# Capture a real kernel trace, analyze it, freeze it, replay it,
# apply the correction, verify it — on the QNX target.
./qnx/bin/rift-qnx ci \
    --scenario qnx/target/scenarios/blocking-handler.yaml \
    --transport ssh --target-host 127.0.0.1
```

Individual stages:

```bash
./qnx/bin/rift-qnx run      --scenario qnx/target/scenarios/blocking-handler.yaml --transport ssh --target-host 127.0.0.1
./qnx/bin/rift-qnx analyze  --latest
./qnx/bin/rift-qnx freeze   --latest
./qnx/bin/rift-qnx replay   --incident RIFT-QNX-INC-001
./qnx/bin/rift-qnx verify-fix --incident RIFT-QNX-INC-001 --candidate deferred_handler
```

The `qnxrun` transport (`--transport qnxrun`, default) drives a target through
the SDP's own `qnxrun` tool instead of ssh.

To run the whole loop against a **QNX 8.0 guest booted in QEMU**, use the
`qemu` transport. It boots the image, waits for the guest's sshd, pushes the
capture script and the binaries into the guest, runs the workload *inside* the
guest with `tracelogger` attached, and retrieves the fresh `.kev`:

```bash
./qnx/bin/rift-qnx ci \
    --scenario qnx/target/scenarios/blocking-handler.yaml \
    --transport qemu \
    --qnx-image /path/to/qnx800-x86_64.img \
    --ssh-port 2222
```

The guest must run an sshd (the boot script forwards the guest's port 22 to
`--ssh-port` on the host).

### 5. Analyze a trace on any host

The analyzer runs anywhere. Give it `traceprinter` output:

```bash
./qnx/bin/rift-qnx analyze \
    --trace /path/to/trace.traceprinter.txt \
    --pool-maximum 4 --response-budget-ns 100000000
```

A raw binary `.kev` cannot be parsed without the SDP; the tool says so
explicitly and tells you to run `traceprinter -f <file> -o <file>` first.

---

## Verify in 60 seconds — one command

From a clean clone, on any machine with Python 3.10+, **no QNX, no QEMU, no
network**:

```bash
python3 qnx/tests/run_all.py
```

```
[PASS] trace parser                 test_trace_parser.py
       test_trace_parser: 12/12 pass
[PASS] receive-reserve contract     test_receive_reserve.py
       test_receive_reserve: 11/11 pass
[PASS] CLI contract                 test_cli.py
       test_cli: 16/16 pass
[PASS] capture pipeline             test_pipeline.py
       test_pipeline: 15/15 pass
[PASS] QEMU replay transport        test_qemu_replay.py
       test_qemu_replay: 14/14 pass
[PASS] QNX target contract          test_target_contract.py
       test_target_contract: 23/23 pass
[PASS] request queue concurrency   test_request_queue.c
       test_request_queue: all checks pass
[PASS] original RIFT suite          test_rift.py
[PASS] hero demo                    qnx/docs/demo.py

All RIFT-QNX host suites passed: 114 checks (91 Python tests + 23 C
concurrency checks), plus the original RIFT suite and the hero demo.
```

Equivalently: `make -C qnx verify`.

The C suite can also be run on its own: `make -C qnx ctest`. It needs only a
C compiler — no QNX, no third-party libraries.

---

## The invariant

> **minimum_receive_blocked_workers ≥ 1 during active request load**

Zero receive-blocked workers while requests are outstanding means the resource
manager cannot accept work; clients `SEND`-block. A zero count during *idle*
time is not a failure, and neither is a pool sitting at its configured
maximum.

The detector classifies:

| Classification | Meaning |
|---|---|
| `RECEIVE_RESERVE_EXHAUSTED` | Zero reserve for longer than the diagnostic budget (50 ms) during an active request window |
| `CLIENT_SEND_BLOCKING` | A client thread stayed in `SEND` longer than the diagnostic budget |
| `POOL_MAX_EXHAUSTED` | **All** observed workers busy (none in RECEIVE) while requests were outstanding |
| `HANDLER_BLOCKING` | A worker blocked >100 ms inside a handler state — consistent with a blocking handler |
| `RESPONSE_BUDGET_BREACH` | Client completion latency exceeded the configured budget |
| `INSUFFICIENT_TRACE` | Evidence cannot support a verdict — **never a PASS** |

### What the numbers are, and where they come from

Every duration is computed from parsed kernel timestamps. Reproduce them with:

```bash
./qnx/bin/rift-qnx analyze --trace qnx/tests/fixtures/sample_blocking.traceprinter.txt \
    --pool-maximum 4 --response-budget-ns 100000000
```

```
classification: RECEIVE_RESERVE_EXHAUSTED
min receive reserve during load: 0
VIOLATION RECEIVE_RESERVE_EXHAUSTED: ... zero receive-blocked workers for 248.1 ms (budget 50.0 ms)
VIOLATION CLIENT_SEND_BLOCKING: ... 1 client thread(s) were SEND-blocked for up to 246.4 ms
VIOLATION RESPONSE_BUDGET_BREACH: Client completion latency 496.4 ms exceeds budget 100.0 ms for 5 request(s)
```

and the corrected build under the identical contract:

```bash
./qnx/bin/rift-qnx analyze --trace qnx/tests/fixtures/sample_deferred.traceprinter.txt \
    --pool-maximum 4 --response-budget-ns 200000000
```

```
classification: PASS
min receive reserve during load: 3
```

Those traces are **fixtures** — synthetic kernel traces in the exact
`traceprinter -f` format, regenerated deterministically by
`python3 qnx/tests/fixtures/make_fixtures.py`. A live capture uses the same
format.

---

## The correction

The baseline handler does the slow operation inline, so the pool worker is
occupied for the whole request:

```c
/* qnx/target/resource_manager/src/resmgr_main.c — blocking_handler() */
static int blocking_handler(resmgr_context_t *ctp, io_write_t *msg)
{
    ...
    sleep_ns(SLOW_OP_NS);
    MsgReply(ctp->rcvid, nbytes, NULL, 0);
    return _RESMGR_NOREPLY;
}
```

The corrected handler hands the work off and returns to the receive pool
immediately:

```c
/* qnx/target/resource_manager/src/resmgr_main.c — deferred_handler() */
static int deferred_handler(resmgr_context_t *ctp, io_write_t *msg)
{
    pending_request_t pending;
    pending.rcvid  = ctp->rcvid;      /* keep the receive id */
    pending.nbytes = (uint32_t)msg->i.nbytes;
    request_queue_push(&g_pending, &pending);
    return _RESMGR_NOREPLY;      /* worker returns to RECEIVE now */
}

/* ... and a separate completion worker answers later. */
static void *completion_worker(void *arg)
{
    request_queue_pop(&g_queue, &pending);
    sleep_ns(SLOW_OP_NS);
    /* The status for an _IO_WRITE is the number of bytes written -- the
       same count the blocking handler reports, so both modes present an
       identical client-facing contract. */
    MsgReply(pending.rcvid, (int)pending.nbytes, NULL, 0);
}
```

Clients then wait in `REPLY` instead of `SEND`-blocking, the pool keeps a
worker in RECEIVE, and the receive reserve holds.

---

## CLI reference

| Command | What it does |
|---|---|
| `rift-qnx doctor` | Report the host and QNX environment |
| `rift-qnx build --mode blocking\|deferred` | Build the QNX target (needs `qcc`) |
| `rift-qnx run --scenario <yaml>` | Execute a scenario on the target and capture the trace |
| `rift-qnx analyze --trace\|--run\|--latest` | Evaluate the receive-reserve contract |
| `rift-qnx freeze --trace\|--run\|--latest` | Seal the evidence into a hash-frozen incident |
| `rift-qnx replay --incident <id>` | Re-execute the frozen workload on the target |
| `rift-qnx verify-fix --incident <id> --candidate <name>` | Verify a correction against the same contract |
| `rift-qnx ci --scenario <yaml>` | The whole loop, with JUnit + JSON + HTML artifacts |

**Transports** (`--transport`): `qnxrun` (the SDP's own remote execution tool,
default), `ssh` (a reachable QNX target), `qemu` (boot a QNX 8.0 guest in
QEMU, then drive it over its forwarded sshd).

Candidates: `deferred_handler`, or `pool_lo<L>_inc<I>_hi<H>_max<M>` for a
thread-pool reconfiguration.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | The contract held / the fix was verified |
| 1 | A verified violation was detected |
| 2 | The evidence was insufficient to decide |
| 3 | Tool or environment failure (including invalid invocation) |

Exit code 2 is reserved for "insufficient evidence" — so a usage error uses 3
and can never be mistaken for an inconclusive-but-acceptable result. **No
command returns 0 without doing the work.**

---

## Evidence and artifacts

Everything the tool produces lands under `.rift_store/qnx/` (override with
`RIFT_QNX_STORE`):

```
.rift_store/qnx/
  runs/run_001/                 trace.kev, trace.traceprinter.txt,
                                measurements.jsonl, pidinfo.txt, run.json
  incidents/RIFT-QNX-INC-001/  manifest.json, trace.kev,
                                trace.traceprinter.txt, measured_results.json,
                                diagnosis.json, seal.json, report.html
  exports/RIFT-QNX-INC-001.json    resolution receipt
  ci/<scenario>-<stamp>.json       CI result
  ci/<scenario>-<stamp>.junit.xml  CI result (JUnit)
```

The incident seal is computed over the **bytes on disk**, so re-opening a
bundle and recomputing the hash is meaningful: a tampered trace, measurement
or diagnosis breaks it, and replay/verification refuse to run. The demo
proves this live.

---

## What was built for this submission

This repository (`github.com/HillaryIkhais/RIFT`) already contained the RIFT
incident-reconstruction engine for AI agents (`rift/`, `demo_rift.py`,
`test_rift.py`) and the DELTA side-effect firewall (`delta/`). **Neither was
modified.** The QNX Global Hackathon 2026 submission is the significant new
work added on the `qnx/resource-manager-assurance` branch:

- A **QNX 8.0 resource manager** in two variants — the faulty blocking handler
  and the corrected deferred-reply handler — built on the real QNX RM API.
- A **concurrent QNX workload** (multi-process, multi-thread) that reproduces
  the exhaustion.
- A **live kernel-trace capture path** using `tracelogger`/`traceprinter` from
  the QNX 8.0 Utilities Reference.
- A **host analyzer** that parses real `traceprinter` output, derives identity
  from the trace, and evaluates the receive-reserve contract with an explicit
  budget and an explicit `INSUFFICIENT_TRACE` state.
- A **hash-sealed incident bundle** with tamper detection, plus a pipeline
  that captures → freezes → replays → verifies a correction.
- A **CLI with a hard exit-code contract** and JUnit/JSON/HTML CI artifacts.

RIFT's original idea — *capture the causal world, freeze it, reproduce it,
prove the fix survives* — is unchanged and untouched. RIFT-QNX is that same
primitive applied to a real-time kernel.

---

## Repository layout

```
qnx/
  bin/rift-qnx                 CLI wrapper (runs from a clone)
  Makefile                     make verify | demo | fixtures | doctor
  target/                      QNX SDP 8.0 x86_64 source
    resource_manager/          resmgr_main.c, request_queue.c, Makefile
    clients/                   load_client.c, workload_controller.c, Makefile
    scenarios/                 blocking-handler.yaml, deferred-reply.yaml
    scripts/                   capture_run.sh, capture_trace.sh, run_qemu.sh,
                               qnx_docker_build.sh, record_environment.sh
  host/rift_qnx/               Host tool (runs anywhere)
    adapters/traceprinter.py   Parse real QNX traceprinter output
    analysis/identity.py       Trace-derived PID/TID discovery
    analysis/receive_reserve.py The contract detector
    capture/                   trace_capture.py, qemu_runner.py, pipeline.py,
                               incident_bundle.py, target_manifest.py
    replay/qemu_replay.py      Boot a QNX guest in QEMU and re-run the workload
    replay/verify_fix.py       Cause classification (A/B), candidate selection
    reports/                   html_report.py, junit_report.py
    cli.py                     rift-qnx
  tests/                       run_all.py + 6 Python suites + 1 C suite
                               (114 checks: 91 Python + 23 C)
    test_request_queue.c       Deferred-reply queue concurrency test
    test_target_contract.py    QNX 8.0 API contract for the target sources
    fixtures/                  make_fixtures.py + 2 trace fixtures
  docs/                        PRD.md, AGENTS.md, demo.py
  README.md                    this file
  HACKATHON_CHANGELOG.md       what changed, and what did not
```

---

## License

**MIT** — see [`LICENSE`](../LICENSE) at the repository root. It applies to the
whole repository, including all of `qnx/`.

No warranty. Not production-certified.
