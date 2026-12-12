# Codelab: Build a QNX 8.0 Resource Manager That Never Loses Its Receive Reserve

**A hands-on codelab for QNX 8.0 (QNX Everywhere).**

In this codelab you will write a real QNX 8.0 resource manager, drive it with
a concurrent client, capture a live kernel trace with the QNX tracing
utilities, and read the trace back to prove that the resource manager kept at
least one worker parked in `RECEIVE`.

You will end with something you can run on any QNX 8.0 x86_64 machine or in
QEMU, and a trace you can inspect yourself.

> **Time**: 45–60 minutes.
> **Target**: QNX 8.0 (`ntox86_64`), on physical hardware or under QEMU.
> **Toolchain**: `qcc -Vgcc_ntox86_64` from QNX SDP 8.0.
> **Cost**: QNX Everywhere is free for non-commercial use.

---

## What you will build

A resource manager at `/dev/rift_codelab` with:

- a worker thread pool configured with `lo_water`, `increment`, `hi_water` and
  `maximum`;
- a write handler that can work in one of two modes — **blocking** (the slow
  work happens on the receive path) or **deferred** (the handler returns
  `_RESMGR_NOREPLY` and a completion worker replies later);
- a client that opens the manager from several processes and several threads
  at once.

Then you will trace it and measure, from the kernel's own events, how many
workers were sitting in `RECEIVE` while requests were outstanding.

## Why this is worth doing

A QNX resource manager serves I/O requests from a pool of workers. Each
client's request travels through the kernel and lands in a worker's receive
queue; the worker replies and the client continues.

That design carries one requirement that is easy to break:

> **While requests are in flight, at least one worker must be parked in
> `RECEIVE`, waiting for work.**

If every worker is busy, no worker can accept the next request, and clients
pile up blocked in `SEND`. The service freezes. The system restarts, the
spike passes, and the failure is gone — leaving you with a customer report
and no reproduction.

This codelab gives you a way to *see* that invariant in the kernel trace, so
you can tell a healthy resource manager from a starving one without guessing.

> **A note on the sample code.** The code in this repository was written
> against the QNX 8.0 API but **has not been compiled**, because the machine
> it was authored on has no QNX SDP. Treat the snippets as the shape of the
> solution; if a flag or a field name differs from your SDP build, the
> `resmgr_attr_t` / `thread_pool_attr_t` definitions in your SDP headers are
> the authority. The host-side analysis tool that reads the resulting trace is
> fully tested and runs anywhere.

---

## Before you start

### 1. Get QNX Everywhere

Download **QNX SDP 8.0** from
<https://qnx.software/en/developers/get-started/qnx-everywhere> and install
it. QNX SDP 8.0 development hosts are **x86-64 Windows or x86-64 Linux**.

If you have never used QNX, the target may already be running on the
development machine itself — QNX Everywhere installs a QNX 8.0 target
alongside the host tools.

### 2. Set up your shell

Every QNX command needs the SDP environment:

```bash
. /path/to/qnx800/qnxsdp-env.sh
```

Check it:

```bash
qcc -Vgcc_ntox86_64 --version
```

You should see the GCC version bundled with the SDP. If `qcc` is not found,
the environment script was not sourced.

### 3. Get the sample code

This codelab's code is part of the RIFT-QNX repository:

```bash
git clone --branch qnx/resource-manager-assurance https://github.com/HillaryIkhais/RIFT.git
cd RIFT/qnx/target
```

Or just copy the three source files you need:

| File | Role |
|---|---|
| `resource_manager/src/resmgr_main.c` | the resource manager |
| `resource_manager/src/request_queue.c` | the deferred-reply queue |
| `clients/src/load_client.c` | the concurrent client |

### 4. You need root

`tracelogger` attaches to the kernel's trace buffer and needs root on an
instrumented `procnto`. If you are on the development machine itself, use
`sudo`.

---

## Task 1 — Build and run the resource manager

Build both modes:

```bash
cd resource_manager
make all
```

You should end up with two binaries:

```
rift_resmgr            # blocking mode — the fault
rift_resmgr_deferred   # deferred mode — the fix
```

Build the client too:

```bash
cd ../clients
make all
```

Now run the resource manager. It registers the path `/dev/rift_resmgr`:

```bash
sudo ./rift_resmgr -m 0 -l 1 -i 1 -h 4 -x 4
```

| Flag | Meaning | Value here |
|---|---|---|
| `-m` | mode: `0` = blocking (the fault), `1` = deferred (the fix) | `0` |
| `-l` | `lo_water` — workers always kept available | `1` |
| `-i` | `increment` — how many workers to add as the load grows | `1` |
| `-h` | `hi_water` — the starting pool size | `4` |
| `-x` | `maximum` — the largest the pool may grow | `4` |
| `-p` | worker priority | default |
| `-s` | worker stack size | default |
| `-b` | nanoseconds spent inside the **blocking** handler | `250000000` (250 ms) |
| `-d` | nanoseconds spent inside the **completion** worker | `50000000` (50 ms) |

**What just happened:** `resmgr_attach()` registered `/dev/rift_resmgr`, and
`thread_pool_create()` / `thread_pool_start()` started the worker pool. The
pool's attributes are the knob you are about to push.

## Task 2 — Drive it with concurrent clients

In another terminal:

```bash
cd ../clients
sudo ./load_client -c 1 -t 4 -n 200
```

| Flag | Meaning |
|---|---|
| `-c` | client id (use a different id for each client process) |
| `-t` | threads per client |
| `-n` | requests per thread |
| `-b` | the client's own response budget in nanoseconds |
| `-o` | write per-request measurements as JSONL |

For several client processes at once, run `workload_controller`, which forks
the clients and merges their output:

```bash
sudo ./workload_controller -c 8 -t 4 -n 200
```

**What to look for:** the client prints a completion latency summary for
every run. In blocking mode, the latency climbs steeply and the client
threads sit in `SEND`. In deferred mode, it stays flat.

## Task 3 — Capture a live kernel trace

This is the part that makes the difference between "it looked slow" and "I
can prove it".

```bash
sudo tracelogger -c -w -b 256 -k 8 -f /tmp/rift.kev -F1 -F2 -F7 &
```

| Flag | Meaning |
|---|---|
| `-c` | continuous mode — capture until the tracer is stopped (the default is iterations mode) |
| `-w` | log **wide** events: several times more data, including the communication-class parameters RIFT uses to join client threads to their messages |
| `-b 256` | maximum number of dynamic buffers used to copy events out to the file (default 64) |
| `-k 8` | kernel buffers per CPU (default 8) |
| `-f` | **the event file** (it is `-f`, *not* `-o`) |
| `-F1` | **disables** kernel calls |
| `-F2` | **disables** interrupts |
| `-F7` | **disables** system events |

`-F` *disables* a class; several may be given. Disabling 1, 2 and 7 keeps the
`PROCESS`, `THREAD` and `COMMUNICATION` classes, which is what RIFT reads.

Run the workload again, then stop the tracer with **Ctrl-C** (SIGINT):

```bash
sudo ./workload_controller -c 8 -t 4 -n 200
# ... in the tracer terminal: Ctrl-C
```

This script runs in **linear** mode (the default, no `-r`). In ring mode the
tracer keeps the events in the kernel buffer and only writes the file on
SIGINT, overwriting the buffer as it wraps — so the beginning of a long
capture can be lost. In linear mode filled buffers are flushed to the event
file as they are produced.

Normalize the trace:

```bash
traceprinter -f /tmp/rift.kev -o /tmp/rift.traceprinter.txt
```

`traceprinter` checks for a valid QNX licence key before it runs. If the
target has no activated licence it will refuse; copy the `.kev` to your SDP
host and run `traceprinter` there instead.

And capture the process and thread inventory while the workload is running, in
a third terminal:

```bash
pidin info
pidin threads
```

`pidin` is the QNX 8.0 utility for this. `pidinfo` was its name in QNX 6.x
and is not present in QNX 8.0.

**What you have now:** a genuine `.kev` from a live QNX 8.0 kernel, the
normalized event stream QNX's own `traceprinter` produced, and a snapshot of
every thread's state.

## Task 4 — Read the receive reserve out of the trace

Open the normalized trace. Each line carries a cycle timestamp, the CPU, and
the event with its parameters:

```
t:0x2a4f1180 CPU:00 THREAD :THRECEIVE pid:100 tid:101
t:0x2a4f11c0 CPU:01 THREAD :THRUNNING pid:100 tid:101
```

Two event classes matter:

**THREAD class** — the state of each thread. `THRECEIVE` means the thread is
parked waiting for work; `THSEND` means it is blocked sending a message;
`THRUNNING` means it is executing.

**COMM class** — the message traffic. `SMSG` is a send, `RMSG` is a receive,
and `REPLY` is a reply:

```
t:0x2a4f2200 CPU:00 COMM   :SMSG rcvid:0x4 pid:200
```

The header of the file gives you the time base:

```
TRACE_CYCLES_PER_SEC=1000000000, TRACE_DATE=..., TRACE_SYS_RELEASE=8.0.0
```

Cycle stamps only become microseconds if `TRACE_CYCLES_PER_SEC` is present.
**If your trace has no time base, you cannot make a timing claim at all** —
do not divide by a guessed constant.

Now the exercise: for the resource manager's worker threads only, find the
intervals during which **none** of them was in `THRECEIVE` while a client
request was outstanding.

> **Careful — the main thread is not a worker.** A QNX resource manager's
> main thread blocks in `thread_pool_start()` by design. It is usually the
> same id as the process id. Counting it as receive reserve makes every
> correct implementation look broken.

If you find such an interval, you have found the bug: the pool was exhausted,
and clients had nowhere to go but `SEND`.

## Task 5 — Fix it with the deferred-reply pattern

Now run the corrected build against the same workload:

```bash
sudo ./rift_resmgr_deferred -m 1 -l 1 -i 1 -h 4 -x 4
```

and repeat Task 3.

The difference is in the handler. The blocking version does the slow work
*before* replying, so the worker never returns to `RECEIVE`:

```c
/* blocking handler — the worker is occupied for the whole operation */
static int blocking_handler(void *ctp, msg_t *msg, unsigned int extra)
{
    int  nbytes = do_the_slow_work();
    MsgReply(ctp->rcvid, nbytes, NULL, 0);
    return _RESMGR_NOREPLY;
}
```

The deferred version takes the receive id, promises a reply later, and lets the
worker go straight back to `RECEIVE`:

```c
/* deferred handler — the worker returns to the pool immediately */
static int deferred_handler(resmgr_context_t *ctp, io_write_t *msg)
{
    pending_request_t req;
    req.rcvid  = ctp->rcvid;      /* keep the receive id */
    req.nbytes = (uint32_t)msg->i.nbytes;
    req.received_ns = now_ns();

    if (request_queue_push(&queue, &req) != 0) {
        return EAGAIN;             /* backpressure: let the library reply */
    }

    /* 3. promise a reply later; the worker returns to the receive pool */
    return _RESMGR_NOREPLY;
}
```

and a completion worker delivers the real reply, exactly once:

```c
static void *completion_worker(void *arg)
{
    pending_request_t req;

    while (request_queue_pop(&queue, &req) == 0) {
        do_the_slow_work();

        /* exactly one reply per receive id. The status for an _IO_WRITE is
           the number of bytes written -- the same count the blocking
           handler reports. */
        MsgReply(req.rcvid, (int)req.nbytes, NULL, 0);
    }
    return NULL;
}
```

Two details that are easy to get wrong:

1. **One reply per receive id, never two and never zero.** If a receive id is
   delivered twice, `MsgReply()` runs twice on the same message. If one is
   lost, the client waits forever. Both are invisible in the trace unless you
   look for them.
2. **The reply status must be the byte count** for an `_IO_WRITE` request, or
   the client sees an error. And an *error* must be reported by returning the
   errno from the handler (`return EAGAIN;`) — not by passing a positive
   errno as the `MsgReply()` status, which the client would read as "that
   many bytes were written".

Re-trace it and compare. The worker threads should now show `THRECEIVE` for
most of the run, and the clients should not spend time in `THSEND`.

---

## Task 6 — Automate the check

Doing this by hand works once. Doing it on every change is what makes it
useful.

The RIFT-QNX host tool does exactly this, and it runs on **any** Python 3.10+
machine — no QNX needed for the analysis itself:

```bash
python3 qnx/tests/run_all.py
```

It parses the real `traceprinter` output, evaluates the receive-reserve
contract, freezes the incident under a SHA-256 seal, and verifies a
correction against the same workload and the same contract.

---

## You have completed the codelab when

- [ ] You have built a QNX 8.0 resource manager and a client with `qcc`.
- [ ] You have captured a genuine `.kev` with `tracelogger` and normalized it
      with `traceprinter`.
- [ ] You have identified the resource manager's worker threads in the trace
      and **excluded the main thread**.
- [ ] You have found the interval where the receive reserve hit zero in
      blocking mode, and shown it is gone in deferred mode.
- [ ] You have explained, from the trace, why the clients blocked in `SEND`.

## Troubleshooting

**`tracelogger` says it cannot attach.** It needs root and an instrumented
kernel. Try `sudo`, and check that `procnto` was started with tracing
enabled.

**`traceprinter` produces an empty file.** The tracer was stopped before it
flushed. Send **SIGINT** (Ctrl-C) rather than **SIGKILL**.

**`traceprinter` refuses to run.** It checks for a valid QNX licence key
before it does anything. Activate a licence on the target, or copy the `.kev`
to your SDP host and run `traceprinter` there.

**My durations are nonsense.** The trace has no `TRACE_CYCLES_PER_SEC`
header, so the cycle stamps cannot be converted. Capture the trace again and
check the header before you trust any number.

**The main thread shows up as a worker.** Filter on the resource manager's
main thread id — it is normally equal to the process id — and exclude it.

**My fix did not change anything.** Check that the deferred handler really
returns `_RESMGR_NOREPLY` *before* the slow work, and that the slow work is
not still being done inline in the handler.

## Learn more

- [QNX Neutrino Resource Manager API](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/r/resource_manager.html)
- [QNX Neutrino message passing](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/message_passing.html)
- [QNX System Profiler and the tracing utilities](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/t/tracelogger.html)
- [QNX Everywhere](https://qnx.software/en/developers/get-started/qnx-everywhere)

---

*Authored during the QNX Global Hackathon 2026 Submission Period
(November 2 – December 15, 2026). The sample code lives in the
[RIFT-QNX repository](https://github.com/HillaryIkhais/RIFT/tree/qnx/resource-manager-assurance)
under `qnx/target/`.*
