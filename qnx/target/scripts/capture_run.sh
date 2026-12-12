#!/bin/sh
#
# RIFT-QNX: run one scenario on the QNX 8.0 target and capture the kernel
# trace that proves what happened.
#
# This script runs ON THE TARGET (or under qnxrun / ssh). It:
#   1. starts tracelogger and captures the THREAD, PROCESS and COMMUNICATION
#      classes,
#   2. starts the resource manager under test,
#   3. runs the concurrent client workload,
#   4. stops the capture,
#   5. records the process/thread inventory,
#   6. normalizes the trace with `traceprinter -f` when the target can run it,
#   7. prints a machine-readable trailer so the host can retrieve the files.
#
# Usage:
#   capture_run.sh <workdir> <rm_binary> <mode> <lo> <inc> <hi> <max> \
#                  <clients> <threads_per_client> <requests_per_thread> \
#                  <budget_ns> <workload_binary> <client_binary>
#
#   mode: blocking | deferred
#
# Exit codes:
#   0 success
#   4 environment failure (no tracelogger, not root, no instrumented kernel,
#     or an empty trace)
#
# QNX SDP 8.0 Utilities Reference (tracelogger):
#   tracelogger [-acEPRruw] [-A attr] [-b num] [-D sec] [-d mode] [-F num]
#               [-f file] [-k num] [-M -S size] [-n num] [-p addr] [-s num]
#               [-v[v...]]
#   * "-f file" is the event file (the default is /dev/shmem/tracebuffer.kev).
#   * "-F num" DISABLES a class (it does not enable one). The classes are
#     1 Kernel calls, 2 Interrupt, 3 Process, 4 Thread, 6 Communication,
#     7 System. Several -F options may be given.
#   * "-b num" is the number of dynamic buffers (default 64); "-k num" is the
#     number of kernel buffers per CPU (default 8).
#   * "-w" logs wide events (the default is fast events). Wide events carry
#     several times more data, including the communication-class parameters
#     RIFT uses to join client threads to their messages.
#   * tracelogger must run as root, on an instrumented procnto, and only one
#     instance may run at a time.
#
# QNX SDP 8.0 Utilities Reference (traceprinter):
#   traceprinter [-nv] [-f file] [-o out_file] [-p fmt]
#   * "-f file" is the event file to read, "-o out_file" the output.
#   * traceprinter checks for a valid QNX licence key before it does
#     anything. A target without an activated licence therefore cannot
#     normalize its own trace. The raw .kev is always preserved so the host
#     -- which does have an activated SDP licence -- can run traceprinter
#     there instead.
#
set -eu

WORKDIR="${1:?workdir required}"
RM_BIN="${2:?resource manager binary required}"
MODE="${3:-blocking}"
LO="${4:-1}"
INC="${5:-1}"
HI="${6:-4}"
MAX="${7:-4}"
CLIENTS="${8:-8}"
THREADS="${9:-1}"
REQUESTS="${10:-40}"
BUDGET="${11:-100000000}"
WORKLOAD_BIN="${12:-workload_controller}"
CLIENT_BIN="${13:-load_client}"

mkdir -p "${WORKDIR}"
cd "${WORKDIR}"

# ---------------------------------------------------------------------------
# Environment checks. Fail loudly: a capture without a kernel trace is not
# evidence, and RIFT must never report a successful run without one.
# ---------------------------------------------------------------------------
if ! command -v tracelogger >/dev/null 2>&1; then
    echo "capture_run: tracelogger not found on the target" >&2
    exit 4
fi

# tracelogger attaches to the kernel trace buffer; the QNX 8.0 Utilities
# Reference states that it must be run as root.
if [ "$(id -u 2>/dev/null || echo 1000)" != "0" ]; then
    echo "capture_run: tracelogger must run as root" >&2
    exit 4
fi

MODE_FLAG=0
if [ "${MODE}" = "deferred" ]; then
    MODE_FLAG=1
fi

# ---------------------------------------------------------------------------
# 1. Kernel trace capture.
#    Linear mode (the default, no -r) flushes filled buffers to the event
#    file immediately. Ring mode (-r) keeps the events in the kernel buffer
#    and only writes them out on SIGINT, overwriting the buffer as it wraps,
#    so the beginning of a long capture can be lost. Linear mode is the
#    correct choice for a bounded workload run.
#
#    Classes: keep PROCESS (3), THREAD (4) and COMMUNICATION (6); DISABLE
#    kernel calls (-F1), interrupts (-F2) and system events (-F7) to keep
#    the trace small. PROCESS is required: it carries the process names.
# ---------------------------------------------------------------------------
KEV="${WORKDIR}/trace.kev"
TP="${WORKDIR}/trace.traceprinter.txt"
MEAS="${WORKDIR}/measurements.jsonl"
PIDINFO="${WORKDIR}/pidinfo.txt"

echo "capture_run: starting tracelogger -> ${KEV}"
tracelogger -c -w -b 256 -k 8 -f "${KEV}" -F1 -F2 -F7 &
TRACELOGGER_PID=$!

# Give the tracer a moment to attach to the instrumented kernel.
sleep 1

# ---------------------------------------------------------------------------
# 2. The resource manager under test.
# ---------------------------------------------------------------------------
echo "capture_run: starting ${RM_BIN} mode=${MODE} lo=${LO} inc=${INC} hi=${HI} max=${MAX}"
"${RM_BIN}" -m "${MODE_FLAG}" -l "${LO}" -i "${INC}" -h "${HI}" -x "${MAX}" \
    > "${WORKDIR}/resmgr.log" 2>&1 &
RM_PID=$!
sleep 1

# ---------------------------------------------------------------------------
# 3. The concurrent workload.
# ---------------------------------------------------------------------------
echo "capture_run: running workload clients=${CLIENTS} threads=${THREADS} requests=${REQUESTS}"
set +e
"${WORKLOAD_BIN}" -c "${CLIENTS}" -t "${THREADS}" -n "${REQUESTS}" -b "${BUDGET}" \
    --client-bin "${CLIENT_BIN}" -o "${MEAS}" > "${WORKDIR}/workload.log" 2>&1
WORKLOAD_RC=$?
set -e
echo "capture_run: workload exit ${WORKLOAD_RC}"

# ---------------------------------------------------------------------------
# 4. Stop the resource manager and stop the capture.
#    SIGINT makes tracelogger exit cleanly; in linear mode the buffers have
#    already been flushed to the event file.
# ---------------------------------------------------------------------------
kill "${RM_PID}" 2>/dev/null || true
wait "${RM_PID}" 2>/dev/null || true

kill -INT "${TRACELOGGER_PID}" 2>/dev/null || true
wait "${TRACELOGGER_PID}" 2>/dev/null || true

if [ ! -s "${KEV}" ]; then
    echo "capture_run: tracelogger produced no event file (${KEV})" >&2
    echo "capture_run: the target must be running an instrumented procnto" >&2
    exit 4
fi

# ---------------------------------------------------------------------------
# 5. Process/thread inventory (cross-check for the identity of the trace).
#    QNX 8.0 ships "pidin"; "pidinfo" was the name of this utility in QNX
#    6.x and is not present in QNX 8.0.
# ---------------------------------------------------------------------------
if command -v pidin >/dev/null 2>&1; then
    {
        echo "=== pidin info ==="
        pidin info 2>&1 || true
        echo "=== pidin threads ==="
        pidin threads 2>&1 || true
    } > "${PIDINFO}" 2>&1
elif command -v pidinfo >/dev/null 2>&1; then
    pidinfo -T > "${PIDINFO}" 2>&1 || true
else
    echo "capture_run: neither pidin nor pidinfo found on the target" >&2
    exit 4
fi

# ---------------------------------------------------------------------------
# 6. Normalize the trace on the target.
#    Best effort only: traceprinter refuses to run without an activated QNX
#    licence key, and a target usually has none. The raw .kev is preserved
#    either way, and the host normalizes it with its own licensed
#    traceprinter when the target could not.
# ---------------------------------------------------------------------------
TP_OK=0
if command -v traceprinter >/dev/null 2>&1; then
    echo "capture_run: normalizing trace with traceprinter"
    if traceprinter -f "${KEV}" -o "${TP}" 2>"${WORKDIR}/traceprinter.err" \
       || traceprinter -f "${KEV}" > "${TP}" 2>>"${WORKDIR}/traceprinter.err"; then
        if [ -s "${TP}" ]; then
            TP_OK=1
        fi
    fi
fi

if [ "${TP_OK}" -eq 0 ]; then
    rm -f "${TP}"
    echo "capture_run: traceprinter did not produce a normalized trace on the" >&2
    echo "capture_run: target (it needs an activated QNX licence key); the raw" >&2
    echo "capture_run: .kev is preserved for host-side normalization" >&2
fi

# ---------------------------------------------------------------------------
# 7. Machine-readable trailer for the host.
# ---------------------------------------------------------------------------
{
    echo "RIFT_CAPTURE_OK"
    echo "trace_kev=${KEV}"
    echo "trace_text=${TP}"
    echo "measurements=${MEAS}"
    echo "pidinfo=${PIDINFO}"
    echo "workload_exit=${WORKLOAD_RC}"
} > "${WORKDIR}/RESULT"

cat "${WORKDIR}/RESULT"
exit 0
