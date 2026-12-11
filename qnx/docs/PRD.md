# RIFT-QNX — Product Requirements Document

**Wedge**: QNX resource-manager receive-reserve exhaustion

**Invariant**: During active request load, the resource manager must retain at least one worker in RECEIVE-blocked state. When no worker is available, clients SEND-block and the system exhibits tail-latency violations.

---

## Mechanism

QNX resource managers receive client requests via message passing. A multithreaded resource manager uses a thread pool:

- `lo_water`: minimum blocked workers
- `increment`: threads to restore lo_water  
- `hi_water`: upper limit for blocked workers
- `maximum`: max total threads

The problem: QNX recommends maintaining at least one worker `RECEIVE`-blocked. When the pool is exhausted and no worker is in RECEIVE, clients become `SEND`-blocked.

RIFT-QNX's job: capture this failure in real QNX traces, freeze the causal conditions, reproduce the failure, and verify the fix.

---

## Attack Vectors

1. **Pool capacity exhaustion**: Worker threads blocked inside handlers; pool size inadequate.
2. **Blocking handler design**: Synchronous I/O or slow operations inside handlers prevents worker return to RECEIVE.
3. **Incorrect configuration**: lo_water=0, or hi_water < required concurrency.

---

## Real Integration

- **Target**: QNX SDP 8.0, x86_64, in QEMU.
- **Trace source**: `tracelogger` capturing THREAD + COMMUNICATION classes, exported to `.kev` files, normalized by `traceprinter`.
- **Resource manager**: Two implementations: a faulty blocking-handler version (baseline) and a corrected deferred-reply version.
- **Workload**: Concurrent load_client processes submitting requests to the RM.

---

## State Machine

```
[FAIL] -> [CAPTURE trace] -> [FREEZE incident bundle] -> [REPRODUCE] -> [DIAGNOSE] -> [FIX] -> [VERIFY] -> [RESOLVED / REJECT]
```

---

## Vocabulary

| Term | Definition |
|------|------------|
| Receive Reserve | Count of workers in RECEIVE-blocked state |
| SEND-blocking | Client waiting for a worker to receive its message |
| Deferred Completion | Handler saves rcvid, returns _RESMGR_NOREPLY, completion worker replies later |
| Frozen Incident | Hash-sealed bundle containing raw trace, manifest, diagnosis, test conditions |
| Verified Fix | Candidate code survives the same workload against which the original failure reproduced |

---

## Scope (P0)

- Parse real QNX `traceprinter` output (fixture: `qnx/tests/fixtures/sample_blocking.traceprinter.txt`)
- Detect RECEIVE_RESERVE_EXHAUSTED when reserve hits zero during active load
- Detect CLIENT_SEND_BLOCKING when clients enter SEND state during active window
- Freeze incident bundle with manifest hash over artifact hashes
- Replay same workload against corrected handler design
- Verify receive reserve retained; no SEND-blocking; latency within budget

## Scope (P1)

- Pool-configuration candidate testing
- Recovery contract and rollback workflow
- Interactive incident board
- JSON + JUnit CI reports
- Library of frozen QNX test incidents

## Never (out of scope)

- Replacement for QNX System Profiler
- Generic AI debugging chatbot
- Fabricated or synthetic trace data
- Increased thread counts as primary solution
- Production safety certification claims

---

## Binary Definition of Done (M0)

The demo must show:

1. A genuine QNX 8.0 resource manager fails under controlled workload
2. RIFT captures the actual failure evidence in a real trace
3. RIFT freezes the conditions needed to reproduce the failure
4. RIFT replays the workload and verifies the invariant is violated
5. A correction is applied
6. RIFT runs the same workload and actual QNX evidence shows failure removed
7. RIFT exports verifiable resolution record

### Current status against M0

| # | Step | Status | Note |
|---|---|---|---|
| 1 | Genuine QNX RM fails under load | **Not yet exercised** | The RM is written against the QNX 8.0 API but has never been compiled — no QNX SDP on this machine |
| 2 | Actual evidence captured in a real trace | **Not yet exercised** | `capture_run.sh` uses the real `tracelogger`/`traceprinter` invocations; never run against a live kernel |
| 3 | RIFT freezes the conditions | **Done** | Hash-sealed bundle; the seal is computed over the bytes on disk and detects tampering |
| 4 | Replays the workload, verifies the invariant is violated | **Mechanism done** | The replay path is implemented for `qnxrun`, `ssh` and QEMU; exercised only against fixtures |
| 5 | A correction is applied | **Done** | The deferred-reply RM, built on the QNX-documented pattern |
| 6 | Same workload, real evidence shows failure removed | **Mechanism done, fixture-backed** | The comparison is real; the "after" evidence in the demo is the fixture trace |
| 7 | Verifiable resolution record exported | **Done** | JSON receipt, HTML report, JUnit XML, manifest hash |

The honest summary: **steps 3, 5 and 7 are complete; steps 1, 2, 4 and 6
require a QNX SDP 8.0 host to exercise.** Every command that needs QNX exits
with an explicit environment error rather than reporting success. See
`qnx/docs/AGENTS.md` for the full honesty table.

---

## 20 Judge Answers (extract from rubric)

1. What failed? → The resource manager's receive reserve was exhausted: zero pool workers in `RECEIVE` while requests were outstanding.
2. Which threads/processes were involved? → The RM PID and worker TIDs and the client PIDs/TIDs, all **discovered from the trace** (the RM main thread, `tid == pid`, is excluded).
3. What invariant was violated? → `minimum_receive_blocked_workers >= 1` during active load.
4. What is the defensible correction? → The deferred-completion pattern QNX itself documents: save the `rcvid`, return `_RESMGR_NOREPLY`, reply later with `MsgReply()`.
5. Does the correction pass against the same workload? → **Yes, against the fixture evidence in this repository** — the candidate is re-evaluated with the identical contract and workload. Against a live QNX target this requires the SDP; the command exits 3 with an explicit environment error until then.
6-20. See `qnx/HACKATHON_CHANGELOG.md` for the file-level breakdown and `qnx/README.md` for build, run and verification instructions.

---

## Internal Cutoff

**Official submission deadline: December 15, 2026, 8:00 PM WAT.** That is the
date that matters — it is the QNX Global Hackathon 2026 closing time for the
Devpost submission and the public video.

The November 30, 2026 date that appears elsewhere in this repository is an
*internal* feature-freeze target from the original project plan, not the
competition deadline. It has no effect on when this submission is due and
must not be read as one.

Commits are accepted right up to the official deadline; anything that lands
after December 15, 2026 8:00 PM WAT will not be part of the submission.

## Honesty

Known limits: QEMU scheduling does not guarantee identical schedule reproduction. The invariant violation is reproduced, not the exact nanosecond sequence. The verdict is based on deterministic code, not model inference.