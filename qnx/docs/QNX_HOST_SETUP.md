# Getting a genuine QNX 8.0 build and trace

This is the one thing the repository cannot do for itself. Everything in
`qnx/` that touches QNX has been written against the QNX 8.0 API and the
QNX 8.0 Utilities Reference, but it has **never been compiled**, because the
development machine is an Apple Silicon Mac and QNX SDP 8.0 requires an
x86-64 Windows or x86-64 Linux host.

This document is the shortest path from "nothing" to "a real `.kev` from a
real QNX 8.0 kernel".

---

## What you need

| | |
|---|---|
| **Host** | x86-64 Windows or x86-64 Linux. (An Apple Silicon Mac works via the container path below.) |
| **SDP** | QNX SDP 8.0 — free for non-commercial use via QNX Everywhere: <https://qnx.software/en/developers/get-started/qnx-everywhere> |
| **Target** | the `ntox86_64` image in QEMU (`qemu-system-x86_64`), or a physical QNX machine |
| **Licence** | the SDP ships with a non-commercial licence for personal use; a commercial deployment needs a paid licence |

---

## Option A — an x86-64 Linux or Windows machine (the straightforward path)

### 1. Install the SDP

Download and install QNX SDP 8.0 for your host. Note the exact version and
host OS — they are part of the evidence.

### 2. Source the environment and check the toolchain

```bash
. /path/to/qnx800/qnxsdp-env.sh
qcc -Vgcc_ntox86_64 --version
```

If `qcc` is not found, the environment script was not sourced.

### 3. Clone the branch and build

```bash
git clone --branch qnx/resource-manager-assurance https://github.com/HillaryIkhais/RIFT.git
cd RIFT
make -C qnx/target/resource_manager all
make -C qnx/target/clients all
```

Expected:

```
qnx/target/resource_manager/rift_resmgr
qnx/target/resource_manager/rift_resmgr_deferred
qnx/target/clients/load_client
qnx/target/clients/workload_controller
```

**The Makefiles fail loudly when the toolchain is missing** — they never
produce a bad binary.

### 4. Record the environment

```bash
./qnx/target/scripts/record_environment.sh > qnx_environment.json
```

This captures the SDP version, host OS and architecture, compiler version,
target variant and QEMU version. A result is only reproducible if the
environment that produced it is known. Keep this file next to the evidence.

### 5. Boot the guest

```bash
./qnx/target/scripts/run_qemu.sh /path/to/qnx800/images/x86_64/qnxsdp-qemu.img
```

The script attaches the virtio NIC with the documented `netdev` property and
forwards the guest's sshd to port 2222 on the host.

### 6. Run the workload on the target and capture the trace

The target-side script does the whole thing — tracer, workload, normalizer,
thread dump:

```bash
ssh -p 2222 root@127.0.0.1 \
  '/path/to/capture_run.sh /tmp/rift_qnx rift_resmgr blocking 1 1 4 4 workload_controller load_client'
```

It produces, inside the guest:

```
/tmp/rift_qnx/trace.kev                # the genuine kernel trace
/tmp/rift_qnx/trace.traceprinter.txt   # the normalized event stream
/tmp/rift_qnx/measurements.jsonl       # the client measurements
/tmp/rift_qnx/pidinfo.txt              # the thread states
```

and prints `RIFT_CAPTURE_OK` on success — the host tool refuses to treat a
run without it as a capture.

### 7. Pull the evidence back and analyse it

```bash
scp -P 2222 root@127.0.0.1:/tmp/rift_qnx/trace.traceprinter.txt ./trace.traceprinter.txt
./qnx/bin/rift-qnx analyze --trace ./trace.traceprinter.txt \
    --pool-maximum 4 --response-budget-ns 100000000
```

Exit code `1` means a violation was verified. The verdict names the exact
interval, in milliseconds, during which the receive reserve was zero.

### 8. Run the corrected build and verify the fix

```bash
# on the target
ssh -p 2222 root@127.0.0.1 \
  '/path/to/capture_run.sh /tmp/rift_qnx rift_resmgr_deferred 1 1 4 4 workload_controller load_client'

# on the host
scp -P 2222 root@127.0.0.1:/tmp/rift_qnx/trace.traceprinter.txt ./trace.deferred.traceprinter.txt

./qnx/bin/rift-qnx freeze --trace ./trace.traceprinter.txt --incident-id RIFT-QNX-INC-LIVE
./qnx/bin/rift-qnx verify-fix --incident RIFT-QNX-INC-LIVE \
    --candidate deferred_handler --candidate-trace ./trace.deferred.traceprinter.txt
```

`verdict: FIX_VERIFIED` means the correction passed **the same contract
under the same workload**.

### 9. Store the live evidence without touching the fixtures

The committed fixtures in `qnx/tests/fixtures/` are synthetic and must stay
that way. Put live evidence in a labelled directory:

```
qnx/examples/live/<date>-<host>/
  qnx_environment.json
  trace.kev
  trace.traceprinter.txt
  trace.deferred.traceprinter.txt
  measurements.jsonl
  pidinfo.txt
  commands.md        # every command you ran, in order
  RESULT.md          # the two verdicts, side by side
```

A live capture uses the identical format as the fixtures — which is exactly
why the fixtures are useful for developing the parser, and exactly why they
must never be presented as captures.

---

## Option B — an Apple Silicon Mac (container path)

The QNX cross-compiler is an x86-64 Linux program. Docker's `linux/amd64`
emulation gives you a genuine x86-64 Linux userland, which is enough to run
`qcc`.

First install SDP 8.0 headlessly into `~/qnx800-sdp` (QNX Software Center
CLI inside an Ubuntu 22.04 `linux/amd64` container, following QNX's
documented CI recipe). This needs a myQNX account with the free
non-commercial licence accepted and deployed — that acceptance is the
account holder's to perform:

```bash
# in YOUR terminal — never paste secrets into a chat or commit them
export QNX_USER='you@example.com' QNX_PASS='…' QNX_LICENSE='XXXX-…'
./qnx/target/scripts/qnx_docker_sdp_install.sh
```

Then build:

```bash
QNX_SDP=~/qnx800-sdp ./qnx/target/scripts/qnx_docker_build.sh
```

The SDP is mounted **read-only** at `/opt/qnx800`. Nothing about it is copied
into the repository: it is proprietary software and is never committed,
never redistributed, and no licence token is ever checked in.

Requirements:

* Docker Desktop (or Docker Engine) with `linux/amd64` emulation — Docker
  Desktop on Apple Silicon does this out of the box.
* An unpacked QNX SDP 8.0 installation containing `qnxsdp-env.sh`.

The container has been verified to run an x86-64 userland with a working
`gcc` and `make`. The QNX cross-compiler itself has not been run this way
because no SDP was available on the development machine.

**Note on the guest:** QEMU under emulation is slow but workable for a
non-interactive boot. The target scripts also run fine against a physical
QNX machine over `ssh`, which is often easier:

```bash
./qnx/bin/rift-qnx run --scenario qnx/target/scenarios/blocking-handler.yaml \
    --transport ssh --target-host 192.168.1.50
```

---

## Option C — no QNX host at all (the honest fallback)

If no authorised QNX host is available, the submission must say so plainly
and the demonstration must be labelled. The repository already does this:

* every command that needs QNX exits with an explicit environment error
  (exit code `3`) instead of reporting success;
* the demo states on screen that its traces are fixtures;
* `qnx/docs/AGENTS.md` grades every component as Real / Real but simplified /
  Fixture / Not built, with the evidence for each line;
* the demo video shows the tool refusing to fabricate a result, on camera.

That is a weaker submission than a real capture, and it should be presented
as such — but it is a defensible one, and it is dramatically better than
shipping a claim nobody can regenerate.

---

## The acceptance checklist

When the live run is done, these are the things a judge will look for:

| # | Check | Evidence |
|---|---|---|
| 1 | The target compiles | The compiler output, and the four binaries |
| 2 | The environment is recorded | `qnx_environment.json` |
| 3 | The trace is genuine | The `.kev` from the guest, plus `traceprinter -f "$KEV" -o "$TP"` run on it |
| 4 | The detector really ran on it | The `rift-qnx analyze` output over the live trace |
| 5 | The correction was re-run on the same workload | The second `.kev`, from the deferred build |
| 6 | The fix is verified against the original incident | `rift-qnx verify-fix` → `FIX_VERIFIED` |
| 7 | The fixtures were not overwritten | The live evidence is in a separate, labelled directory |
| 8 | Every number is regenerable | Every command is in `commands.md` |
