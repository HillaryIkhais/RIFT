<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo/mark-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/logo/mark-light.svg">
  <img alt="RIFT-QNX logo: a Q torn along a fault, its tail escaping in red" src="assets/logo/mark-dark.svg" width="88">
</picture>

# RIFT-QNX — QNX 8.0 Resource Manager Incident Replay & Assurance

**When technology fails, make the failure reproducible.**

An embedded service freezes. The system is restarted and everything looks
normal. The engineering team cannot reproduce it — so they cannot diagnose it,
and they cannot prove their fix worked. The next user may hit it again.

RIFT-QNX applies the RIFT incident loop to **QNX 8.0** resource managers, so
that a failure that disappeared before anyone could investigate it becomes a
preserved, replayable, verifiable incident.

```
CAPTURE → FREEZE → REPRODUCE → DIAGNOSE → FIX → VERIFY → RESOLVE
```

**Model proposes. RIFT decides. Evidence verifies.** No model is in the
verdict path: every pass or fail is produced by a command, and every command
is re-runnable by a judge.

**Watch the 2:40 demo film:** https://youtu.be/CIahzNMIFb8

---

## 1. The embedded problem

A QNX resource manager serves I/O requests from a pool of worker threads. Each
client's request travels through the kernel and lands in a worker's receive
queue; the worker replies and the client continues.

That design has one unspoken requirement: **while requests are in flight, at
least one worker must be parked in `RECEIVE`, waiting for work.** If every
worker is busy, no worker can accept the next request, and clients pile up in
`SEND` — blocked in the kernel, waiting for a reply that will not come until
some worker finishes.

The symptom is a frozen service. The system is restarted, the transient load
passes, and the service looks healthy again. The team has a customer report,
no reproduction, and no way to tell whether their fix actually addressed the
cause or merely outlasted the spike that exposed it.

## 2. The QNX resource-manager failure class

The failure is not "the code is slow". It is a **broken receive-reserve
invariant**: the resource manager spends its entire pool on in-flight work
and holds no worker in reserve.

QNX's own guidance warns against blocking a resource-manager worker on I/O
and prescribes the deferred-reply pattern:

```
rcvid = MsgReceive()             →  take the receive id
MsgReply(rcvid, ..., _RESMGR_NOREPLY)   →  promise a reply later
... do the slow work off the receive path ...
MsgReply(rcvid, ..., 0)          →  deliver the real reply, exactly once
```

**The invariant RIFT-QNX defends:**

> During active request load, a QNX resource manager must retain at least one
> worker in `RECEIVE`-blocked state.

The detector reads that invariant **out of the kernel trace**, not out of a
model's opinion. It is derived from QNX 8.0 `traceprinter -f` output:
`THRECEIVE` / `THSEND` / `THREPLY` thread events, the `COMM_SMSG` /
`COMM_RMSG` / `COMM_REPLY` communication events that pair a client send with
its reply, and the `TRACE_CYCLES_PER_SEC` header that turns cycle stamps
into microseconds.

Three distinct violations are reported, separately:

| Violation | What it means |
|---|---|
| `POOL_MAX_EXHAUSTED` | Every observed worker was busy while requests were still outstanding — no worker held in reserve. |
| `RESPONSE_BUDGET_BREACH` | Client completion latency exceeded the response budget. |
| `CLIENT_SEND_BLOCKING` | A client thread was observed in `SEND` for longer than the budget — derived **only** from kernel trace events, never from client-side timing. |

## 3. Capture and analyse

On the QNX target, `capture_run.sh` attaches the kernel tracer and runs the
workload:

```bash
tracelogger -c -w -b 256 -k 8 -f "$KEV" -F1 -F2 -F7  # linear-mode kernel trace
traceprinter -f "$KEV" -o "$TP"                    # normalized event stream
pidin info; pidin threads                         # process and thread inventory
```

`-F` **disables** a trace class, so `-F1 -F2 -F7` turns off kernel calls,
interrupts and system events and keeps `PROCESS`, `THREAD` and
`COMMUNICATION`. The capture runs in linear mode rather than ring mode: ring
mode only writes the event file on `SIGINT` and overwrites its kernel buffer
as it wraps, so the start of a long capture can be lost. `traceprinter` checks
for a valid QNX licence key before it runs, so when the target has no activated
licence the raw `.kev` is preserved and the **host** normalizes it instead.

The host tool then parses that output with the **real** QNX 8.0
`traceprinter` format — cycle stamps, `pid:` / `tid:` parameters,
multi-line `PROCESS` records, and the QNX 8.0 communication labels
(`SND_MESSAGE` / `REC_MESSAGE` / `REPLY_MESSAGE`, with the shorter
`SMSG` / `RMSG` / `REPLY` spellings accepted as aliases) — and runs the
contract detector over it.

Three facts are kept rigorously separate, because conflating them is how
tooling lies:

* **Kernel truth** — thread states, send/receive pairing, cycle stamps.
  Only this can establish `CLIENT_SEND_BLOCKING`.
* **Client measurement** — completion latency observed by the client.
  This can establish a budget breach, but never a kernel-side claim.
* **Ramp-up** — the window before the pool is fully populated. It is reported
  separately and is excluded from the reserve measurement.

The resource manager's main thread is excluded from receive-reserve
accounting, because a QNX resource manager's main thread is *expected* to
block in `thread_pool_start()` — counting it would make every correct
implementation look broken.

## 4. Freeze and replay

The incident is frozen into a hash-sealed bundle: the normalized trace, the
identity map, the measurements, the scenario configuration and the diagnosis,
sealed over the **bytes on disk**. Tampering with any artifact changes the
seal and is detected — the demo shows this live.

Replay boots the recorded QNX 8.0 x86_64 image under QEMU, pushes the
capture script and the target binaries onto the guest, re-runs the *same*
workload configuration, and retrieves a **fresh** `.kev`, a fresh normalized
trace, fresh client measurements and fresh process/thread inventory from
inside the guest.

The replay state is deliberately decomposed so that a reachable guest can
never be mistaken for a completed replay:

| Flag | Meaning |
|---|---|
| `guest_reachable` | the forwarded ssh port accepted a connection |
| `workload_executed` | the capture script ran successfully *inside* the guest |
| `evidence_retrieved` | the trace artifacts came back from the guest |

`replayed` is true only when the workload ran **and** the evidence was
retrieved.

> **What replay does and does not claim.** It does **not** claim to recreate
> an identical kernel schedule — real-time scheduling does not guarantee an
> identical instruction interleaving. What it reproduces is the **same
> failure class and the same violated invariant**, which is exactly what the
> receive-reserve contract is defined over.

## 5. Verify the correction

The same resource manager is built in two modes from one source tree:

* `rift_resmgr` — **blocking mode (the fault).** The worker performs the slow
  work *on the receive path*, so the pool holds no reserve.
* `rift_resmgr_deferred` — **deferred mode (the fix).** The worker takes the
  receive id, replies with `_RESMGR_NOREPLY`, and a completion worker
  performs the slow work and delivers the reply exactly once.

RIFT-QNX replays the frozen incident against both, compares the two
verdicts, and emits a **resolution receipt**: the violation that was
observed, the violation that is no longer observed, and the evidence paths
for each. A fix is only accepted when the *same* workload no longer violates
the *same* contract.

The deferred-reply queue carries an exactly-once invariant of its own — every
receive id is delivered to the completion worker exactly once, and never lost.
A receive id delivered twice would mean `MsgReply()` ran twice on the same
message; one lost would mean a client waiting forever. That invariant is
tested with real threads, under contention, on the host:

```
$ python3 qnx/tests/run_all.py
...
[PASS] request queue concurrency   test_request_queue.c
```

## 6. Build and test

The host tool runs anywhere. Python 3.10+, zero third-party dependencies, no
QNX SDP, no QEMU, no network.

```bash
python3 qnx/tests/run_all.py     # one-command judge gate
```

```
[PASS] trace parser                 test_trace_parser.py
[PASS] receive-reserve contract     test_receive_reserve.py
[PASS] CLI contract                 test_cli.py
[PASS] capture pipeline             test_pipeline.py
[PASS] QEMU replay transport        test_qemu_replay.py
[PASS] QNX target contract          test_target_contract.py
[PASS] request queue concurrency   test_request_queue.c
[PASS] original RIFT suite          test_rift.py
[PASS] hero demo                    qnx/docs/demo.py

All RIFT-QNX host suites passed: 114 checks (91 Python tests + 23 C
concurrency checks), plus the original RIFT suite and the hero demo.
```

The exit-code contract is part of the tool, not a convention:

| Code | Meaning |
|---|---|
| `0` | pass — the fix is verified against the incident |
| `1` | a violation was verified (the incident still reproduces) |
| `2` | insufficient evidence — the tool refuses to guess |
| `3` | tool or environment failure, including usage errors |

### Layout

```
qnx/
  target/                # QNX SDP 8.0 x86_64 source
    resource_manager/    # Dual-mode RM: blocking (fault) / deferred (fix)
    clients/             # Concurrent multi-process, multi-thread workload
    scripts/             # capture_run.sh, run_qemu.sh, qnx_docker_build.sh
  host/rift_qnx/         # Host tool — parse, detect, seal, replay, verify
  tests/                 # 114 checks, one command, no QNX needed
  codelab/               # Hands-on QNX 8.0 codelab
  docs/PRD.md            # Build-against spec
  docs/demo.py           # The full incident loop, with live tamper detection
  docs/AGENTS.md         # The full honesty table
  docs/DEVPOST_SUBMISSION.md   # Every Devpost form field, written out
  docs/QNX_HOST_SETUP.md       # How to get a genuine QNX build and trace
  docs/video/            # The recording rig for the demo video
```

### Build the QNX target

On an authorised QNX SDP 8.0 x86-64 development host:

```bash
. /path/to/qnx800/qnxsdp-env.sh
make -C qnx/target/resource_manager all
make -C qnx/target/clients all
```

On an Apple Silicon Mac, with an unpacked SDP available, the cross-compiler
runs inside an x86-64 Linux container:

```bash
QNX_SDP=~/qnx800 ./qnx/target/scripts/qnx_docker_build.sh
```

The SDP is mounted read-only. It is proprietary software: it is never
committed, never redistributed, and no licence token is ever checked in.

### Honest status

The host tool — trace parser, contract detector, hash sealing, CLI and
pipeline — is real and exercised (114 checks). The **QNX target code and the
live kernel-trace capture path have never been compiled or run**, because the
development machine has no QNX SDP and no QEMU. Every command that needs QNX
exits with an explicit environment error rather than reporting success, and
the demo states that its traces are fixtures.

The target sources are not left to chance, though: `qnx/tests/test_target_contract.py`
checks them against the QNX SDP 8.0 library reference — the I/O table must be
filled with `iofunc_func_init()` and never written as a positional initializer,
the write handler must use the documented return conventions, the two build
variants must never share an object file — and it proves the last point by
running the real Makefile against a recording stub compiler. That suite caught
two defects that would have made the submission's central claim false: the
resource manager's write handler was never installed, and the "corrected"
binary was a byte-for-byte copy of the faulty baseline.

`.github/workflows/build-qnx80.yml` compiles everything for real on a GitHub
runner with QNX SDP 8.0 installed headlessly, so no multi-gigabyte download is
needed on the contributor's machine. It is skipped until the three myQNX
secrets are added.

The full honesty table is in [`qnx/docs/AGENTS.md`](qnx/docs/AGENTS.md); the
build and run instructions are in [`qnx/README.md`](qnx/README.md).

**Branch:** [`qnx/resource-manager-assurance`](https://github.com/HillaryIkhais/RIFT/tree/qnx/resource-manager-assurance)

### More

- **Codelab** — [Build a QNX 8.0 Resource Manager That Never Loses Its Receive Reserve](qnx/codelab/README.md): a hands-on tutorial that takes you from `qcc` to a live kernel trace.
- **Devpost submission** — every form field written out in [`qnx/docs/DEVPOST_SUBMISSION.md`](qnx/docs/DEVPOST_SUBMISSION.md).
- **Getting a genuine QNX build** — [`qnx/docs/QNX_HOST_SETUP.md`](qnx/docs/QNX_HOST_SETUP.md).

---

# The original RIFT — incident reconstruction for AI agents

> The section above is the QNX Global Hackathon 2026 submission. Everything
> below is the original RIFT project, which RIFT-QNX extends. It is included
> unchanged so the lineage is visible; it is not the submission.

When an AI agent breaks in the real world, the world keeps moving. By the time
an engineer investigates, state has drifted, tool responses have changed, and the
exact conditions that produced the failure are gone. The engineer cannot reproduce
the incident. If they cannot reproduce it, they cannot reliably prove the fix.

**RIFT reconstructs the exact world an AI agent saw when it failed, so the
failure can be reproduced, investigated, and killed.**

```
FAIL -> CAPTURE -> FREEZE -> REPRODUCE -> DIAGNOSE -> FIX -> VERIFY -> RESOLVE
```

RIFT doesn't stop when the failure is reproduced.
**It stops when the fix survives the incident that caused it.**

```
python3 demo_rift.py       # deterministic full loop
python3 demo_llm.py          # real-model loop (keys optional)
python3 test_rift.py       # 8 tests
python3 test_llm_adapter.py  # 3 tests
python3 -m rift.board      # rift_board/: dashboard + incident walkthrough
```

Model keys (optional; everything works offline without them):
`RIFT_LLM_PROVIDER=anthropic|openai`, `RIFT_LLM_MODEL=...`,
`ANTHROPIC_API_KEY` / `OPENAI_API_KEY` (+ `OPENAI_BASE_URL` for gateways).

## Architecture

```
LLM -> Policy(shop, task, rec) -> tool decisions -> trajectory
-> investigate() (deterministic rules over trajectory + state diff)
-> freeze_incident() (world + incident analysis + fix verification, hash-sealed)
-> replay_incident() (reconstruct frozen world, run agent, evaluate invariant)
-> verify_fix() (prove the fix or reproduce the failure)
-> resolve_incident() (mark resolved + export evidence)
```

Model proposes. RIFT decides. Hashes verify. No model in the verdict path.

## The product loop

```
PRODUCTION FAILURE
    |
RIFT CAPTURES THE INCIDENT
    |
RIFT FREEZES THE CAUSAL WORLD
    |
REPRODUCE
    |
DIAGNOSE
    |
FIX THE AGENT
    |
VERIFY AGAINST THE ORIGINAL INCIDENT
    |
MARK INCIDENT RESOLVED + EXPORT EVIDENCE
    |
BACK TO PRODUCTION
```

The verified fix becomes the resolution record for the production incident.
The next time this agent encounters the same class of failure, the incident
doesn't disappear into a trace. It already has a world, a diagnosis, a
verified fix, and proof.

## Core primitive

**The frozen incident world**: a hash-sealed artifact capturing the exact
environment in which the agent failed — world state + trajectory + agent
context. It does not merely record what happened; it reconstructs the world
so the same failure can be rifted and killed.

## Limitations

- Incident classes (refund/address/cancel) are deterministic scripted
  environments; production incident capture needs a runtime adapter.
- The recorder currently captures tool calls and DB state; full production
  incident capture would also need to freeze prompt, model weights snapshot,
  retrieved documents, and external API responses.
- Rift against the same agent reproduces the failure; rift against a
  fixed agent verifies the fix; neither guarantees the fix generalizes to
  other cases. That's what the incident library compounds over time.

---

# DELTA — the side-effect firewall for autonomous AI

> Also part of the original project, unchanged. Not the submission.

**An agent shouldn't merely prove it achieved its goal. It must prove it
changed nothing else.**

```
INTENT -> EFFECT CONTRACT -> AGENT -> EXECUTION -> OBSERVE
-> COMPUTE DELTA -> ACCOUNT FOR EVERY EFFECT -> COMMIT / HOLD
```

`ActualDelta ⊆ AuthorizedDelta`. Every mutation must be accounted for.
Unknown = fail closed. No LLM in the verdict path.

```
python3 demo_delta.py   # 10-attack lab
python3 test_delta.py   # 11 tests
```

## Files

- `rift/` — incident reconstruction engine (sim, recorder, miner, engine, llm adapter, board)
- `delta/` — side-effect firewall (contract, world, engine, SDK)
- `demo_rift.py`, `demo_llm.py`, `demo_delta.py` — demos
- `test_rift.py`, `test_llm_adapter.py`, `test_delta.py` — tests
- `cli.py`, `mcp.py` — DELTA surface
- `SUBMISSION.md` — submission copy
- `qnx/` — RIFT-QNX: the QNX 8.0 resource-manager assurance tool (see above)
