"""Tests for the RIFT-QNX CLI contract.

The central promise of this tool is that insufficient or tampered evidence
never produces a successful exit code. These tests hold it to that promise:

  0  the contract held / the fix was verified
  1  a violation was verified
  2  the evidence was insufficient to decide
  3  the tool or the environment failed
"""
import io
import json
import os
import shutil
import sys
import tempfile
from contextlib import redirect_stdout, redirect_stderr

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = os.path.join(HERE, "..", "host")
sys.path.insert(0, HOST)

from rift_qnx import cli  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures")
BLOCKING = os.path.join(FIXTURES, "sample_blocking.traceprinter.txt")
DEFERRED = os.path.join(FIXTURES, "sample_deferred.traceprinter.txt")
SCENARIO = os.path.join(HERE, "..", "target", "scenarios", "blocking-handler.yaml")


def _run(*argv):
    """Invoke the CLI, returning (exit_code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:  # argparse-level failures
            code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _with_temp_store(fn):
    tmp = tempfile.mkdtemp(prefix="rift-qnx-test-")
    old = os.environ.get("RIFT_QNX_STORE")
    os.environ["RIFT_QNX_STORE"] = tmp
    try:
        return fn(tmp)
    finally:
        if old is None:
            os.environ.pop("RIFT_QNX_STORE", None)
        else:
            os.environ["RIFT_QNX_STORE"] = old
        shutil.rmtree(tmp, ignore_errors=True)


def test_analyze_detects_the_violation_and_exits_1():
    code, out, _ = _run("analyze", "--trace", BLOCKING,
                        "--pool-maximum", "4",
                        "--response-budget-ns", "100000000")
    assert code == 1, out
    assert "RECEIVE_RESERVE_EXHAUSTED" in out


def test_analyze_passes_on_the_corrected_trace_and_exits_0():
    code, out, _ = _run("analyze", "--trace", DEFERRED,
                        "--pool-maximum", "4",
                        "--response-budget-ns", "200000000")
    assert code == 0, out
    assert "PASS" in out


def test_analyze_of_a_missing_trace_exits_3():
    code, _, err = _run("analyze", "--trace", "/nonexistent/trace.txt")
    assert code == 3
    assert "not found" in err


def test_analyze_without_a_trace_exits_3():
    code, _, err = _run("analyze")
    assert code == 3
    assert "no trace selected" in err


def test_analyze_json_output_is_machine_readable():
    code, out, _ = _run("analyze", "--trace", BLOCKING,
                        "--pool-maximum", "4", "--json")
    assert code == 1
    payload = json.loads(out)
    assert payload["classification"] == "RECEIVE_RESERVE_EXHAUSTED"
    assert payload["exit_code"] == 1
    assert payload["violations"]
    assert payload["identity"]["target_pid"] == 100


def test_run_without_a_qnx_environment_exits_3():
    """No qnxrun here: the command must fail loudly, never report success."""
    code, out, _ = _run("run", "--scenario", SCENARIO)
    assert code == 3, out
    assert "environment failure" in out.lower() or "ERROR" in out


def test_build_without_the_qnx_toolchain_exits_3():
    code, out, _ = _run("build")
    assert code == 3, out
    assert "qcc" in out


def test_freeze_then_verify_fix_end_to_end():
    def body(store_root):
        code, out, _ = _run("freeze", "--trace", BLOCKING,
                            "--incident-id", "RIFT-QNX-TEST-001")
        assert code == 0, out
        bundle = os.path.join(store_root, "incidents", "RIFT-QNX-TEST-001")
        assert os.path.exists(os.path.join(bundle, "seal.json"))
        assert os.path.exists(os.path.join(bundle, "manifest.json"))
        assert os.path.exists(os.path.join(bundle, "diagnosis.json"))

        code, out, _ = _run("verify-fix", "--incident", "RIFT-QNX-TEST-001",
                            "--candidate", "deferred_handler",
                            "--candidate-trace", DEFERRED)
        assert code == 0, out
        assert "FIX_VERIFIED" in out
        return bundle
    _with_temp_store(body)


def test_tampered_bundle_is_refused():
    def body(store_root):
        code, _, _ = _run("freeze", "--trace", BLOCKING,
                          "--incident-id", "RIFT-QNX-TEST-002")
        assert code == 0
        bundle = os.path.join(store_root, "incidents", "RIFT-QNX-TEST-002")
        with open(os.path.join(bundle, "trace.traceprinter.txt"), "a") as fh:
            fh.write("\n# tampered\n")

        code, _, err = _run("verify-fix", "--incident", "RIFT-QNX-TEST-002",
                            "--candidate", "deferred_handler",
                            "--candidate-trace", DEFERRED)
        assert code == 3
        assert "tampered" in err

        code, _, err = _run("replay", "--incident", "RIFT-QNX-TEST-002")
        assert code == 3
        assert "tampered" in err
    _with_temp_store(body)


def test_verify_fix_without_candidate_evidence_exits_3():
    def body(store_root):
        code, _, _ = _run("freeze", "--trace", BLOCKING,
                          "--incident-id", "RIFT-QNX-TEST-003")
        assert code == 0
        code, out, err = _run("verify-fix", "--incident", "RIFT-QNX-TEST-003",
                              "--candidate", "deferred_handler")
        assert code == 3
        combined = out + err
        assert "needs a trace" in combined or "not found on PATH" in combined, combined
    _with_temp_store(body)


def test_replay_without_a_target_exits_3():
    def body(store_root):
        code, _, _ = _run("freeze", "--trace", BLOCKING,
                          "--incident-id", "RIFT-QNX-TEST-004")
        assert code == 0
        code, out, _ = _run("replay", "--incident", "RIFT-QNX-TEST-004")
        assert code == 3, out
    _with_temp_store(body)


def test_ci_without_a_target_exits_3_and_still_writes_artifacts():
    def body(store_root):
        code, out, _ = _run("ci", "--scenario", SCENARIO)
        assert code == 3, out
        ci_dir = os.path.join(store_root, "ci")
        artifacts = os.listdir(ci_dir)
        assert any(a.endswith(".json") for a in artifacts), artifacts
        assert any(a.endswith(".junit.xml") for a in artifacts), artifacts
        with open(os.path.join(ci_dir, [a for a in artifacts if a.endswith(".junit.xml")][0])) as fh:
            xml = fh.read()
        assert "<testsuite" in xml
    _with_temp_store(body)


def test_usage_error_exits_3_not_2():
    """Exit code 2 means 'insufficient evidence'; a usage error must not use it."""
    code, _, _ = _run("analyze", "--not-a-real-option")
    assert code == 3


def test_qemu_transport_without_qemu_exits_3():
    """The QEMU path must fail loudly when the guest cannot be booted."""
    code, out, _ = _run("run", "--scenario", SCENARIO, "--transport", "qemu")
    assert code == 3, out
    assert "qemu" in out.lower()


def test_qemu_transport_without_an_image_exits_3():
    """A missing QNX 8.0 image must be reported, not silently skipped."""
    code, out, _ = _run("run", "--scenario", SCENARIO, "--transport", "qemu",
                        "--qnx-image", "/nonexistent/qnx800-x86_64.img")
    assert code == 3, out
    assert "image" in out.lower()


def test_doctor_reports_the_qnx_environment():
    code, out, _ = _run("doctor")
    assert code == 0, out
    assert "qcc" in out
    assert "qnxrun" in out


if __name__ == "__main__":
    test_analyze_detects_the_violation_and_exits_1()
    test_analyze_passes_on_the_corrected_trace_and_exits_0()
    test_analyze_of_a_missing_trace_exits_3()
    test_analyze_without_a_trace_exits_3()
    test_analyze_json_output_is_machine_readable()
    test_run_without_a_qnx_environment_exits_3()
    test_build_without_the_qnx_toolchain_exits_3()
    test_freeze_then_verify_fix_end_to_end()
    test_tampered_bundle_is_refused()
    test_verify_fix_without_candidate_evidence_exits_3()
    test_replay_without_a_target_exits_3()
    test_ci_without_a_target_exits_3_and_still_writes_artifacts()
    test_usage_error_exits_3_not_2()
    test_qemu_transport_without_qemu_exits_3()
    test_qemu_transport_without_an_image_exits_3()
    test_doctor_reports_the_qnx_environment()
    print("test_cli: 16/16 pass")
