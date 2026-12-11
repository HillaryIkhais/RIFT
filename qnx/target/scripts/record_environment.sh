#!/bin/sh
#
# RIFT-QNX: record the exact QNX development environment.
#
# The QNX target, the compiler version, the host OS and the QEMU version are
# part of the evidence: a result is only reproducible if the environment that
# produced it is known. This script writes that record as JSON.
#
# Run it on the QNX SDP 8.0 development host:
#
#   . /path/to/qnx800/qnxsdp-env.sh
#   ./record_environment.sh > qnx_environment.json
#
set -eu

QNX_SDP="${QNX_SDP:-${SDP_DIR:-}}"

json_escape() {
    printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | tr '\n' ' '
}

first_line() {
    "$@" 2>/dev/null | head -1 || true
}

QCC_VERSION=$(first_line qcc --version)
QCC_TARGET_VERSION=$(first_line qcc -Vgcc_ntox86_64 --version)
QNX_VERSION=$(first_line qcc --version 2>/dev/null | sed -n 's/.*qcc \([0-9][^ ]*\).*/\1/p')
HOST_OS=$(uname -s)
HOST_ARCH=$(uname -m)
HOST_KERNEL=$(uname -r)
QEMU_VERSION=$(first_line qemu-system-x86_64 --version)
TRACEPRINTER_VERSION=$(first_line traceprinter --version 2>/dev/null)
TRACELOGGER_VERSION=$(first_line tracelogger --version 2>/dev/null)

if [ -f "${QNX_SDP:-/nonexistent}/version" ]; then
    SDP_VERSION=$(head -1 "${QNX_SDP}/version" 2>/dev/null | tr -d '\n')
else
    SDP_VERSION=""
fi

cat <<JSON
{
  "recorded_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "qnx_sdp_version": "$(json_escape "$SDP_VERSION")",
  "qnx_sdp_path_present": $( [ -n "$QNX_SDP" ] && echo true || echo false ),
  "host_os": "$(json_escape "$HOST_OS")",
  "host_arch": "$(json_escape "$HOST_ARCH")",
  "host_kernel": "$(json_escape "$HOST_KERNEL")",
  "compiler_version": "$(json_escape "$QCC_VERSION")",
  "compiler_target_version": "$(json_escape "$QCC_TARGET_VERSION")",
  "target_architecture": "x86_64",
  "target_variant": "ntox86_64",
  "qemu_version": "$(json_escape "$QEMU_VERSION")",
  "traceprinter_version": "$(json_escape "$TRACEPRINTER_VERSION")",
  "tracelogger_version": "$(json_escape "$TRACELOGGER_VERSION")"
}
JSON
