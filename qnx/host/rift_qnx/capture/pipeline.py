"""RIFT-QNX pipeline: capture -> analyze -> freeze -> replay -> verify-fix -> CI.

Every stage performs real work and returns a report. Nothing in this module
fabricates a measurement: a stage that cannot obtain evidence reports why,
and the CLI maps that to a non-zero exit code.

Exit-code contract (used by the CLI and by CI):
    0  the contract held / the fix was verified
    1  a violation was verified
    2  the evidence was insufficient to decide
    3  the tool or the environment failed
"""
from __future__ import annotations

import datetime
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..adapters.traceprinter import (
    NormalizedTrace, parse_traceprinter, TraceprinterParseError,
)
from ..analysis.identity import TraceIdentity, discover_identity
from ..analysis.receive_reserve import ReceiveReserveContract, ReceiveReserveResult
from ..replay.verify_fix import RemediationEngine
from ..reports.html_report import build_report, write_report
from ..reports.junit_report import build_junit
from .incident_bundle import IncidentBundle
from .scenario import load_scenario, ScenarioError
from .target_manifest import TargetManifest
from .trace_capture import (
    CaptureEnvironmentError, CaptureResult, CaptureStore, QnxTargetRunner,
)

EXIT_PASS = 0
EXIT_VIOLATION = 1
EXIT_INSUFFICIENT = 2
EXIT_ENVIRONMENT = 3

POOL_CANDIDATE_RE = re.compile(
    r"^pool_lo(?P<lo>\d+)_inc(?P<inc>\d+)_hi(?P<hi>\d+)_max(?P<max>\d+)$"
)


class EvidenceIntegrityError(Exception):
    """Raised when a frozen incident bundle fails its integrity check."""


class PipelineError(Exception):
    """Raised when a pipeline stage cannot complete."""


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------
@dataclass
class Candidate:
    name: str
    kind: str                       # handler_design | pool_config | baseline
    handler_mode: str               # blocking | deferred
    pool: Dict[str, int]
    description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "handler_mode": self.handler_mode,
            "pool": dict(self.pool),
            "description": self.description,
        }


def candidate_from_name(name: str, base_pool: Dict[str, int],
                        base_mode: str = "blocking") -> Candidate:
    """Resolve a candidate name into a concrete target configuration."""
    m = POOL_CANDIDATE_RE.match(name)
    if m:
        pool = {
            "lo_water": int(m.group("lo")),
            "increment": int(m.group("inc")),
            "hi_water": int(m.group("hi")),
            "maximum": int(m.group("max")),
        }
        if not (1 <= pool["lo_water"] <= pool["hi_water"] <= pool["maximum"]):
            raise PipelineError(f"invalid pool configuration: {pool}")
        return Candidate(
            name=name, kind="pool_config", handler_mode=base_mode, pool=pool,
            description="same handler design, different thread-pool configuration",
        )
    if name in ("deferred_handler", "deferred-reply", "deferred"):
        return Candidate(
            name="deferred_handler", kind="handler_design", handler_mode="deferred",
            pool=dict(base_pool),
            description=(
                "handler saves the receive id, returns _RESMGR_NOREPLY and the "
                "completion worker replies with MsgReply()"
            ),
        )
    if name in ("blocking_handler", "baseline", "blocking"):
        return Candidate(
            name="blocking_handler", kind="baseline", handler_mode="blocking",
            pool=dict(base_pool),
            description="the faulty baseline: slow synchronous handler",
        )
    raise PipelineError(
        f"unknown candidate {name!r}; expected 'deferred_handler' or "
        f"'pool_lo<L>_inc<I>_hi<H>_max<M>'"
    )


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------
@dataclass
class AnalysisReport:
    source: str
    identity: TraceIdentity
    result: ReceiveReserveResult
    contract: Dict[str, Any] = field(default_factory=dict)

    @property
    def exit_code(self) -> int:
        if self.result.insufficient:
            return EXIT_INSUFFICIENT
        if not self.result.passed:
            return EXIT_VIOLATION
        return EXIT_PASS

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "identity": self.identity.to_dict(),
            "classification": self.result.classification,
            "passed": self.result.passed,
            "insufficient": self.result.insufficient,
            "insufficient_reason": self.result.insufficient_reason,
            "min_reserve": self.result.min_reserve,
            "max_workers_observed": self.result.max_workers_observed,
            "send_blocked_clients": list(self.result.send_blocked_clients),
            "violations": [
                {
                    "classification": v.classification,
                    "start_us": v.start_us,
                    "end_us": v.end_us,
                    "duration_us": v.duration_us,
                    "threads": list(v.threads),
                    "processes": list(v.processes),
                    "description": v.description,
                    "evidence": v.evidence,
                }
                for v in self.result.violations
            ],
            "reserve_history": [
                {
                    "start_us": iv.start_us,
                    "end_us": iv.end_us,
                    "reserve_count": iv.reserve_count,
                    "workers_in_receive": list(iv.workers_in_receive),
                }
                for iv in self.result.reserve_history
            ],
            "details": self.result.details,
            "contract": dict(self.contract),
            "exit_code": self.exit_code,
        }


def build_contract(
    identity: TraceIdentity,
    pool_maximum: Optional[int] = None,
    diagnostic_budget_us: int = 50_000,
    response_budget_ns: Optional[int] = None,
) -> ReceiveReserveContract:
    return ReceiveReserveContract(
        target_pid=identity.target_pid if identity.target_pid is not None else -1,
        worker_tids=list(identity.worker_tids),
        client_pids=list(identity.client_pids),
        client_tids=list(identity.client_tids),
        pool_maximum=pool_maximum,
        diagnostic_budget_us=diagnostic_budget_us,
        response_budget_ns=response_budget_ns,
    )


def analyze_trace(
    trace: NormalizedTrace,
    rm_process_name: str = "rift_resmgr",
    target_pid: Optional[int] = None,
    worker_tids: Optional[List[int]] = None,
    client_pids: Optional[List[int]] = None,
    client_tids: Optional[List[int]] = None,
    pool_maximum: Optional[int] = None,
    diagnostic_budget_us: int = 50_000,
    response_budget_ns: Optional[int] = None,
    source: str = "",
) -> AnalysisReport:
    """Evaluate the receive-reserve contract over a normalized trace."""
    identity = discover_identity(
        trace,
        rm_process_name=rm_process_name,
        target_pid=target_pid,
        worker_tids=worker_tids,
        client_pids=client_pids,
        client_tids=client_tids,
    )
    contract = build_contract(
        identity,
        pool_maximum=pool_maximum,
        diagnostic_budget_us=diagnostic_budget_us,
        response_budget_ns=response_budget_ns,
    )
    result = contract.evaluate(trace)
    result.details["event_count"] = trace.event_count
    result.details["trace_header"] = {
        k: v for k, v in (getattr(trace, "header", {}) or {}).items()
        if k in (
            "TRACE_FILE_NAME", "TRACE_SYS_RELEASE", "TRACE_MACHINE",
            "TRACE_CYCLES_PER_SEC", "TRACE_DATE",
        )
    }
    result.details["time_base_known"] = getattr(trace, "time_base_known", True)
    return AnalysisReport(
        source=source or trace.source_file,
        identity=identity,
        result=result,
        contract={
            "pool_maximum": pool_maximum,
            "diagnostic_budget_us": diagnostic_budget_us,
            "response_budget_ns": response_budget_ns,
        },
    )


def analyze_file(
    path: str,
    rm_process_name: str = "rift_resmgr",
    **kwargs: Any,
) -> AnalysisReport:
    """Analyze a traceprinter text file (or a raw .kev, with a clear error)."""
    if not os.path.exists(path):
        raise PipelineError(f"trace file not found: {path}")
    with open(path, "rb") as fh:
        blob = fh.read()
    if b"\x00" in blob[:4096]:
        raise PipelineError(
            f"{path} is a binary kernel event file (.kev). The host tool cannot "
            f"parse it without QNX SDP: run `traceprinter -f {path} -o "
            f"trace.traceprinter.txt` on a host with the SDP and analyze that."
        )
    try:
        text = blob.decode("utf-8", errors="replace")
    except Exception as exc:  # pragma: no cover
        raise PipelineError(f"cannot read {path}: {exc}")
    try:
        trace = parse_traceprinter(text, source_file=path)
    except TraceprinterParseError as exc:
        raise PipelineError(f"cannot parse {path}: {exc}")
    kwargs.setdefault("source", path)
    return analyze_trace(trace, rm_process_name=rm_process_name, **kwargs)


# ---------------------------------------------------------------------------
# Freeze
# ---------------------------------------------------------------------------
def freeze_capture(
    store: CaptureStore,
    trace_path: str,
    report: AnalysisReport,
    incident_id: Optional[str] = None,
    raw_trace_path: Optional[str] = None,
    scenario: Optional[Dict[str, Any]] = None,
    measurements: Optional[Dict[str, Any]] = None,
    qnx_version: str = "QNX SDP 8.0",
    target_arch: str = "x86_64",
    qemu_version: str = "",
    qemu_args: Optional[List[str]] = None,
    target_image_id: str = "",
    target_image_hash: str = "",
    instrumented_kernel_id: str = "",
) -> IncidentBundle:
    """Freeze the analyzed evidence into a hash-sealed incident bundle."""
    store.ensure()
    incident_id = incident_id or store.next_incident_id()
    bundle_dir = store.incident_dir(incident_id)

    with open(trace_path) as fh:
        trace_text = fh.read()

    raw_src = raw_trace_path or trace_path
    raw_is_kev = raw_src.endswith(".kev")
    raw_name = "trace.kev" if raw_is_kev else "trace.traceprinter-source.txt"

    scenario = scenario or {}
    pool = dict(scenario.get("pool_configuration") or {})
    workload = dict(scenario.get("workload") or {})
    rm_cfg = dict(scenario.get("resource_manager") or {})

    manifest = TargetManifest(
        qnx_version=qnx_version,
        target_arch=target_arch,
        qemu_version=qemu_version,
        qemu_args=list(qemu_args or []),
        target_image_id=target_image_id,
        target_image_hash=target_image_hash,
        instrumented_kernel_id=instrumented_kernel_id,
        resource_manager={
            "process_name": rm_cfg.get("binary", "rift_resmgr"),
            "pid": report.identity.target_pid,
            "worker_tids": list(report.identity.worker_tids),
            "client_pids": list(report.identity.client_pids),
            "client_tids": list(report.identity.client_tids),
            "lo_water": pool.get("lo_water"),
            "increment": pool.get("increment"),
            "hi_water": pool.get("hi_water"),
            "maximum": pool.get("maximum"),
            "handler_mode": rm_cfg.get("mode", "blocking"),
        },
        workload=dict(workload),
        trace_capture={
            "capture_tool": "tracelogger",
            "normalized_by": "traceprinter",
            "source_file": os.path.abspath(trace_path),
            "raw_trace_artifact": raw_name,
            "raw_trace_format": "kev" if raw_is_kev else "traceprinter-text",
            "identity_source": report.identity.source,
        },
    )

    diagnosis = {
        "classification": report.result.classification,
        "passed": report.result.passed,
        "insufficient": report.result.insufficient,
        "insufficient_reason": report.result.insufficient_reason,
        "violated_invariant": "receive reserve >= 1 during active request load",
        "cause_class": _cause_class(report),
        "root_cause": _root_cause(report),
        "description": _primary_description(report),
        "violations": [
            {
                "classification": v.classification,
                "duration_us": v.duration_us,
                "threads": list(v.threads),
                "description": v.description,
            }
            for v in report.result.violations
        ],
        "min_reserve": report.result.min_reserve,
    }

    measured = {
        "source_trace": os.path.abspath(trace_path),
        "raw_trace_sha": _sha_of(raw_src),
        "normalized_trace_sha": _sha_of_text(trace_text),
        "min_reserve": report.result.min_reserve,
        "send_blocked_count": len(report.result.send_blocked_clients),
        "max_workers_observed": report.result.max_workers_observed,
        "active_request_window_us": report.result.details.get(
            "active_request_window_us", {}
        ),
    }
    if measurements:
        measured.update(measurements)

    bundle = IncidentBundle(incident_id, bundle_dir, raw_trace_name=raw_name)
    bundle.set_manifest(manifest)
    bundle.add_trace_raw(raw_src, name=raw_name, fmt="kev" if raw_is_kev else "text")
    bundle.add_trace_normalized(trace_text)
    bundle.set_measured_results(measured)
    bundle.set_diagnosis(diagnosis)
    bundle.save()
    return bundle


def _cause_class(report: AnalysisReport) -> str:
    """Classify the failure as Cause A (pool capacity) or Cause B (handler).

    Uses the deterministic remediation engine — the classification is read off
    the measured violations, never inferred by a model.
    """
    engine = RemediationEngine(
        target_pid=report.identity.target_pid if report.identity.target_pid is not None else -1,
        worker_tids=list(report.identity.worker_tids),
        client_tids=list(report.identity.client_tids),
        client_pids=list(report.identity.client_pids),
        pool_maximum=report.contract.get("pool_maximum"),
        response_budget_ns=report.contract.get("response_budget_ns"),
        diagnostic_budget_us=report.contract.get("diagnostic_budget_us", 50_000),
    )
    return engine.classify_cause(report.result)


def _root_cause(report: AnalysisReport) -> str:
    classifications = {v.classification for v in report.result.violations}
    if "HANDLER_BLOCKING" in classifications:
        return (
            "Blocking handler: the pool worker stays occupied inside the "
            "handler, so no worker remains RECEIVE-blocked to accept work."
        )
    if "POOL_MAX_EXHAUSTED" in classifications:
        return (
            "Thread-pool capacity exhausted while requests remained outstanding."
        )
    if "RECEIVE_RESERVE_EXHAUSTED" in classifications:
        return "Receive reserve exhausted during active request load."
    if report.result.insufficient:
        return "undetermined — insufficient evidence"
    return "no violation observed"


def _primary_description(report: AnalysisReport) -> str:
    if report.result.violations:
        return report.result.violations[0].description
    if report.result.insufficient:
        return report.result.insufficient_reason
    return "The receive-reserve contract held for the whole active request interval."


def _sha_of(path: str) -> str:
    import hashlib
    if not os.path.exists(path):
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha_of_text(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------
@dataclass
class ReplayReport:
    incident_id: str
    verdict: str                     # REPRODUCED | NOT_REPRODUCED | INSUFFICIENT
    frozen_classification: str = ""
    replay_classification: str = ""
    exit_code: int = EXIT_ENVIRONMENT
    detail: str = ""
    analysis: Optional[AnalysisReport] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "verdict": self.verdict,
            "frozen_classification": self.frozen_classification,
            "replay_classification": self.replay_classification,
            "detail": self.detail,
            "error": self.error,
            "exit_code": self.exit_code,
            "analysis": self.analysis.to_dict() if self.analysis else None,
        }


def load_incident(store: CaptureStore, incident_id: str) -> IncidentBundle:
    bundle_dir = store.incident_dir(incident_id)
    if not os.path.isdir(bundle_dir):
        raise PipelineError(f"no such incident: {incident_id}")
    bundle = IncidentBundle.load(incident_id, bundle_dir)
    try:
        bundle.refuse_unless_intact()
    except ValueError as exc:
        raise EvidenceIntegrityError(str(exc)) from exc
    return bundle


def replay_incident(
    store: CaptureStore,
    incident_id: str,
    runner: Optional[QnxTargetRunner] = None,
    scenario: Optional[Dict[str, Any]] = None,
    timeout_s: int = 600,
) -> ReplayReport:
    """Re-execute the frozen workload and check whether the failure reproduces."""
    bundle = load_incident(store, incident_id)
    frozen_class = bundle.diagnosis.get("classification", "")
    report = ReplayReport(
        incident_id=incident_id,
        verdict="INSUFFICIENT",
        frozen_classification=frozen_class,
    )

    if runner is None:
        report.error = (
            "replay requires a QNX target: the same workload has to be "
            "re-executed on the target to reproduce the incident"
        )
        report.detail = report.error
        report.exit_code = EXIT_ENVIRONMENT
        return report

    if scenario is None:
        scenario = _scenario_from_bundle(bundle)
    if not scenario:
        report.error = (
            "the frozen incident does not record the workload configuration; "
            "pass the scenario file to replay it"
        )
        report.detail = report.error
        report.exit_code = EXIT_ENVIRONMENT
        return report

    try:
        capture = runner.capture_scenario(scenario, timeout_s=timeout_s)
    except CaptureEnvironmentError as exc:
        report.error = str(exc)
        report.detail = report.error
        report.exit_code = EXIT_ENVIRONMENT
        return report

    if not capture.ok or not capture.trace_text_path:
        report.error = capture.error or "replay capture failed"
        report.detail = report.error
        report.exit_code = EXIT_ENVIRONMENT
        return report

    analysis = analyze_file(
        capture.trace_text_path,
        pool_maximum=_pool_maximum(bundle),
        response_budget_ns=_response_budget(bundle),
        source=capture.trace_text_path,
    )
    report.analysis = analysis
    report.replay_classification = analysis.result.classification or ""

    if analysis.result.insufficient:
        report.verdict = "INSUFFICIENT"
        report.detail = analysis.result.insufficient_reason
        report.exit_code = EXIT_INSUFFICIENT
        return report

    if analysis.result.passed:
        report.verdict = "NOT_REPRODUCED"
        report.detail = (
            "the replayed workload did not reproduce the violation; the frozen "
            "incident could not be confirmed"
        )
        report.exit_code = EXIT_INSUFFICIENT
        return report

    report.verdict = "REPRODUCED"
    report.detail = (
        f"the replayed workload reproduced {analysis.result.classification}"
    )
    report.exit_code = EXIT_VIOLATION
    return report


def _scenario_from_bundle(bundle: IncidentBundle) -> Dict[str, Any]:
    if not bundle.manifest:
        return {}
    rm = bundle.manifest.resource_manager
    workload = bundle.manifest.workload
    pool = {
        "lo_water": rm.get("lo_water", 1),
        "increment": rm.get("increment", 1),
        "hi_water": rm.get("hi_water", 4),
        "maximum": rm.get("maximum", 4),
    }
    return {
        "scenario_id": workload.get("scenario_id", "frozen-incident"),
        "resource_manager": {
            "binary": rm.get("process_name", "rift_resmgr"),
            "mode": rm.get("handler_mode", "blocking"),
        },
        "pool_configuration": pool,
        "workload": dict(workload),
    }


def _pool_maximum(bundle: IncidentBundle) -> Optional[int]:
    if not bundle.manifest:
        return None
    value = bundle.manifest.resource_manager.get("maximum")
    return int(value) if value else None


def _response_budget(bundle: IncidentBundle) -> Optional[int]:
    if not bundle.manifest:
        return None
    value = bundle.manifest.workload.get("response_budget_ns")
    return int(value) if value else None


# ---------------------------------------------------------------------------
# Fix verification
# ---------------------------------------------------------------------------
@dataclass
class VerificationReport:
    incident_id: str
    candidate: str
    verdict: str                     # FIX_VERIFIED | NO_VERIFIED_FIX | INCONCLUSIVE
    exit_code: int = EXIT_ENVIRONMENT
    baseline_classification: str = ""
    candidate_classification: str = ""
    candidate_source: str = ""
    detail: str = ""
    error: Optional[str] = None
    baseline: Optional[AnalysisReport] = None
    candidate_analysis: Optional[AnalysisReport] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "candidate": self.candidate,
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "baseline_classification": self.baseline_classification,
            "candidate_classification": self.candidate_classification,
            "candidate_source": self.candidate_source,
            "detail": self.detail,
            "error": self.error,
            "baseline": self.baseline.to_dict() if self.baseline else None,
            "candidate_analysis": (
                self.candidate_analysis.to_dict() if self.candidate_analysis else None
            ),
        }


def verify_fix(
    store: CaptureStore,
    incident_id: str,
    candidate_name: str,
    candidate_trace_path: Optional[str] = None,
    runner: Optional[QnxTargetRunner] = None,
    scenario: Optional[Dict[str, Any]] = None,
    timeout_s: int = 600,
) -> VerificationReport:
    """Verify a candidate correction against the same contract and workload."""
    bundle = load_incident(store, incident_id)
    base_scenario = scenario or _scenario_from_bundle(bundle)
    pool = dict(base_scenario.get("pool_configuration") or {})
    mode = (base_scenario.get("resource_manager") or {}).get("mode", "blocking")
    candidate = candidate_from_name(candidate_name, pool, base_mode=mode)

    report = VerificationReport(
        incident_id=incident_id,
        candidate=candidate.name,
        verdict="INCONCLUSIVE",
        baseline_classification=bundle.diagnosis.get("classification", ""),
    )

    # The baseline is re-evaluated from the frozen trace so the comparison
    # uses the identical contract.
    try:
        frozen_trace = bundle.parse_normalized_trace()
    except (FileNotFoundError, TraceprinterParseError) as exc:
        report.error = f"cannot read the frozen trace: {exc}"
        report.detail = report.error
        report.exit_code = EXIT_ENVIRONMENT
        return report
    report.baseline = analyze_trace(
        frozen_trace,
        pool_maximum=_pool_maximum(bundle),
        response_budget_ns=_response_budget(bundle),
        source=bundle.trace_normalized_path or "",
    )

    # The candidate evidence: a supplied trace, or a fresh run on the target.
    if candidate_trace_path:
        try:
            candidate_analysis = analyze_file(
                candidate_trace_path,
                pool_maximum=candidate.pool.get("maximum"),
                response_budget_ns=_response_budget(bundle),
                source=candidate_trace_path,
            )
        except PipelineError as exc:
            report.error = str(exc)
            report.detail = report.error
            report.exit_code = EXIT_ENVIRONMENT
            return report
        report.candidate_source = os.path.abspath(candidate_trace_path)
    else:
        if runner is None:
            report.error = (
                "candidate verification needs a trace of the corrected build: "
                "re-run the workload on the QNX target, or pass "
                "--candidate-trace <traceprinter output>"
            )
            report.detail = report.error
            report.exit_code = EXIT_ENVIRONMENT
            return report
        candidate_scenario = dict(base_scenario)
        candidate_scenario["resource_manager"] = dict(
            base_scenario.get("resource_manager") or {}
        )
        candidate_scenario["resource_manager"]["mode"] = candidate.handler_mode
        candidate_scenario["pool_configuration"] = dict(candidate.pool)
        try:
            capture = runner.capture_scenario(
                candidate_scenario, timeout_s=timeout_s
            )
        except CaptureEnvironmentError as exc:
            report.error = str(exc)
            report.detail = report.error
            report.exit_code = EXIT_ENVIRONMENT
            return report
        if not capture.ok or not capture.trace_text_path:
            report.error = capture.error or "candidate capture failed"
            report.detail = report.error
            report.exit_code = EXIT_ENVIRONMENT
            return report
        candidate_analysis = analyze_file(
            capture.trace_text_path,
            pool_maximum=candidate.pool.get("maximum"),
            response_budget_ns=_response_budget(bundle),
            source=capture.trace_text_path,
        )
        report.candidate_source = capture.trace_text_path

    report.candidate_analysis = candidate_analysis
    report.candidate_classification = candidate_analysis.result.classification or ""

    if candidate_analysis.result.insufficient:
        report.verdict = "INCONCLUSIVE"
        report.detail = candidate_analysis.result.insufficient_reason
        report.exit_code = EXIT_INSUFFICIENT
        return report

    if candidate_analysis.result.passed:
        report.verdict = "FIX_VERIFIED"
        report.detail = (
            "the candidate passed the same receive-reserve contract under the "
            "same workload"
        )
        report.exit_code = EXIT_PASS
        return report

    report.verdict = "NO_VERIFIED_FIX"
    report.detail = (
        "the candidate still violates the contract: "
        + ", ".join(v.classification for v in candidate_analysis.result.violations)
    )
    report.exit_code = EXIT_VIOLATION
    return report


# ---------------------------------------------------------------------------
# CI
# ---------------------------------------------------------------------------
@dataclass
class CiReport:
    scenario_id: str = ""
    verdict: str = "INCONCLUSIVE"
    exit_code: int = EXIT_ENVIRONMENT
    stages: List[Dict[str, Any]] = field(default_factory=list)
    artifacts: Dict[str, str] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "stages": list(self.stages),
            "artifacts": dict(self.artifacts),
            "error": self.error,
        }


def run_ci(
    store: CaptureStore,
    scenario_path: str,
    runner: Optional[QnxTargetRunner] = None,
    candidate_name: str = "deferred_handler",
    timeout_s: int = 600,
) -> CiReport:
    """Run the whole loop on a scenario and emit CI artifacts."""
    store.ensure()
    report = CiReport()
    try:
        scenario = load_scenario(scenario_path)
    except ScenarioError as exc:
        report.error = str(exc)
        report.verdict = "INCONCLUSIVE"
        report.exit_code = EXIT_ENVIRONMENT
        _write_ci_artifacts(store, report, scenario_id=os.path.basename(scenario_path))
        return report
    report.scenario_id = scenario.get("scenario_id", "")

    expected = dict(scenario.get("expected_diagnosis") or {})

    # ---- stage 1: capture the baseline ----
    if runner is None:
        report.error = (
            "ci requires a QNX target to capture the evidence; no transport "
            "was configured"
        )
        report.verdict = "INCONCLUSIVE"
        report.exit_code = EXIT_ENVIRONMENT
        _write_ci_artifacts(store, report, scenario_id=report.scenario_id)
        return report

    try:
        capture = runner.capture_scenario(scenario, timeout_s=timeout_s)
    except CaptureEnvironmentError as exc:
        report.error = str(exc)
        report.verdict = "INCONCLUSIVE"
        report.exit_code = EXIT_ENVIRONMENT
        _write_ci_artifacts(store, report, scenario_id=report.scenario_id)
        return report

    report.stages.append({"stage": "capture", "status": "ok" if capture.ok else "failed",
                           "detail": capture.error or capture.run_id})
    if not capture.ok or not capture.trace_text_path:
        report.error = capture.error or "capture failed"
        report.verdict = "INCONCLUSIVE"
        report.exit_code = EXIT_ENVIRONMENT
        _write_ci_artifacts(store, report, scenario_id=report.scenario_id)
        return report

    # ---- stage 2: analyze ----
    pool = dict(scenario.get("pool_configuration") or {})
    workload = dict(scenario.get("workload") or {})
    analysis = analyze_file(
        capture.trace_text_path,
        pool_maximum=pool.get("maximum"),
        response_budget_ns=workload.get("response_budget_ns"),
        source=capture.trace_text_path,
    )
    report.stages.append({
        "stage": "analyze",
        "status": "ok",
        "classification": analysis.result.classification,
        "violations": [v.classification for v in analysis.result.violations],
    })

    expected_primary = expected.get("primary")
    if expected_primary and analysis.result.classification != expected_primary:
        report.error = (
            f"expected {expected_primary!r} but the trace says "
            f"{analysis.result.classification!r}"
        )
        report.verdict = "UNEXPECTED_RESULT"
        report.exit_code = EXIT_VIOLATION
        _write_ci_artifacts(store, report, scenario_id=report.scenario_id,
                            analysis=analysis)
        return report

    # ---- stage 3: freeze ----
    bundle = freeze_capture(
        store,
        capture.trace_text_path,
        analysis,
        raw_trace_path=capture.trace_kev_path,
        scenario=scenario,
    )
    report.stages.append({
        "stage": "freeze",
        "status": "ok",
        "incident_id": bundle.incident_id,
        "manifest_hash": bundle.manifest_hash,
    })

    # ---- stage 4: replay ----
    replay = replay_incident(
        store, bundle.incident_id, runner=runner, scenario=scenario,
        timeout_s=timeout_s,
    )
    report.stages.append({
        "stage": "replay",
        "status": replay.verdict,
        "classification": replay.replay_classification,
        "detail": replay.detail,
    })

    # ---- stage 5: verify the correction ----
    verification = verify_fix(
        store, bundle.incident_id, candidate_name, runner=runner,
        scenario=scenario, timeout_s=timeout_s,
    )
    report.stages.append({
        "stage": "verify-fix",
        "status": verification.verdict,
        "candidate": verification.candidate,
        "classification": verification.candidate_classification,
        "detail": verification.detail,
    })

    # ---- verdict ----
    if verification.verdict == "FIX_VERIFIED" and replay.verdict == "REPRODUCED":
        report.verdict = "FIX_VERIFIED"
        report.exit_code = EXIT_PASS
    elif verification.verdict == "FIX_VERIFIED":
        report.verdict = "FIX_VERIFIED_REPLAY_INCONCLUSIVE"
        report.exit_code = EXIT_INSUFFICIENT
    else:
        report.verdict = verification.verdict
        report.exit_code = verification.exit_code

    _write_ci_artifacts(
        store, report, scenario_id=report.scenario_id, analysis=analysis,
        bundle=bundle, verification=verification, replay=replay,
    )
    return report


def _write_ci_artifacts(
    store: CaptureStore,
    report: CiReport,
    scenario_id: str = "",
    analysis: Optional[AnalysisReport] = None,
    bundle: Optional[IncidentBundle] = None,
    verification: Optional[VerificationReport] = None,
    replay: Optional[ReplayReport] = None,
) -> None:
    os.makedirs(store.ci_dir, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    base = f"{scenario_id or 'rift-qnx'}-{stamp}"

    json_path = os.path.join(store.ci_dir, base + ".json")
    payload = report.to_dict()
    payload["verification"] = verification.to_dict() if verification else None
    payload["replay"] = replay.to_dict() if replay else None
    with open(json_path, "w") as fh:
        json.dump(payload, fh, indent=2, default=str)

    tests: List[Dict[str, Any]] = []
    for stage in report.stages:
        status = stage.get("status", "error")
        if status in ("ok", "REPRODUCED", "FIX_VERIFIED"):
            test_status = "pass"
        elif status in ("failed", "NO_VERIFIED_FIX", "UNEXPECTED_RESULT"):
            test_status = "fail"
        else:
            test_status = "insufficient"
        tests.append({
            "name": stage.get("stage", "stage"),
            "status": test_status,
            "classification": stage.get("classification", ""),
            "description": stage.get("detail", ""),
            "reason": stage.get("detail", ""),
            "time": 0,
        })
    if report.error:
        tests.append({
            "name": "pipeline",
            "status": "error",
            "description": report.error,
            "reason": report.error,
            "time": 0,
        })

    junit_path = os.path.join(store.ci_dir, base + ".junit.xml")
    with open(junit_path, "w") as fh:
        fh.write(build_junit(base, report.verdict, tests, system_out=report.error or ""))

    report.artifacts["json"] = json_path
    report.artifacts["junit"] = junit_path

    if bundle is not None and analysis is not None:
        try:
            manifest = bundle.manifest.to_dict() if bundle.manifest else {}
            before = {
                "min_reserve": analysis.result.min_reserve,
                "send_blocked_count": len(analysis.result.send_blocked_clients),
            }
            after = {}
            if verification is not None and verification.candidate_analysis is not None:
                ca = verification.candidate_analysis
                after = {
                    "min_reserve": ca.result.min_reserve,
                    "send_blocked_count": len(ca.result.send_blocked_clients),
                    "max_latency_ms": round(
                        max(
                            (v.duration_us for v in ca.result.violations
                             if v.classification == "RESPONSE_BUDGET_BREACH"),
                            default=0,
                        ) / 1_000, 3,
                    ),
                }
            html = build_report(
                incident_id=bundle.incident_id,
                manifest=manifest,
                diagnosis=bundle.diagnosis,
                measured=bundle.measured_results,
                before=before,
                after=after or None,
                verification=verification.to_dict() if verification else None,
                seal_hash=bundle.manifest_hash,
            )
            html_path = os.path.join(bundle.bundle_dir, "report.html")
            write_report(html_path, html)
            report.artifacts["report"] = html_path
        except Exception as exc:  # pragma: no cover - report generation is best effort
            report.artifacts["report_error"] = str(exc)
