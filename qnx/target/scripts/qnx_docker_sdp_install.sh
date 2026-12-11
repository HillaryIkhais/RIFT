#!/bin/sh
# RIFT-QNX: install QNX SDP 8.0 (QNX Everywhere, free non-commercial) into a
# persistent directory on this Mac, for use by qnx_docker_build.sh.
#
# Why this exists: QNX SDP 8.0 hosts are x86-64 Windows/Linux only, and this
# development machine is Apple Silicon. QNX's documented headless route is
# the QNX Software Center CLI, which runs fine inside an Ubuntu 22.04
# linux/amd64 container (official QNX blog: "Setting up QNX build pipelines
# in open-source repositories"). This script wraps exactly those steps.
#
# You must do the human parts yourself first (a licence acceptance is a
# legal act only the account holder can perform):
#   1. Create a free myQNX account:  https://www.qnx.com/account/login.html
#   2. Request/accept/deploy the free non-commercial SDP 8.0 licence:
#      https://www.qnx.com/getqnx  (accept, then deploy with your email)
#   3. Note the licence key shown in the myQNX License Manager.
#
# Then, in YOUR terminal (never paste secrets into a chat):
#   export QNX_USER='you@example.com'
#   export QNX_PASS='your-myqnx-password'
#   export QNX_LICENSE='XXXX-XXXX-XXXX-XXXX'
#   ./qnx/target/scripts/qnx_docker_sdp_install.sh
#
# The SDP lands in $SDP_DEST (default ~/qnx800-sdp) on the host filesystem,
# mounted read-only by qnx_docker_build.sh afterwards. Nothing licensed is
# committed to the repository; $SDP_DEST is outside the repo by default.
#
# Optional: SDP_PACKAGES="com.qnx.qnx800 com.qnx.qnx800.hosttools" overrides
# the baseline package list installed by the Software Center CLI.
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
QNX_ROOT=$(dirname "$(dirname "$SCRIPT_DIR")")

SDP_DEST="${SDP_DEST:-$HOME/qnx800-sdp}"
CONTAINER_IMAGE="${CONTAINER_IMAGE:-ubuntu:22.04}"
SDP_PACKAGES="${SDP_PACKAGES:-com.qnx.qnx800}"

missing=""
[ -n "${QNX_USER:-}" ] || missing="$missing QNX_USER"
[ -n "${QNX_PASS:-}" ] || missing="$missing QNX_PASS"
[ -n "${QNX_LICENSE:-}" ] || missing="$missing QNX_LICENSE"
if [ -n "$missing" ]; then
    echo "qnx_docker_sdp_install: missing:$missing" >&2
    echo "  Create/accept a free licence first (see header), then export them." >&2
    exit 2
fi
if [ -e "$SDP_DEST/qnxsdp-env.sh" ]; then
    echo "qnx_docker_sdp_install: SDP already present at $SDP_DEST" >&2
    echo "  Run: QNX_SDP=$SDP_DEST $QNX_ROOT/target/scripts/qnx_docker_build.sh" >&2
    exit 0
fi

mkdir -p "$SDP_DEST"
echo "qnx_docker_sdp_install: installing SDP 8.0 into $SDP_DEST (container: $CONTAINER_IMAGE) ..."
echo "  This downloads several GB and can take a while on a busy machine."

# Credentials travel only via the container environment; they are not echoed.
docker run --rm -i --platform linux/amd64 \
    -e QNX_USER -e QNX_PASS -e QNX_LICENSE -e SDP_PACKAGES \
    -v "$SDP_DEST:/opt/qnx800" \
    "$CONTAINER_IMAGE" bash -euo pipefail -c '
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -qq
        apt-get install -y -qq curl ca-certificates file sudo > /dev/null

        # 1. Log in to myQNX to obtain the download cookie (official recipe).
        mkdir -p ~/.qnx
        curl -s --cookie-jar ~/.qnx/myqnxcookies.auth \
            --form "userlogin=$QNX_USER" --form "password=$QNX_PASS" \
            -X POST https://www.qnx.com/account/login.html > /tmp/login_response.html
        if ! grep -qiE "logout|myqnx" /tmp/login_response.html; then
            echo "qnx_docker_sdp_install: myQNX login failed; check QNX_USER/QNX_PASS" >&2
            exit 3
        fi

        # 2. Download and silently install the QNX Software Center CLI.
        curl -s -L --cookie ~/.qnx/myqnxcookies.auth \
            "https://www.qnx.com/download/download/79441/qnx-setup-2.0.4-202501021438-linux.run" \
            -o ~/qnx-setup.run
        chmod +x ~/qnx-setup.run
        ~/qnx-setup.run force-override disable-auto-start agree-to-license-terms ~/qnx

        # 3. Register the deployed licence and clean-install the SDP baseline.
        ~/qnx/qnxsoftwarecenter/qnxsoftwarecenter_clt \
            -myqnx.user "$QNX_USER" -myqnx.password "$QNX_PASS" \
            -addLicenseKey "$QNX_LICENSE"
        for pkg in $SDP_PACKAGES; do
            ~/qnx/qnxsoftwarecenter/qnxsoftwarecenter_clt \
                -myqnx.user "$QNX_USER" -myqnx.password "$QNX_PASS" \
                -cleanInstall -mirrorBaseline qnx800 \
                -installBaseline "$pkg" -destination /opt/qnx800
        done
        test -e /opt/qnx800/qnxsdp-env.sh
        echo "qnx_docker_sdp_install: SDP installed."
    '

echo "qnx_docker_sdp_install: done. Build with:"
echo "  QNX_SDP=$SDP_DEST $QNX_ROOT/target/scripts/qnx_docker_build.sh"
