#!/usr/bin/env python3
"""Run the whole RIFT-QNX host test suite.

    python3 qnx/tests/run_all.py

Everything here runs on any host with Python 3.10+: no QNX SDP, no QEMU, no
third-party packages. The tests that need a live QNX target are exercised by
`rift-qnx ci` on a QNX SDP 8.0 development host.
"""
from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
QNX_ROOT = os.path.abspath(os.path.join(HERE, ".."))
REPO_ROOT = os.path.abspath(os.path.join(QNX_ROOT, ".."))

SUITES = [
    ("trace parser", os.path.join(HERE, "test_trace_parser.py")),
    ("receive-reserve contract", os.path.join(HERE, "test_receive_reserve.py")),
    ("CLI contract", os.path.join(HERE, "test_cli.py")),
    ("capture pipeline", os.path.join(HERE, "test_pipeline.py")),
    ("QEMU replay transport", os.path.join(HERE, "test_qemu_replay.py")),
]


def main() -> int:
    failed = []
    for name, path in SUITES:
        if not os.path.exists(path):
            continue
        proc = subprocess.run([sys.executable, path], capture_output=True, text=True)
        status = "PASS" if proc.returncode == 0 else "FAIL"
        print("[%s] %-28s %s" % (status, name, os.path.basename(path)))
        out = (proc.stdout or "").strip().splitlines()
        if out:
            print("       %s" % out[-1])
        if proc.returncode != 0:
            failed.append(name)
            if proc.stderr:
                print(proc.stderr.strip()[-2000:])

    # The original RIFT simulator must stay untouched and keep passing.
    original = os.path.join(REPO_ROOT, "test_rift.py")
    if os.path.exists(original):
        proc = subprocess.run(
            [sys.executable, original], capture_output=True, text=True,
            cwd=REPO_ROOT,
        )
        status = "PASS" if proc.returncode == 0 else "FAIL"
        print("[%s] %-28s %s" % (status, "original RIFT suite", "test_rift.py"))
        if proc.returncode != 0:
            failed.append("original RIFT suite")

    # The demo is part of the acceptance criteria: it must run end to end.
    demo = os.path.join(QNX_ROOT, "docs", "demo.py")
    if os.path.exists(demo):
        proc = subprocess.run([sys.executable, demo], capture_output=True, text=True)
        status = "PASS" if proc.returncode == 0 else "FAIL"
        print("[%s] %-28s %s" % (status, "hero demo", "qnx/docs/demo.py"))
        if proc.returncode != 0:
            failed.append("hero demo")
            if proc.stderr:
                print(proc.stderr.strip()[-2000:])

    print()
    if failed:
        print("FAILED: %s" % ", ".join(failed))
        return 1
    print("All RIFT-QNX host suites passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
