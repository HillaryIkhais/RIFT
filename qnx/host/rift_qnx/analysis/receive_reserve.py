"""Receive Reserve Contract analysis.

Implements the documented invariant:

    minimum_receive_blocked_workers >= 1

during an active request interval. A zero receive-worker count during idle
periods is NOT automatically a failure; the detector requires active request
submission and at least one client entering SEND-blocked state.

Failure classifications produced:
  - RECEIVE_RESERVE_EXHAUSTED
  - CLIENT_SEND_BLOCKING
  - POOL_MAX_EXHAUSTED
  - HANDLER_BLOCKING   (only when trace/instrumentation supports it)
  - RESPONSE_BUDGET_BREACH
  - INSUFFICIENT_TRACE (never silently PASS)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from ..adapters.traceprinter import (
    TraceEvent, NormalizedTrace, thread_events, comm_events,
    THREAD_STATES, TERMINAL_STATES,
)

RECEIVE = "RECEIVE"
SEND = "SEND"
REPLY = "REPLY"
RUNNING = "RUNNING"
READY = "READY"


@dataclass
class ReserveInterval:
    """A contiguous interval where the receive reserve was at a given level."""
    start_us: int
    end_us: int
    reserve_count: int
    workers_in_receive: List[int]


@dataclass
class Violation:
    classification: str
    start_us: int
    end_us: int
    duration_us: int
    threads: List[int]
    processes: List[int]
    evidence: Dict[str, object]
    description: str


@dataclass
class ReceiveReserveResult:
    passed: bool
    classification: Optional[str]
    violations: List[Violation] = field(default_factory=list)
    reserve_history: List[ReserveInterval] = field(default_factory=list)
    min_reserve: int = 0
    max_workers_observed: int = 0
    send_blocked_clients: List[int] = field(default_factory=list)
    insufficient: bool = False
    insufficient_reason: str = ""
    details: Dict[str, object] = field(default_factory=dict)


class ReceiveReserveContract:
    """Evaluates the receive-reserve invariant against a normalized trace.

    The detector is explicit and deterministic: no LLM in the verdict path.
    """

    def __init__(
        self,
        target_pid: int,
        worker_tids: List[int],
        client_pids: Optional[List[int]] = None,
        client_tids: Optional[List[int]] = None,
        pool_maximum: Optional[int] = None,
        diagnostic_budget_us: int = 50_000,         # 50 ms expressed in microseconds
        response_budget_ns: Optional[int] = None,
    ):
        self.target_pid = target_pid
        self.worker_tids: Set[int] = set(worker_tids)
        self.client_pids: Set[int] = set(client_pids or [])
        self.client_tids: Set[int] = set(client_tids or [])
        self.pool_maximum = pool_maximum
        self.diagnostic_budget_us = diagnostic_budget_us
        self.response_budget_ns = response_budget_ns

    # ------------------------------------------------------------------ #
    # Public evaluation
    # ------------------------------------------------------------------ #
    def evaluate(self, trace: NormalizedTrace) -> ReceiveReserveResult:
        """Run the full receive-reserve contract over the trace."""
        result = ReceiveReserveResult(
            passed=False,
            classification=None,
        )

        if self._insufficient(trace):
            result.insufficient = True
            result.insufficient_reason = (
                "cannot establish target PID, worker threads, client threads, "
                "or required event sequence"
            )
            result.classification = "INSUFFICIENT_TRACE"
            result.passed = False
            return result

        # Every verdict in this contract compares durations against a
        # budget expressed in wall-clock time. If the trace does not carry a
        # known time base (for example a cycle-stamped trace whose header
        # lacks TRACE_CYCLES_PER_SEC), no duration can be trusted, so the
        # contract reports insufficient evidence instead of a fabricated
        # number.
        if not getattr(trace, "time_base_known", True):
            result.insufficient = True
            result.insufficient_reason = (
                "trace timestamps have no known time base "
                "(TRACE_CYCLES_PER_SEC missing from the trace header); "
                "durations cannot be compared against the diagnostic budget"
            )
            result.classification = "INSUFFICIENT_TRACE"
            result.passed = False
            result.details["time_unit"] = getattr(trace, "time_unit", "unknown")
            return result

        tevents = sorted(thread_events(trace), key=lambda e: e.timestamp_us)
        cevents = sorted(comm_events(trace), key=lambda e: e.timestamp_us)

        # Build per-worker state timeline over the target process.
        worker_state = self._worker_state_timeline(tevents)
        if not worker_state:
            result.insufficient = True
            result.insufficient_reason = "no worker state transitions observed"
            result.classification = "INSUFFICIENT_TRACE"
            return result

        # Receive reserve over time.
        trace_end = max((e.timestamp_us for e in trace.events), default=0)
        reserve_intervals = self._receive_reserve_intervals(worker_state, end_ts=trace_end)
        result.reserve_history = reserve_intervals

        # Active request interval: window where clients are submitting requests
        # (SND_MESSAGE from client threads to the target).
        active_window = self._active_request_window(cevents, tevents)
        result.details["active_request_window_us"] = {
            "start": active_window[0],
            "end": active_window[1],
        }

        # The reserve level that matters is the one in force while requests
        # are outstanding; the start-up ramp-up before the first request is
        # reported separately.
        start_win, end_win = active_window
        active_intervals = [
            iv for iv in reserve_intervals
            if end_win >= iv.start_us and start_win <= iv.end_us
        ]
        if active_intervals:
            result.min_reserve = min(i.reserve_count for i in active_intervals)
        elif reserve_intervals:
            result.min_reserve = min(i.reserve_count for i in reserve_intervals)
        result.details["min_reserve_whole_trace"] = (
            min((i.reserve_count for i in reserve_intervals), default=0)
        )

        # Max worker count observed (for POOL_MAX_EXHAUSTED).
        result.max_workers_observed = max(
            (len(s) for s in worker_state.values()), default=0
        )

        # A PASS verdict requires evidence that the invariant was actually
        # exercised under load. Without client request activity the trace
        # cannot distinguish "the reserve held" from "nothing was happening",
        # so the result is INSUFFICIENT_TRACE rather than a false green.
        if active_window[1] <= active_window[0]:
            result.insufficient = True
            result.insufficient_reason = (
                "no client request activity observed; the receive-reserve "
                "contract cannot be evaluated under load"
            )
            result.classification = "INSUFFICIENT_TRACE"
            result.passed = False
            result.details.update({
                "target_pid": self.target_pid,
                "worker_tids": sorted(self.worker_tids),
                "client_tids": sorted(self.client_tids),
                "pool_maximum": self.pool_maximum,
                "min_reserve": result.min_reserve,
                "max_workers_observed": result.max_workers_observed,
                "violation_count": 0,
            })
            return result

        violations: List[Violation] = []

        # 1. RECEIVE_RESERVE_EXHAUSTED: reserve hits zero during active load.
        reserve_viol = self._check_reserve_exhaustion(
            reserve_intervals, active_window, worker_state
        )
        if reserve_viol:
            violations.append(reserve_viol)

        # 2. CLIENT_SEND_BLOCKING: relevant clients enter SEND while waiting.
        send_viol = self._check_send_blocking(tevents, active_window, trace_end)
        if send_viol:
            violations.append(send_viol)
            result.send_blocked_clients = send_viol.threads

        # 3. POOL_MAX_EXHAUSTED: worker count reaches configured maximum while
        #    requests remain outstanding.
        max_viol = self._check_pool_max(worker_state, active_window)
        if max_viol:
            violations.append(max_viol)

        # 4. HANDLER_BLOCKING: workers spend excessive time in blocking states
        #    during a measured handler interval. Only when trace supports it.
        handler_viol = self._check_handler_blocking(worker_state)
        if handler_viol:
            violations.append(handler_viol)

        # 5. RESPONSE_BUDGET_BREACH: client response time exceeds budget.
        if self.response_budget_ns is not None:
            budget_viol = self._check_response_budget(tevents)
            if budget_viol:
                violations.append(budget_viol)

        result.violations = violations

        # Determine overall classification (primary = most severe observed).
        if not violations:
            result.passed = True
            result.classification = "PASS"
        else:
            result.passed = False
            result.classification = violations[0].classification

        result.details = {
            "target_pid": self.target_pid,
            "worker_tids": sorted(self.worker_tids),
            "client_tids": sorted(self.client_tids),
            "pool_maximum": self.pool_maximum,
            "min_reserve": result.min_reserve,
            "max_workers_observed": result.max_workers_observed,
            "violation_count": len(violations),
        }
        return result

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #
    def _insufficient(self, trace: NormalizedTrace) -> bool:
        if trace.event_count == 0:
            return True
        pids = {e.pid for e in trace.events if e.pid is not None}
        tids = {e.tid for e in trace.events if e.tid is not None}
        if self.target_pid not in pids:
            return True
        if self.worker_tids and not (self.worker_tids & tids):
            return True
        # Client threads are optional: an idle system has no client activity.
        return False

    def _worker_state_timeline(
        self, tevents: List[TraceEvent]
    ) -> Dict[int, List[Tuple[int, str]]]:
        """Map worker tid -> sorted list of (timestamp_us, state)."""
        timeline: Dict[int, List[Tuple[int, str]]] = {}
        for e in tevents:
            if e.pid != self.target_pid:
                continue
            if e.tid is None or e.tid not in self.worker_tids:
                continue
            if e.state is None:
                continue
            state = e.state.upper()
            if state not in THREAD_STATES and state not in TERMINAL_STATES:
                continue
            timeline.setdefault(e.tid, []).append((e.timestamp_us, state))
        for tid in timeline:
            timeline[tid].sort()
        return timeline

    def _receive_reserve_intervals(
        self, worker_state: Dict[int, List[Tuple[int, str]]], end_ts: int = 0
    ) -> List[ReserveInterval]:
        """Compute contiguous intervals of receive-reserve count over time.

        The reserve level produced by the changes at timestamp T holds for the
        whole interval [T, next_change). Each interval is emitted with the
        level that was actually in force during it, so a transient zero-reserve
        window is recorded even when the reserve recovers immediately after.
        """
        # Merge all worker state-change events into a single timeline.
        changes: List[Tuple[int, int, str]] = []  # (ts, tid, state)
        for tid, entries in worker_state.items():
            for ts, state in entries:
                changes.append((ts, tid, state))
        changes.sort()

        # Group changes by timestamp.
        by_ts: Dict[int, List[Tuple[int, str]]] = {}
        for ts, tid, state in changes:
            by_ts.setdefault(ts, []).append((tid, state))

        current: Dict[int, str] = {}  # tid -> current state
        intervals: List[ReserveInterval] = []
        distinct_ts = sorted(by_ts)

        # The level in force *before* the first change has no interval of its
        # own: workers are not yet known to be in RECEIVE.
        level = 0
        workers_in_receive: List[int] = []
        prev_ts: Optional[int] = None

        for ts in distinct_ts:
            # Close the interval that ran up to this timestamp.
            if prev_ts is not None and ts > prev_ts:
                intervals.append(ReserveInterval(
                    start_us=prev_ts,
                    end_us=ts,
                    reserve_count=level,
                    workers_in_receive=list(workers_in_receive),
                ))

            # Apply every change at this timestamp.
            for tid, state in by_ts[ts]:
                current[tid] = state

            level = sum(1 for s in current.values() if s == RECEIVE)
            workers_in_receive = [t for t, s in current.items() if s == RECEIVE]
            prev_ts = ts

        # Close the final interval at the end of the trace.
        if prev_ts is not None:
            final_end = end_ts if end_ts > prev_ts else prev_ts
            intervals.append(ReserveInterval(
                start_us=prev_ts,
                end_us=final_end,
                reserve_count=level,
                workers_in_receive=list(workers_in_receive),
            ))
        return intervals

    def _is_client(self, e: TraceEvent) -> bool:
        """True when an event belongs to a known client process or thread."""
        if self.client_pids and e.pid in self.client_pids:
            return True
        if self.client_tids and e.tid in self.client_tids:
            return True
        return False

    def _active_request_window(
        self, cevents: List[TraceEvent], tevents: List[TraceEvent]
    ) -> Tuple[int, int]:
        """Window where clients are actively submitting requests to the target.

        Derived from the client threads' own state transitions (SEND ->
        REPLY -> RUNNING) and, when present, from the communication class
        events (SND_MESSAGE / REPLY_MESSAGE). The window is the span in which
        requests were outstanding, not a wall-clock measurement of client
        latency.
        """
        starts: List[int] = []
        ends: List[int] = []
        for e in tevents:
            if not self._is_client(e):
                continue
            if e.state == SEND:
                starts.append(e.timestamp_us)
            elif e.state in (REPLY, RUNNING, READY, RECEIVE):
                ends.append(e.timestamp_us)
        for e in cevents:
            if not self._is_client(e):
                continue
            if e.event == "SND_MESSAGE":
                starts.append(e.timestamp_us)
            elif e.event == "REPLY_MESSAGE":
                ends.append(e.timestamp_us)
        if not starts:
            return (0, 0)
        start = min(starts)
        end = max(ends) if ends else max(starts)
        # The active window extends at least to the last request submission.
        end = max(end, max(starts))
        return (start, end)

    def _check_reserve_exhaustion(
        self,
        intervals: List[ReserveInterval],
        active_window: Tuple[int, int],
        worker_state: Dict[int, List[Tuple[int, str]]],
    ) -> Optional[Violation]:
        start_win, end_win = active_window
        zero_threads: List[int] = []
        total_duration = 0
        violation_start: Optional[int] = None
        violation_end: Optional[int] = None

        for iv in intervals:
            in_active = iv.end_us >= start_win and iv.start_us <= end_win
            if iv.reserve_count == 0 and in_active:
                dur = iv.end_us - iv.start_us
                total_duration += dur
                zero_threads = iv.workers_in_receive or []
                if violation_start is None:
                    violation_start = iv.start_us
                violation_end = iv.end_us

        if total_duration == 0:
            return None

        # Persists beyond diagnostic budget => violation.
        if total_duration > self.diagnostic_budget_us:
            return Violation(
                classification="RECEIVE_RESERVE_EXHAUSTED",
                start_us=violation_start or 0,
                end_us=violation_end or 0,
                duration_us=total_duration,
                threads=zero_threads,
                processes=[self.target_pid],
                evidence={
                    "min_reserve": 0,
                    "active_window_us": [start_win, end_win],
                    "zero_reserve_duration_us": total_duration,
                    "diagnostic_budget_us": self.diagnostic_budget_us,
                    "worker_state": {k: v[-1] if v else None for k, v in worker_state.items()},
                },
                description=(
                    f"Resource manager had zero receive-blocked workers for "
                    f"{total_duration / 1_000:.1f} ms during active request "
                    f"interval (budget {self.diagnostic_budget_us / 1_000:.1f} ms)."
                ),
            )
        return None

    def _check_send_blocking(
        self, tevents: List[TraceEvent], active_window: Tuple[int, int],
        trace_end: int = 0,
    ) -> Optional[Violation]:
        """Client threads stuck in the SEND state while the server cannot accept.

        A client thread is SEND-blocked whenever its message has been sent but
        not yet received by the server. Brief SEND intervals are normal (the
        message waits in the channel queue for the next available worker); only
        a SEND interval that exceeds the diagnostic budget indicates that the
        server could not accept the request at all.
        """
        start_win, end_win = active_window
        blocked: Dict[int, List[Tuple[int, int]]] = {}  # tid -> [(start, end)]
        current_send: Dict[int, int] = {}  # tid -> send start ts

        for e in tevents:
            if not self._is_client(e):
                continue
            if e.tid is None:
                continue
            if e.tid in self.worker_tids:
                continue  # workers' own SEND states belong to RM internal logic
            if e.state == SEND:
                if e.tid not in current_send:
                    current_send[e.tid] = e.timestamp_us
            elif e.state in (RECEIVE, REPLY, RUNNING, READY):
                if e.tid in current_send:
                    blocked.setdefault(e.tid, []).append(
                        (current_send.pop(e.tid), e.timestamp_us)
                    )

        # Close any still-open sends at the end of the trace.
        close_ts = max(trace_end, end_win)
        for tid, start_ts in current_send.items():
            blocked.setdefault(tid, []).append((start_ts, max(close_ts, start_ts)))

        if not blocked:
            return None

        # Only threads that spent longer than the budget in SEND are
        # evidence of starvation; the rest is normal queueing.
        per_thread_total = {
            tid: sum((end - start) for start, end in intervals)
            for tid, intervals in blocked.items()
        }
        affected = {
            tid: intervals for tid, intervals in blocked.items()
            if per_thread_total[tid] > self.diagnostic_budget_us
        }
        if not affected:
            return None

        total_threads = sorted(affected)
        max_duration = max(per_thread_total[t] for t in total_threads)
        total_duration = sum(per_thread_total[t] for t in total_threads)
        return Violation(
            classification="CLIENT_SEND_BLOCKING",
            start_us=start_win,
            end_us=end_win,
            duration_us=max_duration,
            threads=total_threads,
            processes=list(self.client_pids) if self.client_pids else [],
            evidence={
                "client_send_intervals_us": {
                    str(t): affected[t] for t in total_threads
                },
                "per_thread_send_blocked_us": {
                    str(t): per_thread_total[t] for t in total_threads
                },
                "max_send_blocked_us": max_duration,
                "total_send_blocked_duration_us": total_duration,
                "diagnostic_budget_us": self.diagnostic_budget_us,
                "active_window_us": [start_win, end_win],
            },
            description=(
                f"{len(total_threads)} client thread(s) were SEND-blocked for "
                f"up to {max_duration / 1_000:.1f} ms (budget "
                f"{self.diagnostic_budget_us / 1_000:.1f} ms) during the "
                f"active request interval."
            ),
        )

    def _check_pool_max(
        self, worker_state: Dict[int, List[Tuple[int, str]]], active_window: Tuple[int, int]
    ) -> Optional[Violation]:
        """Pool exhaustion: every pool worker busy while requests are outstanding.

        Having as many threads as the configured maximum is not itself a
        violation — that is the normal steady state of a saturated pool. The
        violation is that *all* observed workers are busy (none is waiting in
        RECEIVE) while requests are still outstanding. If the trace does not
        show at least as many worker threads as the configured maximum, the
        condition cannot be established and no violation is reported.
        """
        if self.pool_maximum is None:
            return None
        start_win, end_win = active_window
        observed = len(worker_state)
        if observed < self.pool_maximum:
            # We cannot see the whole pool, so we cannot claim it was
            # exhausted.
            return None

        peak_busy = 0
        peak_ts = 0

        # Replay the worker states over time and count how many workers are
        # simultaneously *not* waiting in RECEIVE.
        current: Dict[int, str] = {}
        changes: List[Tuple[int, int, str]] = []
        for tid, entries in worker_state.items():
            for ts, state in entries:
                changes.append((ts, tid, state))
        changes.sort()
        by_ts: Dict[int, List[Tuple[int, str]]] = {}
        for ts, tid, state in changes:
            by_ts.setdefault(ts, []).append((tid, state))

        for ts in sorted(by_ts):
            for tid, state in by_ts[ts]:
                current[tid] = state
            if not (start_win <= ts <= end_win):
                continue
            busy = sum(1 for s in current.values() if s != RECEIVE)
            if busy > peak_busy:
                peak_busy = busy
                peak_ts = ts

        if peak_busy >= self.pool_maximum and end_win > start_win:
            return Violation(
                classification="POOL_MAX_EXHAUSTED",
                start_us=peak_ts,
                end_us=end_win,
                duration_us=end_win - peak_ts,
                threads=sorted(self.worker_tids),
                processes=[self.target_pid],
                evidence={
                    "pool_maximum": self.pool_maximum,
                    "peak_busy_workers": peak_busy,
                    "observed_worker_threads": observed,
                    "active_window_us": [start_win, end_win],
                },
                description=(
                    f"All {self.pool_maximum} pool worker(s) were busy while "
                    f"requests remained outstanding."
                ),
            )
        return None

    def _check_handler_blocking(
        self, worker_state: Dict[int, List[Tuple[int, str]]]
    ) -> Optional[Violation]:
        """Flag workers blocking excessively inside the handler.

        A worker that leaves RECEIVE to run a handler and then parks in a
        blocking state (NANOSLEEP/MUTEX/WAITPAGE) for a long stretch is
        consistent with a blocking handler: the pool worker is occupied while
        the operation completes. The duration measured is the time the worker
        spent in the blocking state, not the time since it was last idle.
        """
        blocking_states = {"NANOSLEEP", "MUTEX", "WAITPAGE"}
        long_block_us = 100_000  # 100 ms expressed in microseconds
        flagged: Dict[int, int] = {}
        for tid, entries in worker_state.items():
            for i in range(len(entries) - 1):
                ts, state = entries[i]
                if state not in blocking_states:
                    continue
                nts, nstate = entries[i + 1]
                dur = nts - ts
                if dur > long_block_us:
                    flagged[tid] = max(flagged.get(tid, 0), dur)
        if not flagged:
            return None
        return Violation(
            classification="HANDLER_BLOCKING",
            start_us=0,
            end_us=0,
            duration_us=max(flagged.values()),
            threads=sorted(flagged),
            processes=[self.target_pid],
            evidence={
                "blocking_states": sorted(blocking_states),
                "threshold_us": long_block_us,
                "flagged_workers": sorted(flagged),
                "blocked_duration_us": {str(k): v for k, v in sorted(flagged.items())},
            },
            description=(
                f"Worker(s) {sorted(flagged)} spent up to "
                f"{max(flagged.values()) / 1_000:.1f} ms blocked inside the "
                f"handler, consistent with a blocking handler."
            ),
        )

    def _check_response_budget(self, tevents: List[TraceEvent]) -> Optional[Violation]:
        """Client completion latency versus the configured budget.

        Measured from the client thread's own kernel state transitions:
        SEND (request submitted) -> REPLY (server accepted, client waiting for
        the reply) -> RUNNING/READY (reply delivered). The completion latency
        is therefore the kernel-observed turnaround time, not a wall-clock
        guess made by the client.
        """
        if self.response_budget_ns is None:
            return None

        pending: Dict[int, int] = {}      # client tid -> send timestamp
        awaiting: Dict[int, int] = {}     # client tid -> reply-sent timestamp
        breaches: List[Tuple[int, int, int]] = []  # (tid, send_ts, done_ts)

        for e in tevents:
            if not self._is_client(e) or e.tid is None:
                continue
            tid = e.tid
            if e.state == SEND:
                pending[tid] = e.timestamp_us
                awaiting.pop(tid, None)
            elif e.state == REPLY:
                if tid in pending:
                    awaiting[tid] = e.timestamp_us
            elif e.state in (RUNNING, READY, RECEIVE):
                if tid in pending:
                    send_ts = pending.pop(tid)
                    awaiting.pop(tid, None)
                    latency_us = e.timestamp_us - send_ts
                    if latency_us * 1000 > self.response_budget_ns:
                        breaches.append((tid, send_ts, e.timestamp_us))

        if not breaches:
            return None
        max_latency_ns = max((done - send) * 1000 for _, send, done in breaches)
        return Violation(
            classification="RESPONSE_BUDGET_BREACH",
            start_us=min(s for _, s, _ in breaches),
            end_us=max(d for _, _, d in breaches),
            duration_us=max(d - s for _, s, d in breaches),
            threads=[t for t, _, _ in breaches],
            processes=list(self.client_pids) if self.client_pids else [],
            evidence={
                "response_budget_ns": self.response_budget_ns,
                "max_latency_ns": max_latency_ns,
                "breach_count": len(breaches),
                "breaches_us": [(s, d) for _, s, d in breaches],
            },
            description=(
                f"Client completion latency {max_latency_ns / 1_000_000:.1f} ms "
                f"exceeds budget {self.response_budget_ns / 1_000_000:.1f} ms "
                f"for {len(breaches)} request(s)."
            ),
        )
