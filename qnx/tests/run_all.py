#!/usr/bin/env python3
"""Run the whole RIFT-QNX host test suite.

    python3 qnx/tests/run_all.py

Everything here runs on any host with Python 3.10+: no QNX SDP, no QEMU, no
third-party packages. The tests that need a live QNX target are exercised by
`rift-qnx ci` on a QNX SDP 8.0 development host.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
QNX_ROOT = os.path.abspath(os.path.join(HERE, ".."))
REPO_ROOT = os.path.abspath(os.path.join(QNX_ROOT, ".."))

SUITES = [
    ("trace parser", os.path.join(HERE, "test_trace_parser.py")),
    ("receive-reserve contract", os.path.join(HERE, "test_receive_reserve.py")),
    ("CLI contract", os.path.join(HERE, "test_cli.py")),
    ("capture pipeline", os.path.join(HERE, "test_pipeline.py")),
    ("QEMU replay transport", os.path.join(HERE, "test_qemu_replay.py")),
    ("QNX target contract", os.path.join(HERE, "test_target_contract.py")),
]

# Each Python suite prints "<name>: N/N pass"; the C suite prints
# "N checks, M failures". The totals below are parsed from that output, so
# the documented test count can never drift away from what actually runs.
_COUNT_RE = re.compile(r"(\d+)\s*/\s*(\d+)\s+pass")
_CHECKS_RE = re.compile(r"^(\d+)\s+checks,\s+(\d+)\s+failures", re.MULTILINE)


def run_c_suite() -> tuple[bool, int]:
    """Compile and run the deferred-reply queue concurrency test.

    The pending-request queue is plain POSIX, so it can be compiled and
    exercised with real threads on any host with a C compiler -- including
    inside the x86-64 container used to cross-compile the QNX target.

    Returns ``(ok, number_of_checks)``.
    """
    source = os.path.join(HERE, "test_request_queue.c")
    queue = os.path.join(QNX_ROOT, "target", "resource_manager", "src", "request_queue.c")
    include = os.path.join(QNX_ROOT, "target", "resource_manager", "include")
    if not (os.path.exists(source) and os.path.exists(queue)):
        return True, 0

    compiler = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not compiler:
        print("[SKIP] request queue concurrency   no C compiler on PATH")
        return True, 0

    tmpdir = tempfile.mkdtemp(prefix="rift-qnx-c-")
    binary = os.path.join(tmpdir, "test_request_queue")
    compile_cmd = [
        compiler, "-O2", "-Wall", "-Wextra", "-o", binary,
        "-I", include, source, queue, "-lpthread",
    ]
    try:
        build = subprocess.run(compile_cmd, capture_output=True, text=True)
        if build.returncode != 0:
            print("[FAIL] request queue concurrency   compilation failed")
            print(build.stderr.strip()[-2000:])
            return False, 0
        run = subprocess.run([binary], capture_output=True, text=True)
        status = "PASS" if run.returncode == 0 else "FAIL"
        print("[%s] request queue concurrency   test_request_queue.c" % status)
        out = (run.stdout or "").strip().splitlines()
        if out:
            print("       %s" % out[-1])
        match = _CHECKS_RE.search(run.stdout or "")
        checks = int(match.group(1)) if match else 0
        if run.returncode != 0:
            print(run.stdout.strip()[-2000:])
            return False, checks
        return True, checks
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def main() -> int:
    failed = []
    python_checks = 0
    for name, path in SUITES:
        if not os.path.exists(path):
            continue
        proc = subprocess.run([sys.executable, path], capture_output=True, text=True)
        status = "PASS" if proc.returncode == 0 else "FAIL"
        print("[%s] %-28s %s" % (status, name, os.path.basename(path)))
        out = (proc.stdout or "").strip().splitlines()
        if out:
            print("       %s" % out[-1])
        match = _COUNT_RE.search(proc.stdout or "")
        if match:
            python_checks += int(match.group(2))
        if proc.returncode != 0:
            failed.append(name)
            if proc.stderr:
                print(proc.stderr.strip()[-2000:])

    c_ok, c_checks = run_c_suite()
    if not c_ok:
        failed.append("request queue concurrency")
    total_checks = python_checks + c_checks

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
    print(
        "All RIFT-QNX host suites passed: "
        "%d checks (%d Python tests + %d C concurrency checks), "
        "plus the original RIFT suite and the hero demo."
        % (total_checks, python_checks, c_checks)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
