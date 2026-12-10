"""RIFT-QNX host CLI.

Usage:
  rift-qnx doctor
  rift-qnx build [--mode blocking|deferred]
  rift-qnx run --scenario <yaml> [--transport qnxrun|ssh] [--target-host H]
  rift-qnx analyze [--trace <file> | --run <run_id> | --latest]
  rift-qnx freeze  [--trace <file> | --run <run_id> | --latest] [--incident-id ID]
  rift-qnx replay --incident <id> [--scenario <yaml>]
  rift-qnx verify-fix --incident <id> --candidate <name> [--candidate-trace <file>]
  rift-qnx ci --scenario <yaml> [--candidate <name>]

Exit codes (the contract the CI gate relies on):
  0  the contract held / the fix was verified
  1  a violation was verified
  2  the evidence was insufficient to decide
  3  the tool or the environment failed (invalid invocation included)

Every command performs real work. A command that cannot obtain evidence
never reports success: it reports the reason and exits non-zero.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_HOST_ROOT = os.path.dirname(_HERE)
if _HOST_ROOT not in sys.path:
    sys.path.insert(0, _HOST_ROOT)

REPO_ROOT = os.path.abspath(os.path.join(_HOST_ROOT, "..", ".."))

from rift_qnx.capture import pipeline as P  # noqa: E402
from rift_qnx.capture.pipeline import (  # noqa: E402
    EvidenceIntegrityError, PipelineError,
)
from rift_qnx.capture.qemu_runner import QemuRunner  # noqa: E402
from rift_qnx.capture.scenario import ScenarioError, load_scenario  # noqa: E402
from rift_qnx.capture.trace_capture import (  # noqa: E402
    CaptureEnvironmentError, CaptureStore, QnxTargetRunner,
    QnxrunTransport, SshTransport,
)

EXIT_PASS = P.EXIT_PASS
EXIT_VIOLATION = P.EXIT_VIOLATION
EXIT_INSUFFICIENT = P.EXIT_INSUFFICIENT
EXIT_ENVIRONMENT = P.EXIT_ENVIRONMENT


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rift-qnx", description="RIFT-QNX host tool")
    # argparse exits with 2 on a usage error; 2 is reserved for "insufficient
    # evidence" in this tool, so usage errors become environment failures.
    p.error = _usage_error
    sub = p.add_subparsers(dest="command")

    sub.add_parser("doctor", help="Check the host and QNX environment")

    b = sub.add_parser("build", help="Build the QNX test target")
    b.add_argument("--mode", choices=["blocking", "deferred"], default="blocking")

    r = sub.add_parser("run", help="Execute a scenario on a QNX target and capture the trace")
    r.add_argument("--scenario", required=True)
    _add_transport_options(r)
    r.add_argument("--timeout", type=int, default=600)
    r.add_argument("--json", action="store_true")

    a = sub.add_parser("analyze", help="Evaluate the receive-reserve contract over a trace")
    _add_trace_source(a)
    _add_identity_options(a)
    a.add_argument("--pool-maximum", type=int, default=None)
    a.add_argument("--budget-us", type=int, default=50_000,
                   help="diagnostic budget in microseconds (default 50000 = 50 ms)")
    a.add_argument("--response-budget-ns", type=int, default=None)
    a.add_argument("--json", action="store_true")

    f = sub.add_parser("freeze", help="Freeze the analyzed evidence into a sealed incident")
    _add_trace_source(f)
    f.add_argument("--incident-id", default=None)
    f.add_argument("--rm-process-name", default="rift_resmgr")
    f.add_argument("--json", action="store_true")

    rep = sub.add_parser("replay", help="Re-execute the frozen workload on the target")
    rep.add_argument("--incident", required=True)
    rep.add_argument("--scenario", default=None)
    _add_transport_options(rep)
    rep.add_argument("--timeout", type=int, default=600)
    rep.add_argument("--json", action="store_true")

    vf = sub.add_parser("verify-fix", help="Verify a candidate correction")
    vf.add_argument("--incident", required=True)
    vf.add_argument("--candidate", required=True)
    vf.add_argument("--candidate-trace", default=None,
                    help="traceprinter output of the corrected build")
    vf.add_argument("--scenario", default=None)
    _add_transport_options(vf)
    vf.add_argument("--timeout", type=int, default=600)
    vf.add_argument("--json", action="store_true")

    ci = sub.add_parser("ci", help="Run the full loop and emit CI artifacts")
    ci.add_argument("--scenario", required=True)
    ci.add_argument("--candidate", default="deferred_handler")
    _add_transport_options(ci)
    ci.add_argument("--timeout", type=int, default=600)
    ci.add_argument("--json", action="store_true")

    return p


def _usage_error(message: str):
    sys.stderr.write("rift-qnx: %s\n" % message)
    raise SystemExit(EXIT_ENVIRONMENT)


def _add_trace_source(p: argparse.ArgumentParser) -> None:
    p.add_argument("--trace", default=None, help="traceprinter output file")
    p.add_argument("--run", dest="run_id", default=None, help="capture run id")
    p.add_argument("--latest", action="store_true", help="use the most recent capture run")


def _add_identity_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--rm-process-name", default="rift_resmgr")
    p.add_argument("--target-pid", type=int, default=None)
    p.add_argument("--worker-tid", type=int, action="append", default=None)
    p.add_argument("--client-pid", type=int, action="append", default=None)
    p.add_argument("--client-tid", type=int, action="append", default=None)


def _add_transport_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--transport", choices=["qnxrun", "ssh", "qemu"], default="qnxrun")
    p.add_argument("--target-host", default="")
    p.add_argument("--target-name", default="ntox86_64")
    p.add_argument("--qnx-image", default=os.environ.get("RIFT_QNX_IMAGE", ""),
                   help="QNX 8.0 x86_64 image for the qemu transport")
    p.add_argument("--ssh-port", type=int, default=2222,
                   help="host port forwarded to the guest's sshd (qemu transport)")
    p.add_argument("--rm-bin", default=os.path.join(REPO_ROOT, "qnx/target/resource_manager/rift_resmgr"))
    p.add_argument("--workload-bin", default=os.path.join(REPO_ROOT, "qnx/target/clients/workload_controller"))
    p.add_argument("--client-bin", default=os.path.join(REPO_ROOT, "qnx/target/clients/load_client"))


def _store() -> CaptureStore:
    return CaptureStore()


def _make_runner(args) -> QnxTargetRunner:
    transport = getattr(args, "transport", "qnxrun")
    if transport == "ssh":
        transport_impl = SshTransport(host=args.target_host)
    elif transport == "qemu":
        return QemuRunner(
            store=_store(),
            qnx_image=getattr(args, "qnx_image", ""),
            rm_binary=args.rm_bin,
            workload_binary=args.workload_bin,
            client_binary=args.client_bin,
            ssh_port=getattr(args, "ssh_port", 2222),
        )
    else:
        transport_impl = QnxrunTransport(target_name=args.target_name)
    return QnxTargetRunner(
        transport=transport_impl,
        store=_store(),
        rm_binary=args.rm_bin,
        workload_binary=args.workload_bin,
        client_binary=args.client_bin,
    )


def _resolve_trace(args) -> str:
    """Locate the trace to work on. Raises PipelineError when absent."""
    store = _store()
    if getattr(args, "trace", None):
        if not os.path.exists(args.trace):
            raise PipelineError(f"trace file not found: {args.trace}")
        return args.trace
    if getattr(args, "run_id", None):
        path = os.path.join(store.run_dir(args.run_id), "trace.traceprinter.txt")
        if not os.path.exists(path):
            raise PipelineError(
                f"run {args.run_id} has no normalized trace "
                f"(expected {path})"
            )
        return path
    if getattr(args, "latest", False):
        run_id = store.latest_run()
        if not run_id:
            raise PipelineError("no capture runs in the store — run `rift-qnx run` first")
        path = os.path.join(store.run_dir(run_id), "trace.traceprinter.txt")
        if not os.path.exists(path):
            raise PipelineError(f"run {run_id} has no normalized trace")
        return path
    raise PipelineError(
        "no trace selected: pass --trace <file>, --run <run_id> or --latest"
    )


def _emit(args, payload: dict, lines: list) -> None:
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2, default=str))
    else:
        for line in lines:
            print(line)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def cmd_doctor(args) -> int:
    store = _store()
    tools = {
        "qcc (QNX compiler)": shutil.which("qcc"),
        "qnxrun (QNX remote execution)": shutil.which("qnxrun"),
        "traceprinter (QNX trace reader)": shutil.which("traceprinter"),
        "qemu-system-x86_64": shutil.which("qemu-system-x86_64"),
        "make": shutil.which("make"),
        "ssh": shutil.which("ssh"),
    }
    payload = {
        "python": sys.version.split()[0],
        "store": store.root,
        "tools": {k: (v or "not on PATH") for k, v in tools.items()},
        "host_analysis": "available",
        "qnx_target": "available" if tools["qnxrun (QNX remote execution)"] else "unavailable",
    }
    lines = ["rift-qnx doctor"]
    lines.append("  Python: %s" % payload["python"])
    lines.append("  Store: %s" % store.root)
    for name, path in payload["tools"].items():
        lines.append("  %-34s %s" % (name + ":", path))
    lines.append("  Host analysis (parse/detect/verify): available")
    if not tools["qnxrun (QNX remote execution)"]:
        lines.append(
            "  NOTE: capture/run/replay/verify-fix need a QNX SDP 8.0 "
            "development host or an ssh-reachable QNX target."
        )
    _emit(args, payload, lines)
    return EXIT_PASS


def cmd_build(args) -> int:
    payload = {"mode": args.mode, "built": [], "errors": []}
    lines = ["rift-qnx build --mode %s" % args.mode]
    if not shutil.which("qcc"):
        message = (
            "qcc not found on PATH — building the QNX target requires a "
            "QNX SDP 8.0 development host (x86_64 Linux/Windows)"
        )
        payload["errors"].append(message)
        lines.append("  ERROR: %s" % message)
        _emit(args, payload, lines)
        return EXIT_ENVIRONMENT

    targets = [
        ("qnx/target/resource_manager", "block" if args.mode == "blocking" else "defer"),
        ("qnx/target/clients", "all"),
    ]
    rc = EXIT_PASS
    for rel, target in targets:
        directory = os.path.join(REPO_ROOT, rel)
        cmd = ["make", "-C", directory, target]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True)
        except FileNotFoundError:
            message = "make not found on PATH"
            payload["errors"].append(message)
            lines.append("  ERROR: %s" % message)
            rc = EXIT_ENVIRONMENT
            continue
        if proc.returncode != 0:
            message = "%s failed: %s" % (" ".join(cmd), proc.stderr.strip()[:300])
            payload["errors"].append(message)
            lines.append("  ERROR: %s" % message)
            rc = EXIT_ENVIRONMENT
        else:
            payload["built"].append(directory)
            lines.append("  built %s (%s)" % (rel, target))
    _emit(args, payload, lines)
    return rc


def cmd_run(args) -> int:
    try:
        scenario = load_scenario(args.scenario)
    except ScenarioError as exc:
        print("rift-qnx run: %s" % exc, file=sys.stderr)
        return EXIT_ENVIRONMENT

    runner = _make_runner(args)
    try:
        capture = runner.capture_scenario(
            scenario, timeout_s=args.timeout
        )
    except CaptureEnvironmentError as exc:
        payload = {"ok": False, "error": str(exc)}
        _emit(args, payload, ["rift-qnx run: environment failure: %s" % exc])
        return EXIT_ENVIRONMENT

    payload = capture.to_dict()
    lines = [
        "rift-qnx run --scenario %s" % args.scenario,
        "  run id: %s" % capture.run_id,
        "  store:  %s" % capture.run_dir,
    ]
    if capture.ok:
        lines.append("  trace:  %s" % capture.trace_text_path)
        if capture.trace_kev_path:
            lines.append("  raw:    %s" % capture.trace_kev_path)
        if capture.measurements_path:
            lines.append("  client measurements: %s" % capture.measurements_path)
    else:
        lines.append("  ERROR: %s" % (capture.error or "capture failed"))
    _emit(args, payload, lines)
    return EXIT_PASS if capture.ok else EXIT_ENVIRONMENT


def cmd_analyze(args) -> int:
    try:
        trace_path = _resolve_trace(args)
    except PipelineError as exc:
        print("rift-qnx analyze: %s" % exc, file=sys.stderr)
        return EXIT_ENVIRONMENT

    try:
        report = P.analyze_file(
            trace_path,
            rm_process_name=args.rm_process_name,
            target_pid=args.target_pid,
            worker_tids=args.worker_tid,
            client_pids=args.client_pid,
            client_tids=args.client_tid,
            pool_maximum=args.pool_maximum,
            diagnostic_budget_us=args.budget_us,
            response_budget_ns=args.response_budget_ns,
        )
    except PipelineError as exc:
        print("rift-qnx analyze: %s" % exc, file=sys.stderr)
        return EXIT_ENVIRONMENT

    payload = report.to_dict()
    lines = [
        "rift-qnx analyze %s" % trace_path,
        "  identity: target_pid=%s workers=%s clients=%s (source: %s)" % (
            report.identity.target_pid,
            report.identity.worker_tids,
            report.identity.client_tids,
            report.identity.source,
        ),
        "  classification: %s" % report.result.classification,
        "  min receive reserve during load: %s" % report.result.min_reserve,
    ]
    for violation in report.result.violations:
        lines.append("  VIOLATION %s: %s" % (
            violation.classification, violation.description))
    if report.result.insufficient:
        lines.append("  INSUFFICIENT: %s" % report.result.insufficient_reason)
    for note in report.identity.notes:
        lines.append("  note: %s" % note)
    lines.append("  exit code: %d" % report.exit_code)
    _emit(args, payload, lines)
    return report.exit_code


def cmd_freeze(args) -> int:
    store = _store()
    try:
        trace_path = _resolve_trace(args)
    except PipelineError as exc:
        print("rift-qnx freeze: %s" % exc, file=sys.stderr)
        return EXIT_ENVIRONMENT

    try:
        report = P.analyze_file(trace_path, rm_process_name=args.rm_process_name)
    except PipelineError as exc:
        print("rift-qnx freeze: %s" % exc, file=sys.stderr)
        return EXIT_ENVIRONMENT

    scenario = None
    raw_trace = None
    run_id = getattr(args, "run_id", None)
    if not run_id and getattr(args, "latest", False):
        run_id = store.latest_run()
    if run_id:
        run_dir = store.run_dir(run_id)
        raw_trace = os.path.join(run_dir, "trace.kev")
        if not os.path.exists(raw_trace):
            raw_trace = None
        try:
            run_meta = store.read_run(run_id)
            scenario = run_meta.get("scenario")
        except (FileNotFoundError, OSError):
            scenario = None

    bundle = P.freeze_capture(
        store, trace_path, report,
        incident_id=args.incident_id,
        raw_trace_path=raw_trace,
        scenario=scenario,
    )
    payload = {
        "incident_id": bundle.incident_id,
        "bundle_dir": bundle.bundle_dir,
        "manifest_hash": bundle.manifest_hash,
        "classification": report.result.classification,
        "integrity": bundle.verify_integrity(),
    }
    lines = [
        "rift-qnx freeze",
        "  incident:   %s" % bundle.incident_id,
        "  bundle:     %s" % bundle.bundle_dir,
        "  manifest hash: %s" % bundle.manifest_hash,
        "  integrity: %s" % ("intact" if not payload["integrity"] else payload["integrity"]),
    ]
    _emit(args, payload, lines)
    return EXIT_PASS if not payload["integrity"] else EXIT_ENVIRONMENT


def cmd_replay(args) -> int:
    store = _store()
    scenario = None
    if args.scenario:
        try:
            scenario = load_scenario(args.scenario)
        except ScenarioError as exc:
            print("rift-qnx replay: %s" % exc, file=sys.stderr)
            return EXIT_ENVIRONMENT
    runner = _make_runner(args)
    try:
        report = P.replay_incident(
            store, args.incident, runner=runner, scenario=scenario,
            timeout_s=args.timeout,
        )
    except EvidenceIntegrityError as exc:
        print("rift-qnx replay: %s" % exc, file=sys.stderr)
        return EXIT_ENVIRONMENT
    except PipelineError as exc:
        print("rift-qnx replay: %s" % exc, file=sys.stderr)
        return EXIT_ENVIRONMENT

    payload = report.to_dict()
    lines = [
        "rift-qnx replay --incident %s" % args.incident,
        "  frozen classification: %s" % report.frozen_classification,
        "  replay classification:  %s" % (report.replay_classification or "—"),
        "  verdict: %s" % report.verdict,
        "  detail: %s" % report.detail,
        "  exit code: %d" % report.exit_code,
    ]
    _emit(args, payload, lines)
    return report.exit_code


def cmd_verify_fix(args) -> int:
    store = _store()
    scenario = None
    if args.scenario:
        try:
            scenario = load_scenario(args.scenario)
        except ScenarioError as exc:
            print("rift-qnx verify-fix: %s" % exc, file=sys.stderr)
            return EXIT_ENVIRONMENT
    runner = _make_runner(args)
    try:
        report = P.verify_fix(
            store, args.incident, args.candidate,
            candidate_trace_path=args.candidate_trace,
            runner=runner, scenario=scenario, timeout_s=args.timeout,
        )
    except EvidenceIntegrityError as exc:
        print("rift-qnx verify-fix: %s" % exc, file=sys.stderr)
        return EXIT_ENVIRONMENT
    except PipelineError as exc:
        print("rift-qnx verify-fix: %s" % exc, file=sys.stderr)
        return EXIT_ENVIRONMENT

    payload = report.to_dict()
    lines = [
        "rift-qnx verify-fix --incident %s --candidate %s" % (
            args.incident, args.candidate),
        "  baseline classification: %s" % report.baseline_classification,
        "  candidate classification: %s" % (report.candidate_classification or "—"),
        "  candidate evidence: %s" % (report.candidate_source or "—"),
        "  verdict: %s" % report.verdict,
        "  detail: %s" % report.detail,
        "  exit code: %d" % report.exit_code,
    ]
    _emit(args, payload, lines)
    return report.exit_code


def cmd_ci(args) -> int:
    store = _store()
    runner = _make_runner(args)
    try:
        report = P.run_ci(
            store, args.scenario, runner=runner,
            candidate_name=args.candidate, timeout_s=args.timeout,
        )
    except PipelineError as exc:
        print("rift-qnx ci: %s" % exc, file=sys.stderr)
        return EXIT_ENVIRONMENT

    payload = report.to_dict()
    lines = ["rift-qnx ci --scenario %s" % args.scenario]
    for stage in report.stages:
        lines.append("  %-12s %s %s" % (
            stage.get("stage", "?"), stage.get("status", "?"),
            stage.get("classification") or stage.get("detail") or "",
        ))
    if report.error:
        lines.append("  ERROR: %s" % report.error)
    lines.append("  verdict: %s" % report.verdict)
    for name, path in report.artifacts.items():
        lines.append("  %-8s %s" % (name + ":", path))
    lines.append("  exit code: %d" % report.exit_code)
    _emit(args, payload, lines)
    return report.exit_code


HANDLERS = {
    "doctor": cmd_doctor,
    "build": cmd_build,
    "run": cmd_run,
    "analyze": cmd_analyze,
    "freeze": cmd_freeze,
    "replay": cmd_replay,
    "verify-fix": cmd_verify_fix,
    "ci": cmd_ci,
}


def main(argv=None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return EXIT_ENVIRONMENT
    return HANDLERS[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
