#!/bin/sh
#
# RIFT-QNX: capture a QNX kernel trace on the target.
#
# Run on the QNX 8.0 target (or via qnxrun/ssh). Produces a .kev trace file
# and, when the target can run it, normalized traceprinter output for RIFT-QNX
# host analysis.
#
# Usage: ./capture_trace.sh <duration_seconds> <output_prefix>
#
# QNX 8.0 Utilities Reference:
#   tracelogger ... -f file        the event file is written with -f
#   traceprinter [-nv] [-f file]   the event file is read with -f
#
# Notes:
#   * Linear mode (the default) flushes filled buffers to the event file
#     immediately. Ring mode (-r) only writes the file on SIGINT and
#     overwrites its kernel buffer as it wraps, so the start of a long
#     capture can be lost. This script uses linear mode.
#   * "-F num" DISABLES a class: 1 Kernel calls, 2 Interrupt, 3 Process,
#     4 Thread, 6 Communication, 7 System. Disabling 1, 2 and 7 keeps
#     PROCESS, THREAD and COMMUNICATION.
#   * tracelogger must run as root, on an instrumented procnto.
#
set -eu

DURATION="${1:-30}"
PREFIX="${2:-rift_trace}"
KEV="${PREFIX}.kev"
TP="${PREFIX}.traceprinter.txt"

if ! command -v tracelogger >/dev/null 2>&1; then
    echo "[capture_trace] tracelogger not found on the target" >&2
    exit 4
fi

if [ "$(id -u 2>/dev/null || echo 1000)" != "0" ]; then
    echo "[capture_trace] tracelogger must run as root" >&2
    exit 4
fi

echo "[capture_trace] Starting tracelogger for ${DURATION}s -> ${KEV}"

tracelogger -c -w -b 256 -k 8 -f "${KEV}" -F1 -F2 -F7 &
TRACELOGGER_PID=$!

# Give tracelogger a moment to attach to the instrumented kernel.
sleep 1

# The workload/resource manager run here (orchestrated by the harness).
# This script just holds the capture window; the harness launches the RM + clients.
sleep "${DURATION}"

# Stop tracelogger: SIGINT makes it exit cleanly. In linear mode the buffers
# have already been flushed to the event file.
kill -INT "${TRACELOGGER_PID}" 2>/dev/null || true
wait "${TRACELOGGER_PID}" 2>/dev/null || true

if [ ! -s "${KEV}" ]; then
    echo "[capture_trace] no event file was produced (${KEV})" >&2
    exit 4
fi

echo "[capture_trace] Trace captured: ${KEV}"

# Normalize with traceprinter (run after capture, on host or target).
# traceprinter checks for a valid QNX licence key before it does anything, so
# a target without an activated licence cannot normalize its own trace. The
# raw .kev is preserved in that case for host-side normalization.
if command -v traceprinter >/dev/null 2>&1; then
    if traceprinter -f "${KEV}" -o "${TP}" 2>/dev/null \
       || traceprinter -f "${KEV}" > "${TP}" 2>/dev/null; then
        if [ -s "${TP}" ]; then
            echo "[capture_trace] Normalized output: ${TP}"
        else
            rm -f "${TP}"
            echo "[capture_trace] traceprinter produced no output; raw .kev preserved for host parsing."
        fi
    else
        rm -f "${TP}"
        echo "[capture_trace] traceprinter refused to run (licence key required); raw .kev preserved for host parsing."
    fi
else
    echo "[capture_trace] traceprinter not found; raw .kev preserved for host parsing."
fi
