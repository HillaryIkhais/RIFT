#!/bin/sh
#
# RIFT-QNX: capture a QNX kernel trace on the target.
#
# Run on the QNX 8.0 target (or via qnxrun/ssh). Produces a .kev trace file
# and normalized traceprinter output for RIFT-QNX host analysis.
#
# Usage: ./capture_trace.sh <duration_seconds> <output_prefix>
#
# QNX 8.0 Utilities Reference:
#   tracelogger ... -f file        the event file is written with -f
#   traceprinter [-nv] [-f file]   the event file is read with -f
#
set -eu

DURATION="${1:-30}"
PREFIX="${2:-rift_trace}"
KEV="${PREFIX}.kev"
TP="${PREFIX}.traceprinter.txt"

echo "[capture_trace] Starting tracelogger for ${DURATION}s -> ${KEV}"

# Ring mode (-r) keeps the events in the kernel buffer and writes them to the
# .kev file when tracelogger is interrupted. Keep the THREAD, PROCESS and
# COMMUNICATION classes; disable kernel calls, interrupts and system events.
tracelogger -r -w -b 256 -f "${KEV}" -F1 -F2 -F7 &
TRACELOGGER_PID=$!

# Give tracelogger a moment to attach to the instrumented kernel.
sleep 1

# The workload/resource manager run here (orchestrated by the harness).
# This script just holds the capture window; the harness launches the RM + clients.
sleep "${DURATION}"

# Stop tracelogger: SIGINT makes it flush the ring buffer to the .kev file.
kill -INT "${TRACELOGGER_PID}" 2>/dev/null || true
wait "${TRACELOGGER_PID}" 2>/dev/null || true

echo "[capture_trace] Trace captured: ${KEV}"

# Normalize with traceprinter (run after capture, on host or target).
if command -v traceprinter >/dev/null 2>&1; then
    traceprinter -f "${KEV}" -o "${TP}" || traceprinter -f "${KEV}" > "${TP}"
    echo "[capture_trace] Normalized output: ${TP}"
else
    echo "[capture_trace] traceprinter not found; raw .kev preserved for host parsing."
fi
