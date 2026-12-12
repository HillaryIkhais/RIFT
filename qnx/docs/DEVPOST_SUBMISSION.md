# Devpost Submission — RIFT-QNX

Every field the QNX Global Hackathon 2026 submission form asks for, written
out ready to paste. The rules are quoted where a specific phrase matters.

- **Event**: QNX Global Hackathon 2026 — https://qnx.devpost.com/
- **Category**: **Developer Tooling & Host Tools** (exactly one; this project
  is a host tool that analyses and verifies software targeting QNX 8.0)
- **Bonus prize targeted**: **Best Use of QNX-specific Technologies** ($3,500)
- **Official deadline**: December 15, 2026 @ 2:00pm EST (8:00 PM WAT)

---

## Form field values

| Field | Value |
|---|---|
| Project name | **RIFT-QNX** |
| Project tagline | **Don't just inspect the trace. Reproduce the stall. Prove the fix.** |
| Category | **Developer Tooling & Host Tools** |
| URL to your code repository | **https://github.com/HillaryIkhais/RIFT/tree/qnx/resource-manager-assurance** |
| Demonstration video | https://youtu.be/CIahzNMIFb8 |
| License | **MIT** — the `LICENSE` file is at the repository root and is detected by GitHub |
| Built with | QNX 8.0, QNX SDP 8.0, `qcc -Vgcc_ntox86_64`, Python 3.10+, POSIX threads, QEMU, `tracelogger`, `traceprinter`, `pidin` |
| Submitter type | Individual |
| New or existing project | **Existing project, significantly updated during the Submission Period** — see "Significant updates" below |
| How the project uses or supports QNX | See "How this project uses QNX" below |
| **Codelab URL** *(if entering the Best Codelab/Tutorial bonus)* | **https://github.com/HillaryIkhais/RIFT/blob/qnx/resource-manager-assurance/qnx/codelab/README.md** |

---

## Project story

### Inspiration

A QNX resource manager can freeze under concurrent load. Every pool worker is
busy inside a slow handler, no worker is left `RECEIVE`-blocked, and clients
pile up in `SEND`. The system is restarted, the traffic spike passes, and the
service looks healthy again.

Now imagine the engineering team. They have a customer report, a trace from
before the restart, and no way to reproduce the failure. They cannot diagnose
it, and — worse — they cannot prove their fix worked. A change that merely
outlasts the spike looks identical to a real fix.

This is the same problem the original RIFT project solves for AI agents, and
this project ports the same incident loop to QNX resource managers: capture
the failure, freeze it, replay it, diagnose it, fix it, and **verify the fix
against the original incident**.

### What it does

RIFT-QNX turns a transient QNX resource-manager stall into a preserved,
replayable, verifiable incident.

**The invariant it defends.** During active request load, a QNX resource
manager must retain at least one worker in `RECEIVE`-blocked state. If it does
not, no worker can accept new requests and clients block in `SEND`.

**Capture.** On the target, `qnx/target/scripts/capture_run.sh` attaches the
kernel tracer and runs the workload:

```bash
tracelogger -c -w -b 256 -k 8 -f "$KEV" -F1 -F2 -F7  # linear-mode kernel trace
traceprinter -f "$KEV" -o "$TP"                    # normalized event stream
pidin info; pidin threads                         # process and thread inventory
```

`-F` **disables** a trace class, so `-F1 -F2 -F7` turns off kernel calls,
interrupts and system events and keeps `PROCESS`, `THREAD` and
`COMMUNICATION`. The capture uses linear mode, not ring mode: ring mode only
writes the event file on `SIGINT` and overwrites its kernel buffer as it
wraps, so the start of a long capture can be lost.

**Analyse.** The host tool parses the **real** QNX 8.0 `traceprinter -f`
output — cycle stamps converted through `TRACE_CYCLES_PER_SEC`, `pid:`/`tid:`
parameters, multi-line `PROCESS :PROCCREATE_NAME` records, and the COMM
`SMSG`/`RMSG`/`REPLY` aliases — and evaluates the receive-reserve contract
over it. It reports five distinct violations separately, and it derives
`CLIENT_SEND_BLOCKING` **only** from kernel trace events, never from
client-side timing. The resource manager's main thread is excluded from
reserve accounting, because a QNX resource manager's main thread is expected
to block in `thread_pool_start()`.

**Freeze.** The incident is sealed into a bundle whose manifest is a SHA-256
over the **bytes on disk**. Appending one line to the sealed trace makes the
tool refuse to replay or verify it.

**Replay.** The recorded QNX 8.0 x86_64 image is booted under QEMU, the
capture script and target binaries are pushed into the guest, the same
workload configuration is re-run inside the guest with `tracelogger` attached,
and a fresh `.kev`, normalized trace, client measurements and process/thread
inventory (`pidin`) are
retrieved from inside the guest. The replay state is deliberately decomposed —
`guest_reachable`, `workload_executed`, `evidence_retrieved` — so a reachable
port can never be mistaken for a completed replay.

**Verify the correction.** The same resource manager is built in two modes from
one source tree: `rift_resmgr` (the fault — the slow work runs on the receive
path) and `rift_resmgr_deferred` (the fix — the worker saves the receive id,
replies with `_RESMGR_NOREPLY`, and a completion worker delivers the real
reply later with `MsgReply()`). The correction is verified against the
**same workload and the same contract**, producing a resolution receipt.

**Model proposes. RIFT decides. Evidence verifies.** No model is in the
verdict path. The exit-code contract is part of the tool: `0` pass/verified,
`1` verified violation, `2` insufficient evidence, `3` tool or environment
failure. Missing evidence is never converted into a PASS.

### How we built it

A Python host tool with **zero third-party dependencies** (it runs on any
Python 3.10+ machine), plus a dual-mode QNX resource manager and a concurrent
multi-process workload in C.

```
qnx/
  target/resource_manager/   resmgr_main.c, request_queue.c   (QNX SDP 8.0)
  target/clients/            load_client.c, workload_controller.c
  target/scripts/            capture_run.sh, run_qemu.sh, qnx_docker_build.sh
  host/rift_qnx/             parser, detector, seal, pipeline, CLI, reports
  tests/                     114 checks, one command, no QNX needed
```

The host side is deliberately dependency-free, including its YAML-subset
scenario loader, so a judge can verify it with one command and nothing else.

The deferred-reply queue carries an exactly-once invariant of its own — every
receive id is delivered to the completion worker exactly once and never lost.
A receive id delivered twice would mean `MsgReply()` ran twice on the same
message; one lost would mean a client waiting forever. Because that queue is
plain POSIX, the invariant is tested with **real threads under contention** on
the host, and the test was validated by mutation: a lost receive id, an
overwritten slot, a pop that ignores shutdown and a shutdown that never
broadcasts each make the suite fail.

### Challenges we ran into

**The developer machine has no QNX SDP and no QEMU.** QNX SDP 8.0 requires an
x86-64 Windows or Linux host, and this project was developed on an Apple
Silicon Mac. Rather than fake it, we did three things:

1. Every command that needs QNX exits with an explicit environment error
   instead of reporting success. Exit code `3` means "environment failure",
   and the demo shows it happening on camera.
2. The host tool was made to run anywhere, so the majority of the system is
   genuinely exercised — 114 checks, including a real concurrency test.
3. The QEMU command line, the capture invocations and the environment
   provenance recorder were written against the official QNX 8.0
   documentation and are covered by tests that check the command lines
   themselves, so a judge can see exactly what would run.

`qnx/target/scripts/qnx_docker_build.sh` builds the four target binaries
inside an x86-64 Linux container with the SDP mounted read-only, for anyone
developing on an Apple Silicon Mac.

**Two defects that would have made the central claim false.** Reading the
QNX SDP 8.0 library reference instead of assuming the API caught them before
any compiler did:

1. The resource manager's I/O function table was a positional initializer.
   In QNX 8.0 `resmgr_io_funcs_t` begins `nfuncs, read, write, …`, so the open
   handler landed in the `read` slot and **`write` was `NULL` — the write
   handler was never installed** and the resource manager could never have
   served a request. The table is now filled with `iofunc_func_init()` and
   only `read`/`write` are overridden.
2. Both build variants shared one set of object files, so the `-DDEFAULT_MODE`
   of whichever built first leaked into the other. **The "corrected" binary was
   a byte-for-byte copy of the faulty baseline.** Each variant now compiles
   into its own object directory, and CI fails the build if the two binaries
   hash identically.

Both are pinned by `qnx/tests/test_target_contract.py`, which runs the real
Makefile against a recording stub compiler and asserts the two variants are
compiled with different modes and never link a shared object. Both fixes were
validated by re-injecting the defect and watching the suite fail.

**The capture recipe was wrong in the way that only the manual reveals.**
`tracelogger -F` *disables* a class rather than enabling one; `-r` ring mode
only writes the event file on `SIGINT` and overwrites its kernel buffer as it
wraps, so the start of a long capture can be lost; `traceprinter` refuses to
run without an activated licence key, which a target normally does not have;
and the QNX 8.0 process/thread utility is `pidin`, not the QNX 6.x `pidinfo`.
The capture script now runs linear mode, disables exactly the three classes
that are not needed, always preserves the raw `.kev`, and falls back to
normalizing it with the host's licensed `traceprinter`.

**Getting the detection right.** The first detector produced false greens —
it dropped between-transition intervals and measured reserve across the
start-up ramp-up. The fix was to construct intervals between consecutive
state transitions, to measure the reserve over the *active request window*
only, and to report ramp-up separately. The resource manager's main thread
had to be excluded, because a QNX resource manager's main thread is expected
to block in `thread_pool_start()` and counting it made every correct
implementation look broken.

**Not letting the tool lie.** The hard part was not detection, it was the
failure modes where tooling flatters itself: a reachable ssh port reported as
a completed replay, `result.replayed = True` set before the workload had run,
a missing trace file treated as an empty-but-valid trace, and usage errors
colliding with "insufficient evidence". Each of those is now a separate
state flag or a separate exit code, and each has a test that fails when the
guard is removed.

### Accomplishments that we're proud of

- The receive-reserve contract is a **named, checkable invariant** that a
  judge can read in one line and verify in one command.
- The correction is the pattern **QNX's own documentation prescribes** —
  preserve the receive id, return `_RESMGR_NOREPLY`, reply later with
  `MsgReply()` — implemented in the target and verified by the same detector
  that found the fault.
- The evidence chain is tamper-evident end to end, and the demo shows a
  one-line edit being refused on camera.
- **114 checks run with one command**, on any machine, with no QNX, no QEMU,
  no network and no third-party packages — including a real multi-threaded
  concurrency test of the deferred-reply invariant.
- Every claim in the repository is graded Real / Real but simplified /
  Fixture / Not built, with the evidence for each line. The demo video states
  its own limitation on screen.

### What we learned

**A trace is not an incident.** A trace tells you what happened. An incident
has to carry enough context to be re-executed — the workload, the pool
configuration, the identity map, and the evidence that produced the verdict.
That is what "freeze" means here, and it is the difference between a log
analyser and an assurance tool.

**The hardest part of an assurance tool is the failure path.** Making the
happy path report a violation is straightforward. Making the tool refuse to
report *anything* when the evidence is missing, the target is unreachable, or
the trace's time base is unknown is the work that makes the verdict worth
trusting.

**Kernel truth and client truth are different things.** A client can measure
its own latency, but only the kernel trace can establish that a thread was
blocked in `SEND`. Mixing the two produces confident, wrong verdicts, so the
detector keeps them strictly separate and says which is which.

### What's next

- Run the full loop on an authorised QNX SDP 8.0 x86_64 host: compile the
  four binaries, boot the guest, capture a genuine `.kev`, replay it, and
  produce a before/after comparison with a resolution receipt. The tooling is
  in place and every command already reports exactly what it could and could
  not do.
- Extend the contract detector beyond the receive reserve to other
  resource-manager invariants (reply latency under pool pressure, request
  queue depth).
- Publish the codelab that walks a reader through building a QNX 8.0
  resource manager that never loses its receive reserve.
- Ship the evidence pack as a CI job: capture on a QNX runner, freeze, seal,
  replay, verify, and fail the build if the correction regresses.

---

## Build and run instructions

**QNX version**: QNX SDP 8.0 (QNX Everywhere)
**Target**: `ntox86_64` — x86_64, in QEMU (`qemu-system-x86_64`) or on physical
QNX hardware
**Toolchain**: `qcc -Vgcc_ntox86_64`, environment sourced with `qnxsdp-env.sh`

Honest status: this project was developed on an Apple Silicon Mac with no
QNX SDP installed, so the host tool below is fully exercised now, while the
target build commands are the exact path on an authorised SDP 8.0 host
(`qnx/target/scripts/record_environment.sh` records SDP/compiler/QEMU
versions and host OS for any run that produces evidence). Nothing about
the SDP is committed to the repository.

### Verify the host tool (no QNX needed)

```bash
python3 qnx/tests/run_all.py
```

Expected:

```
All RIFT-QNX host suites passed: 114 checks (91 Python tests + 23 C
concurrency checks), plus the original RIFT suite and the hero demo.
```

Requires Python 3.10+ and a C compiler. No third-party Python packages, no
network, no QNX SDP, no QEMU.

### Build the QNX target

On an authorised QNX SDP 8.0 x86-64 development host:

```bash
. /path/to/qnx800/qnxsdp-env.sh
make -C qnx/target/resource_manager all     # rift_resmgr, rift_resmgr_deferred
make -C qnx/target/clients all              # load_client, workload_controller
```

On an Apple Silicon Mac with an unpacked SDP available, the cross-compiler
runs inside an x86-64 Linux container:

```bash
QNX_SDP=~/qnx800 ./qnx/target/scripts/qnx_docker_build.sh
```

The SDP is mounted read-only. It is proprietary software: it is never
committed, never redistributed, and no licence token is ever checked in.

**Or with no local download at all** — `.github/workflows/build-qnx80.yml`
installs QNX SDP 8.0 headlessly on an `ubuntu-22.04` GitHub runner using QNX's
own CI recipe and compiles all four binaries. Add three repository secrets
(`QNX_USER`, `QNX_PASSWORD`, `QNX_LICENSE`), then
**Actions → Build QNX 8.0 target → Run workflow**. The job uploads the
binaries with their SHA-256 sums and fails if the two resource-manager
variants are byte-identical (which would mean the "fixed" binary is really
the faulty baseline). Credentials are passed through an options file and
every line of installer output is scrubbed, because the log of a public
repository is public. Full details: `qnx/docs/QNX_HOST_SETUP.md`, Option C.

### Run the full loop

```bash
# Capture and analyse on a QNX target
./qnx/bin/rift-qnx doctor
./qnx/bin/rift-qnx run --scenario qnx/target/scenarios/blocking-handler.yaml
./qnx/bin/rift-qnx analyze --trace qnx/tests/fixtures/sample_blocking.traceprinter.txt \
    --pool-maximum 4 --response-budget-ns 100000000

# Freeze the incident, then verify the correction against it
./qnx/bin/rift-qnx freeze --trace qnx/tests/fixtures/sample_blocking.traceprinter.txt \
    --incident-id RIFT-QNX-INC-DEMO
./qnx/bin/rift-qnx verify-fix --incident RIFT-QNX-INC-DEMO \
    --candidate deferred_handler \
    --candidate-trace qnx/tests/fixtures/sample_deferred.traceprinter.txt
```

### Exit-code contract

| Code | Meaning |
|---|---|
| `0` | pass — the fix is verified against the incident |
| `1` | a violation was verified (the incident still reproduces) |
| `2` | insufficient evidence — the tool refuses to guess |
| `3` | tool or environment failure, including usage errors |

---

## How this project uses QNX

The rules ask the submission to explain how the project uses or supports QNX.
The specific files, functions and commands a reviewer can check:

| QNX concept | Where | What it proves |
|---|---|---|
| Resource-manager registration | `qnx/target/resource_manager/src/resmgr_main.c` | `resmgr_attach()` registers `/dev/rift_resmgr` — a real QNX resource manager, not a thread that looks like one |
| Worker pool | same | `resmgr_attr_t` + `thread_pool_create()` / `thread_pool_start()` with `lo_water`, `increment`, `hi_water`, `maximum` — the exhaustion knob under test |
| Deferred reply (the fix) | same | `deferred_handler()` saves the receive id and returns `_RESMGR_NOREPLY`; `completion_worker()` calls `MsgReply()` exactly once |
| QNX iofunc layer | same | `iofunc_func_init()` fills the POSIX defaults and only `io_funcs.read` / `io_funcs.write` are overridden, `iofunc_write_verify`, `iofunc_read_verify`, `EAGAIN` under `O_NONBLOCK` |
| Kernel tracing | `qnx/target/scripts/capture_run.sh` | `tracelogger -c -w -b 256 -k 8 -f <file> -F1 -F2 -F7`, then `traceprinter -f <file> -o <file>`, plus `pidin info` / `pidin threads` — the invocations from the QNX 8.0 Utilities Reference (the event file is `-f`, **not** `-o`; `-F` disables a class; linear mode, not ring mode) |
| Thread-state model | `qnx/host/rift_qnx/analysis/receive_reserve.py` | THREAD-class states `THRECEIVE`, `THSEND`, `THRUNNING`, … and the COMM labels `SND_MESSAGE`/`REC_MESSAGE`/`REPLY_MESSAGE` (plus the `SMSG`/`RMSG`/`REPLY` aliases) — the detector speaks QNX's vocabulary, not an invented one |
| QNX message passing | `qnx/target/clients/src/load_client.c` | clients `open()` the resource manager and `write()`; the client measures completion latency only, while `CLIENT_SEND_BLOCKING` is derived solely from kernel events |
| QNX 8.0 toolchain | `qnx/target/resource_manager/Makefile`, `qnx/target/clients/Makefile` | `qcc -Vgcc_ntox86_64`; both Makefiles fail loudly when the toolchain is absent |
| QNX 8.0 image | `qnx/target/scripts/run_qemu.sh`, `qnx/host/rift_qnx/replay/qemu_replay.py` | boots the `ntox86_64` image under QEMU, with the guest's sshd forwarded to the host |

The **host tool itself** is explicitly an eligible project type for this
category: *"a host-based tool running on Windows, macOS, or Linux that builds,
tests, analyzes, or otherwise supports software targeting QNX 8.0."*
RIFT-QNX analyses QNX 8.0 kernel traces, evaluates a QNX resource-manager
contract, and verifies a QNX-specific correction.

### Main technology requirement — named products

RIFT-QNX meets the requirement on **both** eligible routes: it is a
host-based tool that analyses and verifies software targeting QNX 8.0,
and the software it targets is a genuine QNX 8.0 resource manager.

- **QNX SDP 8.0 (via QNX Everywhere)** — the target operating system and
  toolchain. Obtained under the free non-commercial licence on an
  authorised x86-64 host; never committed to this repository.
- **`qcc -Vgcc_ntox86_64`** — compiles both target components:
  `qnx/target/resource_manager/Makefile` (`rift_resmgr`,
  `rift_resmgr_deferred`) and `qnx/target/clients/Makefile`
  (`load_client`, `workload_controller`). Both Makefiles fail loudly when
  `qcc` is absent instead of producing a bad binary.
- **Neutrino message passing** — the client/server fabric of the product:
  clients `open()`/`write()` to the manager (`load_client.c`); the manager
  saves the receive id and replies with `MsgReply()` (`resmgr_main.c:140`),
  exactly once per request.
- **QNX resource-manager framework** — `resmgr_attach()` registers
  `/dev/rift_resmgr` (`resmgr_main.c:310`); handlers are
  `blocking_handler()` (:92, the faulty baseline) and
  `deferred_handler()` (:149, the fix) returning `_RESMGR_NOREPLY` (:176)
  so the worker returns to `RECEIVE`; `iofunc_write_verify()` (:188) is the
  standard I/O plumbing.
- **QNX thread pool** — `thread_pool_create()` / `thread_pool_start()` with
  `lo_water`/`increment`/`hi_water`/`maximum` attributes: the exhaustion
  knob the invariant is measured against.
- **QNX kernel tracing utilities** — `qnx/target/scripts/capture_run.sh`
  runs the documented `tracelogger -c … -f <file> -F1 -F2 -F7`,
  `traceprinter -f <file> -o <file>` and `pidin` invocations. The host
  detector (`qnx/host/rift_qnx/analysis/receive_reserve.py`,
  `evaluate()` at :98) reads THREAD states `THRECEIVE`/`THSEND` and COMM
  `SND_MESSAGE`/`REC_MESSAGE`/`REPLY_MESSAGE` events out of that trace —
  QNX's vocabulary, not an invented one.
- **QEMU `ntox86_64` guest** — `qnx/target/scripts/run_qemu.sh` and
  `qnx/host/rift_qnx/replay/qemu_replay.py` boot the x86_64 guest with
  `virtio-net-pci,netdev=net0`, push the capture script and binaries in,
  run the workload inside the guest and retrieve the fresh trace. The
  command line is covered by 14 tests; it has not been booted here because
  no SDP image exists on the development machine.

In the demo film (https://youtu.be/CIahzNMIFb8): **0:57** the real CLI
reproduces the violation from a trace (exit 1); **1:33** the deferred
correction passes the same contract and `verify-fix` returns
`FIX_VERIFIED`; **1:59** the QNX target source and capture commands are
shown, with the on-screen statement that no live SDP/QEMU exists on the
recording machine — `replay` returns INSUFFICIENT (exit 3) rather than a
fabricated pass. The demo traces are committed fixtures in exact QNX 8.0
`traceprinter -f` format, labelled as fixtures on screen; a live capture
through `capture_run.sh` uses the identical format.

---

## Significant updates (for an existing project)

The rules: *"Projects must be either newly created by the Entrant between
November 2, 2026 and December 15, 2026, or, if the Entrant's Project existed
prior to the Hackathon Submission Period (November 2, 2026), must have been
significantly updated after the start of the Hackathon Submission Period.
Entrants should explain how their Project was significantly updated during
the Submission Period."*

RIFT existed before the Submission Period; **RIFT-QNX did not**. Everything
under `qnx/` was created during the Submission Period, and the original RIFT
and DELTA code is unchanged. The significant update is the addition of an
entire QNX 8.0 assurance product:

- **`qnx/target/`** — a dual-mode QNX 8.0 resource manager
  (`resmgr_attach`, `thread_pool_create`/`start`, `MsgReply`,
  `_RESMGR_NOREPLY`, the `iofunc` layer), a concurrent multi-process and
  multi-thread workload client, scenario definitions, and a live
  kernel-trace capture script using the real `tracelogger`, `traceprinter`
  and `pidin` invocations.
- **`qnx/host/rift_qnx/`** — a new host tool: a parser for the real QNX 8.0
  `traceprinter -f` output, trace-derived identity discovery, the
  receive-reserve contract detector, a hash-sealed incident bundle, the
  capture/replay/verify pipeline, a QEMU replay transport and the
  `rift-qnx` CLI with its exit-code contract.
- **`qnx/tests/`** — 114 checks, including a real multi-threaded concurrency
  test of the deferred-reply exactly-once invariant, a QEMU command-line
  test suite, and a suite that pins the target sources to the QNX SDP 8.0
  library reference (the I/O function table must never be a positional
  initializer, and the two build variants must never share an object file).
- **`qnx/docs/`** — the build-against PRD, the agent instructions with a full
  Real / Real but simplified / Fixture / Not built honesty table, and the
  hero demo.
- **`.github/workflows/build-qnx80.yml`** — a headless QNX SDP 8.0 install and
  `qcc -Vgcc_ntox86_64` compile on a GitHub runner, following QNX's own CI
  recipe, so the real target build needs no multi-gigabyte download on the
  contributor's machine. Credentials go through an options file, the installer
  log is scrubbed, the licence activation is released on exit, and the job
  fails if the two resource-manager variants are byte-identical.
- **`qnx/codelab/`** — a codelab that takes the reader from `qcc` to a live
  kernel trace and the deferred-reply correction.
- **Documentation** — the root `README.md` was restructured to lead with
  RIFT-QNX, and every claim in the QNX documentation carries its evidence.

The full file-level breakdown is in `qnx/HACKATHON_CHANGELOG.md`.

---

## Bonus prize — Best Codelab / Tutorial

The rules: *"Provide the URL of a codelab or tutorial authored during the
Submission Period that teaches the reader how to perform a task on or for
QNX 8.0. The codelab is not required to relate to the Entrant's Project."*

This submission includes one, written during the Submission Period:

> **Build a QNX 8.0 Resource Manager That Never Loses Its Receive Reserve**
> — https://github.com/HillaryIkhais/RIFT/blob/qnx/resource-manager-assurance/qnx/codelab/README.md

It takes the reader from `qcc -Vgcc_ntox86_64` to a live kernel trace: build
a real resource manager, drive it with concurrent clients, capture a genuine
`.kev` with `tracelogger`/`traceprinter`, read the receive reserve out of the
THREAD-class events, and then fix the stall with the `_RESMGR_NOREPLY`
deferred-reply pattern.

---

## Video

- **Must be**: under 3 minutes, uploaded to **YouTube**, and **publicly
  visible** (the rules say a Vimeo or self-hosted link does not meet the
  requirement).
- **Must not** include third-party trademarks or copyrighted music. The
  narration is a free open-source neural voice (Kokoro-82M) generated
  locally, and the pulse/tone are synthesised in code; there is no music
  track.
- The submission film is `qnx/docs/video/film/RIFT-DEMO.mp4` (160 s,
  1920x1080): a directed motion-design film whose product scenes show the
  real `rift-qnx` CLI output captured from actual runs (`film/evidence/`).
  It is labelled throughout as a host-tool demo against committed fixture
  traces in `traceprinter` format, and Scene 06 states plainly that no
  live QNX SDP/QEMU exists on the recording machine. Nothing simulates a
  QNX boot. Upload this file (with `RIFT-THUMBNAIL.png`), not the older
  screen recording in `qnx/docs/video/recording/`.

**Uploaded:** https://youtu.be/CIahzNMIFb8 (public, 160 s)

**Two on-screen strings in that upload are stale.** The file in this
repository is the corrected cut; the upload predates it, and YouTube cannot
replace a video's file. Nothing else in the film changed.

| Where | In the upload | Corrected in the repo |
|---|---|---|
| Scene 06, 2:05–2:24 | `tracelogger -r -w -b 256 -f <file> -F1 -F2 -F7` | `tracelogger -c -w -b 256 -k 8 -f <file> -F1 -F2 -F7` |
| Closing card, 2:36–2:40 | "91 checks" | "114 checks" |

The command in `qnx/target/scripts/capture_run.sh` and the count reported by
`python3 qnx/tests/run_all.py` are the authoritative versions, and both are
regenerable in one command. Paste-ready pinned comment for the upload:

> Two captions in this cut are out of date; the current source is in the
> repository. The capture command is `tracelogger -c -w -b 256 -k 8 -f
> "$KEV" -F1 -F2 -F7` (linear mode, not `-r` ring mode), and the host suite is
> now 114 checks, not 91 — run `python3 qnx/tests/run_all.py`. Everything else
> in the film, including the fixture labels and the statement that no live QNX
> SDP/QEMU exists on the recording machine, is unchanged. Corrected cut:
> `qnx/docs/video/film/RIFT-DEMO.mp4` on branch
> `qnx/resource-manager-assurance`.

---

## Manual steps before submitting

Already done (verified through the GitHub API and unauthenticated fetches):

- [x] **Default branch is `qnx/resource-manager-assurance`**, so the
  repository home page and a plain `git clone` both land on the QNX work.
  `main` is untouched at `56dcf66`.
- [x] **The About panel detects the MIT licence** (`LICENSE` at the root).
- [x] **Description and topics set**: "RIFT-QNX — QNX 8.0 resource-manager
  incident replay & assurance: capture, freeze, replay and verify fixes
  against the original failure."; topics `devtools, hackathon, qnx,
  qnx-everywhere, qnx8, resource-manager`.
- [x] **Video is public on YouTube**: https://youtu.be/CIahzNMIFb8 (160 s).
  Note it is the pre-correction cut — see "Video" above.

Still the submitter's to do:

1. **Add the three QNX secrets** so the real `qcc` compile can run:
   *Settings → Secrets and variables → Actions → New repository secret* —
   `QNX_USER`, `QNX_PASSWORD`, `QNX_LICENSE`. The licence key only appears in
   the myQNX License Manager after **Accept → Deploy**. Then
   *Actions → Build QNX 8.0 target → Run workflow*. Until then the workflow
   skips cleanly and reports why.
2. **Pin the correction comment on the video** (text in "Video" above), since
   the upload predates the corrected cut.
3. **Paste the form answers above into Devpost**, in the
   **Developer Tooling & Host Tools** category, and use the branch URL
   `https://github.com/HillaryIkhais/RIFT/tree/qnx/resource-manager-assurance`
   rather than the bare repository URL.
4. **Re-read the form** for a "How did you improve your project during the
   hackathon?" field and paste the "Significant updates" section above.
5. **Submit before Dec 15, 2026 2:00 PM EST / 8:00 PM WAT.** The Nov 30 date
   in the PRD was an internal freeze, not the official deadline.
