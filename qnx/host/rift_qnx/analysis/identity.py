"""Trace identity discovery.

Determines — from the trace itself — which process is the resource manager
under test, which threads are its workers, and which processes and threads are
the clients driving load against it.

Identity is a precondition for every verdict: without it, a receive-reserve
measurement cannot be attributed to the right process, so the analysis layer
refuses to decide (INSUFFICIENT_TRACE) rather than guessing.

Explicit identity recorded at capture time always wins over discovery; the
source of the identity is reported so a reader can tell which was used.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ..adapters.traceprinter import NormalizedTrace, thread_events, comm_events


@dataclass
class TraceIdentity:
    target_pid: Optional[int] = None
    worker_tids: List[int] = field(default_factory=list)
    client_pids: List[int] = field(default_factory=list)
    client_tids: List[int] = field(default_factory=list)
    source: str = "incomplete"          # explicit | manifest | trace | incomplete
    rm_process_name: str = ""
    notes: List[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.target_pid is not None and bool(self.worker_tids)

    def to_dict(self) -> Dict[str, object]:
        return {
            "target_pid": self.target_pid,
            "worker_tids": list(self.worker_tids),
            "client_pids": list(self.client_pids),
            "client_tids": list(self.client_tids),
            "source": self.source,
            "rm_process_name": self.rm_process_name,
            "notes": list(self.notes),
            "complete": self.complete,
        }


def _basename(name: str) -> str:
    return os.path.basename(name.strip())


def _name_matches(name: str, wanted: str) -> bool:
    if not name or not wanted:
        return False
    if name == wanted:
        return True
    return _basename(name) == _basename(wanted)


def discover_identity(
    trace: NormalizedTrace,
    rm_process_name: str = "rift_resmgr",
    target_pid: Optional[int] = None,
    worker_tids: Optional[List[int]] = None,
    client_pids: Optional[List[int]] = None,
    client_tids: Optional[List[int]] = None,
) -> TraceIdentity:
    """Resolve the identity of the resource manager and its clients."""
    ident = TraceIdentity(rm_process_name=rm_process_name)
    explicit = False

    # ---- process name map ---------------------------------------------
    names: Dict[int, str] = dict(getattr(trace, "process_names", {}) or {})
    for ev in trace.events:
        if ev.pid is not None and ev.proc:
            names.setdefault(ev.pid, ev.proc)

    # ---- target process -----------------------------------------------
    if target_pid is not None:
        ident.target_pid = target_pid
        explicit = True
    else:
        candidates = [
            pid for pid, name in names.items()
            if _name_matches(name, rm_process_name)
        ]
        if len(candidates) == 1:
            ident.target_pid = candidates[0]
        elif len(candidates) > 1:
            ident.notes.append(
                "ambiguous resource-manager processes in trace: "
                + ", ".join(f"{p}={names[p]}" for p in sorted(candidates))
                + "; specify --target-pid"
            )
        else:
            ident.notes.append(
                f"no process named {rm_process_name!r} found in the trace; "
                "specify --target-pid"
            )

    # ---- worker threads -----------------------------------------------
    rm_tids = sorted({
        e.tid for e in thread_events(trace)
        if e.pid is not None and e.tid is not None
        and (ident.target_pid is None or e.pid == ident.target_pid)
    })
    if worker_tids:
        ident.worker_tids = sorted(set(worker_tids))
        explicit = True
    elif ident.target_pid is not None:
        # In QNX the first thread of a process has the same id as the process
        # (tid == pid). That thread is the resource manager's main thread,
        # which blocks in thread_pool_start(); it is not a pool worker and
        # must not be counted as receive reserve, otherwise a blocked main
        # thread would mask the exhaustion of the worker pool.
        ident.worker_tids = [t for t in rm_tids if t != ident.target_pid]
        if len(ident.worker_tids) != len(rm_tids):
            ident.notes.append(
                "resource-manager main thread (tid == pid) excluded from the "
                "receive-reserve accounting"
            )
        if not ident.worker_tids:
            ident.notes.append(
                "no pool worker threads observed for the resource manager"
            )
    else:
        ident.notes.append("worker threads cannot be derived without a target PID")

    # ---- client processes ---------------------------------------------
    detected_client_pids = sorted({
        e.pid for e in comm_events(trace)
        if e.event == "SND_MESSAGE" and e.pid is not None
        and e.pid != ident.target_pid
    })
    # A client may also be visible only through thread-state transitions.
    for e in thread_events(trace):
        if e.pid is None or e.pid == ident.target_pid:
            continue
        if e.state == "SEND" and e.pid not in detected_client_pids:
            detected_client_pids.append(e.pid)
    detected_client_pids.sort()

    if client_pids:
        ident.client_pids = sorted(set(client_pids))
        explicit = True
    else:
        ident.client_pids = detected_client_pids

    detected_client_tids = sorted({
        e.tid for e in trace.events
        if e.tid is not None and e.pid in set(ident.client_pids)
    })
    if client_tids:
        ident.client_tids = sorted(set(client_tids))
        explicit = True
    else:
        ident.client_tids = detected_client_tids

    ident.source = "explicit" if explicit else ("trace" if ident.complete else "incomplete")
    return ident
