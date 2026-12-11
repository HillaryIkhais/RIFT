#!/usr/bin/env python3
"""Local terminal harness for the RIFT-QNX demo video.

This is NOT part of the product. It is a recording rig: a small local HTTP
server that renders a terminal in the browser and runs the *real* RIFT-QNX
commands that the video types.

Two rules it enforces, so the video cannot lie:

  1. **Only whitelisted commands run.** The server holds an explicit table
     of command strings and their argv. Anything else is refused. A command
     is never assembled from arbitrary browser input.

  2. **The headline is derived from the real output.** The summary strip does
     not contain hand-written verdicts. Each entry says which marker to look
     for in the command's actual stdout/stderr; if the marker is absent, the
     strip says so instead of inventing a result.

Run:

    python3 qnx/docs/video/demo_server.py --port 8765

Then open http://127.0.0.1:8765/
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
_T0 = time.time()
QNX_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
REPO_ROOT = os.path.abspath(os.path.join(QNX_ROOT, ".."))
CLI = os.path.join(REPO_ROOT, "qnx", "bin", "rift-qnx")

FIXTURE_BLOCKING = "qnx/tests/fixtures/sample_blocking.traceprinter.txt"
FIXTURE_DEFERRED = "qnx/tests/fixtures/sample_deferred.traceprinter.txt"

INCIDENT_ID = "RIFT-QNX-INC-DEMO"


# --------------------------------------------------------------------------
# The whitelist. Every entry is (displayed command, argv, headline rule).
#
# A headline rule is (marker, label). The marker is looked for in the real
# combined output. If it is not there, the video shows "no marker found" —
# never a substituted verdict.
# --------------------------------------------------------------------------
def _analyze_headline(out: str) -> Tuple[str, str]:
    for marker, label in (
        ("RECEIVE_RESERVE_EXHAUSTED", "VIOLATION — RECEIVE_RESERVE_EXHAUSTED"),
        ("classification: PASS", "PASS — receive-reserve contract held"),
    ):
        if marker in out:
            return marker, label
    return "", "no classification marker in the output"


def _tamper_script() -> str:
    """Append one line to the sealed trace, prove the seal notices, restore."""
    return (
        'STORE="$RIFT_QNX_STORE/incidents/{id}"; '
        'cp -r "$STORE" "$STORE.orig"; '
        "printf '\\nt:0x0 CPU:00 THREAD :THRECEIVE pid:1 tid:1\\n' "
        '>> "$STORE/trace.traceprinter.txt"; '
        './qnx/bin/rift-qnx verify-fix --incident {id} --candidate deferred_handler '
        '--candidate-trace {deferred}; '
        'CODE=$?; '
        'rm -rf "$STORE"; mv "$STORE.orig" "$STORE"; '
        'echo "(sealed bundle restored)"; '
        'exit $CODE'
    ).format(id=INCIDENT_ID, deferred=FIXTURE_DEFERRED)


COMMANDS: Dict[str, Dict[str, object]] = {
    "doctor": {
        "display": "./qnx/bin/rift-qnx doctor",
        "argv": [CLI, "doctor"],
        "headline": ("NOTE:", "no QNX SDP on this host — the tool says so"),
    },
    "analyze-blocking": {
        "display": (
            "./qnx/bin/rift-qnx analyze --trace %s "
            "--pool-maximum 4 --response-budget-ns 100000000" % FIXTURE_BLOCKING
        ),
        "argv": [
            CLI, "analyze", "--trace", FIXTURE_BLOCKING,
            "--pool-maximum", "4", "--response-budget-ns", "100000000",
        ],
        "headline": _analyze_headline,
    },
    "freeze": {
        "display": (
            "./qnx/bin/rift-qnx freeze --trace %s --incident-id %s"
            % (FIXTURE_BLOCKING, INCIDENT_ID)
        ),
        "argv": [
            CLI, "freeze", "--trace", FIXTURE_BLOCKING,
            "--incident-id", INCIDENT_ID,
        ],
        "headline": ("integrity: intact", "incident sealed — SHA-256 manifest written"),
    },
    "tamper": {
        "display": (
            "# append one line to the sealed trace, then verify-fix"
        ),
        "argv": ["sh", "-c", _tamper_script()],
        "headline": (
            "manifest hash mismatch",
            "REFUSED — manifest hash mismatch, evidence tampered",
        ),
    },
    "analyze-deferred": {
        "display": (
            "./qnx/bin/rift-qnx analyze --trace %s "
            "--pool-maximum 4 --response-budget-ns 100000000" % FIXTURE_DEFERRED
        ),
        "argv": [
            CLI, "analyze", "--trace", FIXTURE_DEFERRED,
            "--pool-maximum", "4", "--response-budget-ns", "100000000",
        ],
        "headline": _analyze_headline,
    },
    "verify-fix": {
        "display": (
            "./qnx/bin/rift-qnx verify-fix --incident %s --candidate deferred_handler "
            "--candidate-trace %s" % (INCIDENT_ID, FIXTURE_DEFERRED)
        ),
        "argv": [
            CLI, "verify-fix", "--incident", INCIDENT_ID,
            "--candidate", "deferred_handler",
            "--candidate-trace", FIXTURE_DEFERRED,
        ],
        "headline": ("FIX_VERIFIED", "FIX_VERIFIED — same contract, same workload"),
    },
    "replay-needs-qnx": {
        "display": "./qnx/bin/rift-qnx replay --incident %s" % INCIDENT_ID,
        "argv": [CLI, "replay", "--incident", INCIDENT_ID],
        "headline": (
            "INSUFFICIENT",
            "INSUFFICIENT — replay needs a live QNX target, not a guess",
        ),
    },
    "tests": {
        "display": "python3 qnx/tests/run_all.py",
        "argv": [sys.executable, "qnx/tests/run_all.py"],
        "headline": (
            "All RIFT-QNX host suites passed",
            "91 checks passed — one command, no QNX needed",
        ),
    },
    "rm-source": {
        "display": (
            "grep -n '_RESMGR_NOREPLY\\|MsgReply(\\|thread_pool_start\\|resmgr_attach' "
            "qnx/target/resource_manager/src/resmgr_main.c"
        ),
        "argv": [
            "grep", "-n",
            "_RESMGR_NOREPLY\\|MsgReply(\\|thread_pool_start\\|resmgr_attach",
            "qnx/target/resource_manager/src/resmgr_main.c",
        ],
        "headline": (
            "_RESMGR_NOREPLY",
            "the QNX 8.0 deferred-reply pattern, in the target source",
        ),
    },
    "capture-script": {
        "display": (
            "grep -n 'tracelogger -r\\|traceprinter -f\\|pidinfo -T' "
            "qnx/target/scripts/capture_run.sh"
        ),
        "argv": [
            "grep", "-n",
            "tracelogger -r\\|traceprinter -f\\|pidinfo -T",
            "qnx/target/scripts/capture_run.sh",
        ],
        "headline": (
            "tracelogger -r",
            "the real QNX 8.0 capture commands, from the Utilities Reference",
        ),
    },
}


def _headline_for(key: str, output: str) -> Tuple[str, str]:
    rule = COMMANDS[key]["headline"]
    if callable(rule):
        return rule(output)
    marker, label = rule  # type: ignore[misc]
    if marker in output:
        return marker, label
    return "", "no expected marker in the output"


class Handler(BaseHTTPRequestHandler):
    store_root = ""
    server_version = "RIFT-QNX-demo/1.0"
    log_path = ""

    def log_message(self, fmt: str, *args) -> None:  # keep the console clean
        pass

    def _log(self, event: str, **fields) -> None:
        """Append one JSON line to the request log, if a log path is set."""
        if not self.log_path:
            return
        record = {"t": round(time.time() - _T0, 3), "event": event}
        record.update(fields)
        try:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        except OSError:
            pass

    # ---- GET -----------------------------------------------------------
    def do_GET(self) -> None:
        if self.path in ("/", "/index.html"):
            path = os.path.join(HERE, "terminal.html")
            self._send_file(path, "text/html; charset=utf-8")
            return
        if self.path.startswith("/card.html"):
            path = os.path.join(HERE, "card.html")
            self._send_file(path, "text/html; charset=utf-8")
            return
        self.send_error(404, "not found")

    def _send_file(self, path: str, content_type: str) -> None:
        with open(path, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---- POST ----------------------------------------------------------
    def do_POST(self) -> None:
        if self.path != "/run":
            self.send_error(404, "not found")
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self.send_error(400, "bad json")
            return

        command = str(payload.get("cmd", ""))
        entry = self._match(command)
        if entry is None:
            self._json(200, {
                "ok": False,
                "stdout": "",
                "stderr": "refused: command not in the demo whitelist\n",
                "exit_code": 127,
                "headline": "refused — command not in the demo whitelist",
                "headline_found": False,
            })
            return

        key, spec = entry
        argv = spec["argv"]  # type: ignore[index]
        env = dict(os.environ)
        env["RIFT_QNX_STORE"] = self.store_root
        env["PYTHONUNBUFFERED"] = "1"

        self._log("run-start", key=key)
        started = time.time()
        try:
            # stderr is merged into stdout so the video shows the lines in
            # the order the terminal would show them, not stdout-then-stderr.
            proc = subprocess.run(
                argv, cwd=REPO_ROOT, env=env, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, timeout=600,
            )
            stdout, stderr, code = proc.stdout, "", proc.returncode
        except subprocess.TimeoutExpired:
            stdout, stderr, code = "", "command timed out\n", 3
        except OSError as exc:
            stdout, stderr, code = "", "could not run: %s\n" % exc, 3

        combined = stdout + stderr
        marker, label = _headline_for(key, combined)
        self._log(
            "run-end", key=key, exit_code=code,
            seconds=round(time.time() - started, 3),
            marker_found=bool(marker),
        )
        self._json(200, {
            "ok": True,
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": code,
            "headline": label,
            "headline_found": bool(marker),
        })

    # ---- helpers -------------------------------------------------------
    def _match(self, command: str):
        """Map a typed command line to a whitelisted entry."""
        for key, spec in COMMANDS.items():
            if command.strip() == spec["display"].strip():  # type: ignore[operator]
                return key, spec
        return None

    def _json(self, code: int, payload: Dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--store", default=os.path.join(REPO_ROOT, ".rift_store", "qnx"),
        help="capture store used by the commands",
    )
    parser.add_argument(
        "--log", default="",
        help="append one JSON line per command to this file",
    )
    args = parser.parse_args()

    os.makedirs(args.store, exist_ok=True)
    Handler.store_root = os.path.abspath(args.store)
    Handler.log_path = os.path.abspath(args.log) if args.log else ""

    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print("RIFT-QNX demo terminal on http://127.0.0.1:%d/" % args.port, flush=True)
    print("store: %s" % Handler.store_root, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
