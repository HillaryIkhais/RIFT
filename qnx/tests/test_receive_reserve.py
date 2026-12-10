"""Tests for the Receive Reserve Contract analysis.

These tests are adversarial on purpose: every one of them tries to make the
detector produce a green light it has not earned.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host"))

from rift_qnx.adapters.traceprinter import TraceEvent, NormalizedTrace
from rift_qnx.analysis.identity import discover_identity
from rift_qnx.analysis.receive_reserve import ReceiveReserveContract

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _trace(events):
    return NormalizedTrace(
        events=sorted(events, key=lambda e: e.timestamp_us),
        source_file="<test>",
    )


def _fixture(name):
    from rift_qnx.adapters.traceprinter import parse_traceprinter
    path = os.path.join(FIXTURES, name)
    with open(path) as fh:
        return parse_traceprinter(fh.read(), source_file=path)


def test_detects_receive_reserve_exhaustion_under_active_load():
    # Workers all in RECEIVE initially, then all leave to RUNNING/NANOSLEEP
    # while clients are SEND-blocked during an active request window.
    events = [
        # Workers enter RECEIVE.
        # Timestamps in microseconds spanning milliseconds so the budget is real.
        TraceEvent(1, 1_000_000, "THRECEIVE", 100, 10, "rift_resmgr", state="RECEIVE"),
        TraceEvent(2, 1_000_000, "THRECEIVE", 100, 11, "rift_resmgr", state="RECEIVE"),
        # Clients actively sending.
        TraceEvent(3, 1_001_000, "SND_MESSAGE", 200, 20, "load_client", rcvid=1),
        TraceEvent(4, 1_001_000, "SND_MESSAGE", 200, 21, "load_client", rcvid=2),
        # Workers leave RECEIVE -> reserve hits zero under active load.
        TraceEvent(5, 1_002_000, "THRUNNING", 100, 10, "rift_resmgr", state="RUNNING"),
        TraceEvent(6, 1_002_000, "THRUNNING", 100, 11, "rift_resmgr", state="RUNNING"),
        TraceEvent(7, 1_002_000, "THNANOSLEEP", 100, 10, "rift_resmgr", state="NANOSLEEP"),
        TraceEvent(8, 1_002_000, "THNANOSLEEP", 100, 11, "rift_resmgr", state="NANOSLEEP"),
        # Clients blocked in SEND (within the active window). The SEND state
        # is held for 1.5 ms, above the 1 ms diagnostic budget.
        TraceEvent(9, 1_003_000, "THSEND", 200, 20, "load_client", state="SEND"),
        TraceEvent(10, 1_003_000, "THSEND", 200, 21, "load_client", state="SEND"),
        # Replies close the window.
        TraceEvent(11, 1_004_000, "REPLY_MESSAGE", 200, 20, "load_client", rcvid=1),
        TraceEvent(12, 1_004_000, "REPLY_MESSAGE", 200, 21, "load_client", rcvid=2),
        TraceEvent(13, 1_004_500, "THREPLY", 200, 20, "load_client", state="REPLY"),
        TraceEvent(14, 1_004_500, "THREPLY", 200, 21, "load_client", state="REPLY"),
    ]
    trace = _trace(events)
    contract = ReceiveReserveContract(
        target_pid=100,
        worker_tids=[10, 11],
        client_tids=[20, 21],
        client_pids=[200],
        pool_maximum=4,
        diagnostic_budget_us=1000,  # 1 ms; zero reserve lasts 2 ms
    )
    result = contract.evaluate(trace)
    assert result.passed is False
    assert any(v.classification == "RECEIVE_RESERVE_EXHAUSTED" for v in result.violations), result.violations
    assert any(v.classification == "CLIENT_SEND_BLOCKING" for v in result.violations), result.violations
    assert result.min_reserve == 0


def test_idle_system_zero_reserve_is_not_a_violation():
    # Zero receive workers and no client activity. The detector must not
    # report a receive-reserve violation, but it also must not report PASS:
    # without load there is nothing to have held.
    events = [
        TraceEvent(1, 1000, "THRUNNING", 100, 10, "rift_resmgr", state="RUNNING"),
        TraceEvent(2, 1000, "THRUNNING", 100, 11, "rift_resmgr", state="RUNNING"),
    ]
    trace = _trace(events)
    contract = ReceiveReserveContract(
        target_pid=100, worker_tids=[10, 11],
        client_tids=[20], client_pids=[200],
    )
    result = contract.evaluate(trace)
    # No receive-reserve violation was raised.
    assert not any(
        v.classification == "RECEIVE_RESERVE_EXHAUSTED" for v in result.violations
    ), result.violations
    # And it did not silently become a green light either.
    assert result.passed is False
    assert result.classification == "INSUFFICIENT_TRACE"
    assert result.insufficient is True


def test_worker_events_without_client_activity_is_not_a_pass():
    """False-green guard: worker state transitions alone must not yield PASS."""
    events = [
        TraceEvent(1, 1_000_000, "THRECEIVE", 100, 10, "rift_resmgr", state="RECEIVE"),
        TraceEvent(2, 1_001_000, "THRECEIVE", 100, 11, "rift_resmgr", state="RECEIVE"),
        TraceEvent(3, 1_002_000, "THRUNNING", 100, 10, "rift_resmgr", state="RUNNING"),
    ]
    trace = _trace(events)
    contract = ReceiveReserveContract(
        target_pid=100, worker_tids=[10, 11],
        client_tids=[20], client_pids=[200],
    )
    result = contract.evaluate(trace)
    assert result.passed is False
    assert result.classification == "INSUFFICIENT_TRACE"


def test_transient_zero_reserve_window_is_detected():
    """The reserve dips to zero briefly and recovers; it must still be caught.

    This is the case the previous interval construction missed: it compared
    the level after applying a timestamp's changes against the level before,
    so every between-transition interval was dropped.
    """
    events = [
        TraceEvent(1, 1_000_000, "THRECEIVE", 100, 10, "rift_resmgr", state="RECEIVE"),
        TraceEvent(2, 1_000_000, "THRECEIVE", 100, 11, "rift_resmgr", state="RECEIVE"),
        TraceEvent(3, 1_001_000, "SND_MESSAGE", 200, 20, "load_client", rcvid=1),
        # Both workers leave RECEIVE -> reserve 0.
        TraceEvent(4, 1_002_000, "THRUNNING", 100, 10, "rift_resmgr", state="RUNNING"),
        TraceEvent(5, 1_002_000, "THRUNNING", 100, 11, "rift_resmgr", state="RUNNING"),
        # One worker returns to RECEIVE -> reserve recovers to 1.
        TraceEvent(6, 1_002_500, "THRECEIVE", 100, 11, "rift_resmgr", state="RECEIVE"),
        TraceEvent(7, 1_003_000, "THSEND", 200, 20, "load_client", state="SEND"),
        TraceEvent(8, 1_003_500, "REPLY_MESSAGE", 200, 20, "load_client", rcvid=1),
    ]
    trace = _trace(events)
    contract = ReceiveReserveContract(
        target_pid=100, worker_tids=[10, 11],
        client_tids=[20], client_pids=[200],
        diagnostic_budget_us=100,  # 100 us; the dip lasts 500 us
    )
    result = contract.evaluate(trace)
    assert result.passed is False
    assert any(
        v.classification == "RECEIVE_RESERVE_EXHAUSTED" for v in result.violations
    ), result.violations
    assert result.min_reserve == 0
    # The zero-reserve interval must be reported with its real duration.
    zero_iv = [
        iv for iv in result.reserve_history if iv.reserve_count == 0
    ]
    assert zero_iv, result.reserve_history
    assert zero_iv[0].end_us - zero_iv[0].start_us == 500


def test_does_not_attribute_another_process_threads_to_target():
    events = [
        TraceEvent(1, 1000, "THRECEIVE", 999, 10, "other", state="RECEIVE"),
        TraceEvent(2, 1000, "THSEND", 999, 10, "other", state="SEND"),
    ]
    trace = _trace(events)
    contract = ReceiveReserveContract(
        target_pid=100, worker_tids=[10], client_tids=[20], client_pids=[200],
    )
    result = contract.evaluate(trace)
    assert result.insufficient is True
    assert result.classification == "INSUFFICIENT_TRACE"


def test_insufficient_trace_never_silently_passes():
    events = []
    trace = _trace(events)
    contract = ReceiveReserveContract(
        target_pid=100, worker_tids=[10], client_tids=[20], client_pids=[200],
    )
    result = contract.evaluate(trace)
    assert result.insufficient is True
    assert result.classification == "INSUFFICIENT_TRACE"
    assert result.passed is False


def test_reserve_retained_passes():
    events = [
        TraceEvent(1, 1000, "THRECEIVE", 100, 10, "rift_resmgr", state="RECEIVE"),
        TraceEvent(2, 1000, "THRECEIVE", 100, 11, "rift_resmgr", state="RECEIVE"),
        TraceEvent(3, 1001, "SND_MESSAGE", 200, 20, "load_client", rcvid=1),
        TraceEvent(4, 1002, "THRUNNING", 100, 10, "rift_resmgr", state="RUNNING"),
        # Worker 11 stays in RECEIVE -> reserve retained.
        TraceEvent(5, 1003, "REPLY_MESSAGE", 200, 20, "load_client", rcvid=1),
    ]
    trace = _trace(events)
    contract = ReceiveReserveContract(
        target_pid=100, worker_tids=[10, 11],
        client_tids=[20], client_pids=[200],
    )
    result = contract.evaluate(trace)
    assert result.passed is True, result.violations
    assert result.classification == "PASS"


def test_unknown_time_base_is_insufficient_not_a_pass():
    """A cycle-stamped trace without TRACE_CYCLES_PER_SEC cannot be judged."""
    events = [
        TraceEvent(1, 1000, "THRECEIVE", 100, 10, "rift_resmgr", state="RECEIVE"),
        TraceEvent(2, 1001, "SND_MESSAGE", 200, 20, "load_client", rcvid=1),
        TraceEvent(3, 1002, "THRUNNING", 100, 10, "rift_resmgr", state="RUNNING"),
        TraceEvent(4, 1003, "REPLY_MESSAGE", 200, 20, "load_client", rcvid=1),
    ]
    trace = _trace(events)
    trace.time_base_known = False
    trace.time_unit = "cycles"
    contract = ReceiveReserveContract(
        target_pid=100, worker_tids=[10], client_tids=[20], client_pids=[200],
    )
    result = contract.evaluate(trace)
    assert result.passed is False
    assert result.classification == "INSUFFICIENT_TRACE"
    assert "time base" in result.insufficient_reason


def test_dead_worker_stops_counting_as_reserve():
    """A worker that dies must not keep the receive reserve alive."""
    events = [
        TraceEvent(1, 1_000_000, "THRECEIVE", 100, 10, "rift_resmgr", state="RECEIVE"),
        TraceEvent(2, 1_000_000, "THRECEIVE", 100, 11, "rift_resmgr", state="RECEIVE"),
        TraceEvent(3, 1_001_000, "SND_MESSAGE", 200, 20, "load_client", rcvid=1),
        TraceEvent(4, 1_002_000, "THDEAD", 100, 11, "rift_resmgr", state="DEAD"),
        TraceEvent(5, 1_003_000, "REPLY_MESSAGE", 200, 20, "load_client", rcvid=1),
    ]
    trace = _trace(events)
    contract = ReceiveReserveContract(
        target_pid=100, worker_tids=[10, 11], client_tids=[20], client_pids=[200],
        diagnostic_budget_us=100,
    )
    result = contract.evaluate(trace)
    # Worker 10 is still in RECEIVE, so the reserve is 1, not 0.
    assert result.min_reserve == 1
    assert not any(
        v.classification == "RECEIVE_RESERVE_EXHAUSTED" for v in result.violations
    ), result.violations


def test_blocking_fixture_reports_the_real_failure():
    """End-to-end over the blocking-handler fixture in real traceprinter format."""
    trace = _fixture("sample_blocking.traceprinter.txt")
    ident = discover_identity(trace)
    assert ident.target_pid == 100
    # The RM main thread (tid == pid) is not a pool worker.
    assert ident.worker_tids == [101, 102, 103, 104]
    contract = ReceiveReserveContract(
        target_pid=ident.target_pid,
        worker_tids=ident.worker_tids,
        client_pids=ident.client_pids,
        client_tids=ident.client_tids,
        pool_maximum=4,
        diagnostic_budget_us=50_000,
        response_budget_ns=100_000_000,
    )
    result = contract.evaluate(trace)
    assert result.passed is False
    assert result.classification == "RECEIVE_RESERVE_EXHAUSTED"
    assert result.min_reserve == 0
    classifications = [v.classification for v in result.violations]
    assert "CLIENT_SEND_BLOCKING" in classifications
    assert "POOL_MAX_EXHAUSTED" in classifications
    assert "HANDLER_BLOCKING" in classifications
    assert "RESPONSE_BUDGET_BREACH" in classifications
    # The measured durations are the ones in the trace, not placeholders.
    reserve_viol = result.violations[0]
    assert reserve_viol.duration_us == 248_100
    send_viol = [v for v in result.violations if v.classification == "CLIENT_SEND_BLOCKING"][0]
    assert send_viol.threads == [205]
    assert send_viol.duration_us == 246_400


def test_deferred_fixture_passes_the_same_contract():
    """The corrected design must pass the identical contract and workload."""
    trace = _fixture("sample_deferred.traceprinter.txt")
    ident = discover_identity(trace)
    contract = ReceiveReserveContract(
        target_pid=ident.target_pid,
        worker_tids=ident.worker_tids,
        client_pids=ident.client_pids,
        client_tids=ident.client_tids,
        pool_maximum=4,
        diagnostic_budget_us=50_000,
        response_budget_ns=200_000_000,
    )
    result = contract.evaluate(trace)
    assert result.passed is True, result.violations
    assert result.classification == "PASS"
    assert result.min_reserve >= 1
    assert result.send_blocked_clients == []


if __name__ == "__main__":
    test_detects_receive_reserve_exhaustion_under_active_load()
    test_idle_system_zero_reserve_is_not_a_violation()
    test_worker_events_without_client_activity_is_not_a_pass()
    test_transient_zero_reserve_window_is_detected()
    test_does_not_attribute_another_process_threads_to_target()
    test_insufficient_trace_never_silently_passes()
    test_reserve_retained_passes()
    test_unknown_time_base_is_insufficient_not_a_pass()
    test_dead_worker_stops_counting_as_reserve()
    test_blocking_fixture_reports_the_real_failure()
    test_deferred_fixture_passes_the_same_contract()
    print("test_receive_reserve: 11/11 pass")
