"""Tests for the RIFT-QNX capture pipeline.

The QNX target is replaced by a test double that hands the pipeline the
committed trace fixtures. The double only stands in for the *transport*; the
analysis, the freezing, the sealing, the replay comparison and the fix
verification all run the real code.
"""
import io
import os
import shutil
import sys
import tempfile
from contextlib import redirect_stdout, redirect_stderr

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = os.path.join(HERE, "..", "host")
sys.path.insert(0, HOST)

from rift_qnx.capture import pipeline as P  # noqa: E402
from rift_qnx.capture.incident_bundle import IncidentBundle  # noqa: E402
from rift_qnx.capture.trace_capture import (  # noqa: E402
    CaptureResult, CaptureStore, QnxTargetRunner,
)

FIXTURES = os.path.join(HERE, "fixtures")
BLOCKING = os.path.join(FIXTURES, "sample_blocking.traceprinter.txt")
DEFERRED = os.path.join(FIXTURES, "sample_deferred.traceprinter.txt")
SCENARIO = os.path.join(HERE, "..", "target", "scenarios", "blocking-handler.yaml")


class FakeRunner(QnxTargetRunner):
    """A runner that returns a fixture instead of talking to a QNX target.

    The fixture is chosen by the handler mode the pipeline asked for, so the
    candidate verification really exercises a different build.
    """

    def __init__(self, store, trace_path=None, fail=False):
        super().__init__(store=store)
        self.trace_path = trace_path
        self.fail = fail
        self.calls = []

    def capture_scenario(self, scenario, run_id=None, handler_mode=None,
                         timeout_s=600):
        self.calls.append(dict(scenario))
        run_id = run_id or self.store.next_run_id()
        run_dir = self.store.run_dir(run_id)
        os.makedirs(run_dir, exist_ok=True)
        if self.fail:
            return CaptureResult(
                run_id=run_id, run_dir=run_dir, ok=False,
                error="simulated target failure",
            )
        mode = (scenario.get("resource_manager") or {}).get("mode", "blocking")
        if self.trace_path is not None:
            source = self.trace_path
        else:
            source = DEFERRED if mode == "deferred" else BLOCKING
        local = os.path.join(run_dir, "trace.traceprinter.txt")
        shutil.copyfile(source, local)
        return CaptureResult(
            run_id=run_id, run_dir=run_dir, ok=True,
            trace_text_path=local, trace_kev_path=None,
            scenario=dict(scenario),
        )


def _temp_store():
    tmp = tempfile.mkdtemp(prefix="rift-qnx-pipeline-")
    store = CaptureStore(tmp)
    store.ensure()
    return store, tmp


def test_capture_store_ids_are_sequential():
    store, tmp = _temp_store()
    try:
        assert store.next_run_id() == "run_001"
        os.makedirs(store.run_dir("run_001"))
        assert store.next_run_id() == "run_002"
        assert store.next_incident_id() == "RIFT-QNX-INC-001"
        assert store.latest_run() == "run_001"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_candidate_from_name():
    pool = {"lo_water": 1, "increment": 1, "hi_water": 4, "maximum": 4}
    candidate = P.candidate_from_name("deferred_handler", pool)
    assert candidate.kind == "handler_design"
    assert candidate.handler_mode == "deferred"

    candidate = P.candidate_from_name("pool_lo2_inc2_hi8_max8", pool)
    assert candidate.kind == "pool_config"
    assert candidate.pool["maximum"] == 8

    try:
        P.candidate_from_name("pool_lo9_inc1_hi2_max3", pool)
        assert False, "should have raised"
    except P.PipelineError:
        pass

    try:
        P.candidate_from_name("nonsense", pool)
        assert False, "should have raised"
    except P.PipelineError:
        pass


def test_freeze_then_reload_keeps_the_bundle_intact():
    store, tmp = _temp_store()
    try:
        report = P.analyze_file(BLOCKING, pool_maximum=4,
                                response_budget_ns=100_000_000)
        bundle = P.freeze_capture(store, BLOCKING, report)
        assert bundle.verify_integrity() == []
        reloaded = IncidentBundle.load(bundle.incident_id, bundle.bundle_dir)
        assert reloaded.verify_integrity() == []
        assert reloaded.manifest_hash == bundle.manifest_hash
        assert reloaded.diagnosis["classification"] == "RECEIVE_RESERVE_EXHAUSTED"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_freeze_names_the_raw_trace_honestly():
    store, tmp = _temp_store()
    try:
        report = P.analyze_file(BLOCKING, pool_maximum=4)
        bundle = P.freeze_capture(store, BLOCKING, report)
        names = os.listdir(bundle.bundle_dir)
        # The source is a traceprinter text file, not a kernel .kev file.
        assert "trace.traceprinter-source.txt" in names
        assert "trace.kev" not in names
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_verify_fix_accepts_a_passing_candidate():
    store, tmp = _temp_store()
    try:
        report = P.analyze_file(BLOCKING, pool_maximum=4,
                                response_budget_ns=100_000_000)
        bundle = P.freeze_capture(store, BLOCKING, report)
        verification = P.verify_fix(
            store, bundle.incident_id, "deferred_handler",
            candidate_trace_path=DEFERRED,
        )
        assert verification.verdict == "FIX_VERIFIED"
        assert verification.exit_code == P.EXIT_PASS
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_verify_fix_rejects_a_candidate_that_still_fails():
    store, tmp = _temp_store()
    try:
        report = P.analyze_file(BLOCKING, pool_maximum=4,
                                response_budget_ns=100_000_000)
        bundle = P.freeze_capture(store, BLOCKING, report)
        verification = P.verify_fix(
            store, bundle.incident_id, "deferred_handler",
            candidate_trace_path=BLOCKING,   # the faulty build again
        )
        assert verification.verdict == "NO_VERIFIED_FIX"
        assert verification.exit_code == P.EXIT_VIOLATION
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_verify_fix_without_candidate_evidence_is_an_environment_failure():
    store, tmp = _temp_store()
    try:
        report = P.analyze_file(BLOCKING, pool_maximum=4)
        bundle = P.freeze_capture(store, BLOCKING, report)
        verification = P.verify_fix(
            store, bundle.incident_id, "deferred_handler", runner=None,
        )
        assert verification.verdict == "INCONCLUSIVE"
        assert verification.exit_code == P.EXIT_ENVIRONMENT
        assert "trace" in (verification.error or "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_replay_reports_reproduction_when_the_failure_repeats():
    store, tmp = _temp_store()
    try:
        report = P.analyze_file(BLOCKING, pool_maximum=4,
                                response_budget_ns=100_000_000)
        bundle = P.freeze_capture(store, BLOCKING, report)
        runner = FakeRunner(store, BLOCKING)
        replay = P.replay_incident(store, bundle.incident_id, runner=runner)
        assert replay.verdict == "REPRODUCED"
        assert replay.exit_code == P.EXIT_VIOLATION
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_replay_reports_not_reproduced_when_the_failure_disappears():
    store, tmp = _temp_store()
    try:
        report = P.analyze_file(BLOCKING, pool_maximum=4,
                                response_budget_ns=100_000_000)
        bundle = P.freeze_capture(store, BLOCKING, report)
        runner = FakeRunner(store, DEFERRED)
        replay = P.replay_incident(store, bundle.incident_id, runner=runner)
        assert replay.verdict == "NOT_REPRODUCED"
        # "not reproduced" is not a green light: it is an inconclusive result.
        assert replay.exit_code == P.EXIT_INSUFFICIENT
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_replay_refuses_a_tampered_bundle():
    store, tmp = _temp_store()
    try:
        report = P.analyze_file(BLOCKING, pool_maximum=4)
        bundle = P.freeze_capture(store, BLOCKING, report)
        with open(os.path.join(bundle.bundle_dir, "diagnosis.json"), "w") as fh:
            fh.write('{"classification": "PASS"}')
        runner = FakeRunner(store, BLOCKING)
        try:
            P.replay_incident(store, bundle.incident_id, runner=runner)
            assert False, "should have raised"
        except P.EvidenceIntegrityError as exc:
            assert "tampered" in str(exc)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_ci_pipeline_produces_artifacts_and_a_verdict():
    store, tmp = _temp_store()
    try:
        runner = FakeRunner(store)
        report = P.run_ci(store, SCENARIO, runner=runner)
        assert report.verdict in ("FIX_VERIFIED", "FIX_VERIFIED_REPLAY_INCONCLUSIVE")
        assert report.exit_code in (P.EXIT_PASS, P.EXIT_INSUFFICIENT)
        stages = [s["stage"] for s in report.stages]
        assert stages[:4] == ["capture", "analyze", "freeze", "replay"]
        assert os.path.exists(report.artifacts["json"])
        assert os.path.exists(report.artifacts["junit"])
        with open(report.artifacts["junit"]) as fh:
            assert "<testsuite" in fh.read()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_ci_reports_the_expected_classification_mismatch():
    """The scenario declares what should happen; CI compares."""
    store, tmp = _temp_store()
    try:
        # The corrected build does not produce the expected baseline failure.
        runner = FakeRunner(store, DEFERRED)
        report = P.run_ci(store, SCENARIO, runner=runner)
        assert report.verdict == "UNEXPECTED_RESULT"
        assert report.exit_code == P.EXIT_VIOLATION
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_freeze_records_the_cause_class():
    """The frozen diagnosis classifies the cause deterministically (A or B)."""
    store, tmp = _temp_store()
    try:
        report = P.analyze_file(BLOCKING, pool_maximum=4,
                                response_budget_ns=100_000_000)
        bundle = P.freeze_capture(store, BLOCKING, report)
        # The blocking fixture carries handler-blocking evidence -> Cause B.
        assert bundle.diagnosis["cause_class"] == "B"
        assert bundle.diagnosis["root_cause"]
        assert bundle.diagnosis["violated_invariant"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_qemu_runner_fails_cleanly_without_qemu():
    """The QEMU path must report the missing environment, never fake a capture."""
    store, tmp = _temp_store()
    try:
        from rift_qnx.capture.qemu_runner import QemuRunner
        runner = QemuRunner(store=store, qnx_image="")
        result = runner.capture_scenario({"scenario_id": "x"})
        assert result.ok is False
        assert result.error
        assert result.trace_text_path is None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_analyze_file_refuses_a_binary_kev_with_a_clear_message():
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, "trace.kev")
        with open(path, "wb") as fh:
            fh.write(b"\x00\x01\x02binary kernel event data\x00")
        try:
            P.analyze_file(path)
            assert False, "should have raised"
        except P.PipelineError as exc:
            assert "traceprinter" in str(exc)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_capture_store_ids_are_sequential()
    test_candidate_from_name()
    test_freeze_then_reload_keeps_the_bundle_intact()
    test_freeze_names_the_raw_trace_honestly()
    test_verify_fix_accepts_a_passing_candidate()
    test_verify_fix_rejects_a_candidate_that_still_fails()
    test_verify_fix_without_candidate_evidence_is_an_environment_failure()
    test_replay_reports_reproduction_when_the_failure_repeats()
    test_replay_reports_not_reproduced_when_the_failure_disappears()
    test_replay_refuses_a_tampered_bundle()
    test_ci_pipeline_produces_artifacts_and_a_verdict()
    test_ci_reports_the_expected_classification_mismatch()
    test_freeze_records_the_cause_class()
    test_qemu_runner_fails_cleanly_without_qemu()
    test_analyze_file_refuses_a_binary_kev_with_a_clear_message()
    print("test_pipeline: 15/15 pass")
