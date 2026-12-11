#!/bin/sh
#
# RIFT-QNX: build the QNX target binaries inside an x86-64 Linux container.
#
# QNX SDP 8.0 development hosts are x86-64 Linux or Windows. An Apple Silicon
# Mac is neither, but `docker run --platform linux/amd64` provides a genuine
# x86-64 Linux userland, which is enough to run the QNX cross-compiler.
#
# Usage:
#   QNX_SDP=/path/to/qnx800 ./qnx_docker_build.sh
#
# Requirements:
#   * Docker with linux/amd64 emulation (Docker Desktop on Apple Silicon does
#     this out of the box).
#   * An unpacked QNX SDP 8.0 installation containing qnxsdp-env.sh.
#
# The SDP is mounted READ-ONLY into the container and nothing about it is
# copied into this repository. It is proprietary software: it is never
# committed, never redistributed and never checked in.
#
# The resulting binaries are written next to their sources:
#   qnx/target/resource_manager/rift_resmgr
#   qnx/target/resource_manager/rift_resmgr_deferred
#   qnx/target/clients/load_client
#   qnx/target/clients/workload_controller
#
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
QNX_ROOT=$(dirname "$(dirname "$SCRIPT_DIR")")
REPO_ROOT=$(dirname "$QNX_ROOT")

QNX_SDP="${QNX_SDP:-}"
CONTAINER_IMAGE="${CONTAINER_IMAGE:-debian:bookworm-slim}"
QNX_SDP_MOUNT="/opt/qnx800"

if [ -z "$QNX_SDP" ]; then
    echo "qnx_docker_build: QNX_SDP is not set." >&2
    echo "  Point it at an unpacked QNX SDP 8.0 installation, e.g." >&2
    echo "    QNX_SDP=~/qnx800 ./qnx_docker_build.sh" >&2
    exit 2
fi
if [ ! -d "$QNX_SDP" ]; then
    echo "qnx_docker_build: QNX SDP directory not found: $QNX_SDP" >&2
    exit 2
fi
if [ ! -f "$QNX_SDP/qnxsdp-env.sh" ]; then
    echo "qnx_docker_build: qnxsdp-env.sh not found under $QNX_SDP" >&2
    echo "  This does not look like an unpacked QNX SDP 8.0 installation." >&2
    exit 2
fi
if ! command -v docker >/dev/null 2>&1; then
    echo "qnx_docker_build: docker not found on PATH." >&2
    exit 2
fi

# Resolve to an absolute path so the bind mount works regardless of cwd.
QNX_SDP_ABS=$(CDPATH= cd -- "$QNX_SDP" && pwd)

echo "qnx_docker_build: host   $(uname -s) $(uname -m)"
echo "qnx_docker_build: SDP    $QNX_SDP_ABS (mounted read-only at $QNX_SDP_MOUNT)"
echo "qnx_docker_build: image  $CONTAINER_IMAGE (linux/amd64)"

docker run --rm \
    --platform linux/amd64 \
    -v "$QNX_SDP_ABS:$QNX_SDP_MOUNT:ro" \
    -v "$REPO_ROOT:/work" \
    -w /work \
    "$CONTAINER_IMAGE" \
    sh -c "
        set -eu
        # The SDP environment script wants a writable HOME for its own caches.
        export HOME=/tmp
        export QNX_SDP=$QNX_SDP_MOUNT
        . $QNX_SDP_MOUNT/qnxsdp-env.sh

        echo 'qnx_docker_build: toolchain'
        qcc -Vgcc_ntox86_64 --version 2>&1 | head -2 || true
        echo 'qnx_docker_build: target   x86_64 (ntox86_64)'

        echo 'qnx_docker_build: building the resource manager'
        make -C qnx/target/resource_manager clean
        make -C qnx/target/resource_manager all

        echo 'qnx_docker_build: building the workload'
        make -C qnx/target/clients clean
        make -C qnx/target/clients all

        echo 'qnx_docker_build: artifacts'
        ls -l qnx/target/resource_manager/rift_resmgr \
              qnx/target/resource_manager/rift_resmgr_deferred \
              qnx/target/clients/load_client \
              qnx/target/clients/workload_controller
    "

echo "qnx_docker_build: done. Binaries are in qnx/target/."
