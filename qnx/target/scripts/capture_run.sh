#!/bin/sh
#
# RIFT-QNX: run one scenario on the QNX 8.0 target and capture the kernel
# trace that proves what happened.
#
# This script runs ON THE TARGET (or under qnxrun / ssh). It:
#   1. starts tracelogger in ring mode and captures the THREAD, PROCESS and
#      COMMUNICATION classes,
#   2. starts the resource manager under test,
#   3. runs the concurrent client workload,
#   4. stops the capture,
#   5. records the process/thread inventory,
#   6. normalizes the trace with `traceprinter -f`,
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
#   4 environment failure (no tracelogger / traceprinter / instrumented kernel)
#
# The QNX 8.0 Utilities Reference specifies:
#   tracelogger [-acEPRruw] ... [-f file] ...   -> the event file is -f
#   traceprinter [-nv] [-f file] [-o out_file]  -> the event file is -f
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
if ! command -v traceprinter >/dev/null 2>&1; then
    echo "capture_run: traceprinter not found on the target" >&2
    exit 4
fi

MODE_FLAG=0
if [ "${MODE}" = "deferred" ]; then
    MODE_FLAG=1
fi

# ---------------------------------------------------------------------------
# 1. Kernel trace capture.
#    Ring mode (-r) keeps the events in the kernel buffer and writes them to
#    the .kev file when tracelogger is interrupted, so no events are lost.
#    Classes: keep THREAD (4), PROCESS (3) and COMMUNICATION (6); disable
#    kernel calls (-F1), interrupts (-F2) and system (-F7) to keep the trace
#    small. PROCESS is required: it carries the process names.
# ---------------------------------------------------------------------------
KEV="${WORKDIR}/trace.kev"
TP="${WORKDIR}/trace.traceprinter.txt"
MEAS="${WORKDIR}/measurements.jsonl"
PIDINFO="${WORKDIR}/pidinfo.txt"

echo "capture_run: starting tracelogger -> ${KEV}"
tracelogger -r -w -b 256 -f "${KEV}" -F1 -F2 -F7 &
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
# 4. Stop the resource manager and flush the trace.
# ---------------------------------------------------------------------------
kill "${RM_PID}" 2>/dev/null || true
wait "${RM_PID}" 2>/dev/null || true

kill -INT "${TRACELOGGER_PID}" 2>/dev/null || true
wait "${TRACELOGGER_PID}" 2>/dev/null || true

# ---------------------------------------------------------------------------
# 5. Process/thread inventory (cross-check for the identity of the trace).
# ---------------------------------------------------------------------------
pidinfo -T > "${PIDINFO}" 2>&1 || pidinfo > "${PIDINFO}" 2>&1 || true

# ---------------------------------------------------------------------------
# 6. Normalize the trace on the target.
# ---------------------------------------------------------------------------
echo "capture_run: normalizing trace with traceprinter"
traceprinter -f "${KEV}" -o "${TP}" || traceprinter -f "${KEV}" > "${TP}"

if [ ! -s "${TP}" ]; then
    echo "capture_run: traceprinter produced no output" >&2
    exit 4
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
