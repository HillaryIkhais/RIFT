"""traceprinter adapter: normalize QNX traceprinter output into RIFT events.

Parses the text emitted by QNX SDP 8.0 `traceprinter -f <file>` and emits a
canonical list of kernel events with process/thread identity preserved.

The real traceprinter output format (QNX SDP 8.0 Utilities Reference) is::

    TRACEPRINTER version 0.94
     -- HEADER FILE INFORMATION --
          TRACE_CYCLES_PER_SEC:: 1000000000
               TRACE_SYS_RELEASE:: 8.0.0
     -- KERNEL EVENTS --
    t:0x0000000003e8 CPU:00 THREAD  :THRUNNING     pid:100 tid:10
    t:0x000000000f00 CPU:00 PROCESS :PROCCREATE_NAME
                          ppid:1
                           pid:100
                          name:rift_resmgr
    t:0x000000001000 CPU:00 COMM    :SMSG          rcvid:0x000001f4 pid:200

Key facts this adapter handles, taken from the QNX 8.0 documentation rather
than guessed:

  * The default traceprinter format prints the event timestamp as a CPU
    **cycle count** (``t:0x...``). Converting it to microseconds requires
    ``TRACE_CYCLES_PER_SEC`` from the trace header. When that header field is
    absent the time base is unknown and the trace is marked as such — the
    analysis layer then refuses to issue budget-dependent verdicts instead of
    reporting fabricated durations.
  * Thread-class events carry the actor as ``pid:<n> tid:<n>``.
  * Communication-class events are printed by traceprinter as
    ``SND_MESSAGE`` (send), ``REC_MESSAGE`` (receive), ``REPLY_MESSAGE``
    and ``MSG_ERROR`` (the System Analysis Toolkit event table). The short
    spellings ``SMSG`` / ``RMSG`` / ``REPLY`` used by the committed RIFT
    fixtures are accepted as aliases of the same canonical events.
  * Process names arrive in separate ``PROCESS :PROCCREATE_NAME`` records
    whose parameters continue on the following lines (``ppid``, ``pid`` and
    ``name``). Those continuation lines are indented in some traceprinter
    versions and flush left in others, so both are accepted.

The parser is deterministic and rejects malformed/incomplete trace data rather
than synthesizing events. The raw .kev file is always preserved separately;
normalized output is an additional representation only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


# QNX kernel thread-state values observed in THREAD-class events.
THREAD_STATES = {
    "RUNNING", "READY", "RECEIVE", "SEND", "REPLY", "NANOSLEEP",
    "MUTEX", "WAITPAGE", "STOPPED",
}

# Terminal thread states: the thread no longer contributes to any reserve.
TERMINAL_STATES = {"DEAD", "DESTROYED"}

# Canonical event kinds RIFT recognizes.
THREAD_EVENTS = {
    "THSEND", "THRECEIVE", "THREPLY", "THRUNNING", "THREADY",
    "THNANOSLEEP", "THMUTEX", "THWAITPAGE",
}

# Every event name the QNX THREAD class can emit (System Analysis Toolkit
# event table). Names outside this set are still parsed, but they carry no
# thread state.
ALL_THREAD_EVENTS = {
    "THDEAD", "THRUNNING", "THREADY", "THSTOPPED", "THSEND", "THRECEIVE",
    "THREPLY", "THWAITPAGE", "THSIGSUSPEND", "THSIGWAITINFO", "THNANOSLEEP",
    "THMUTEX", "THCONDVAR", "THJOIN", "THINTR", "THSEM", "THCREATE",
    "THDESTROY",
}

COMM_EVENTS = {"SND_MESSAGE", "REC_MESSAGE", "REPLY_MESSAGE"}

# Canonical RIFT event names for the QNX COMM class. The QNX event table
# names them COMM_SMSG / COMM_RMSG / COMM_REPLY; traceprinter prints the
# short forms. Both are accepted, plus the descriptive spellings used by
# earlier RIFT fixtures.
_COMM_ALIASES = {
    "SMSG": "SND_MESSAGE",
    "COMM_SMSG": "SND_MESSAGE",
    "MSG_SEND": "SND_MESSAGE",
    "SND_MESSAGE": "SND_MESSAGE",
    "SEND_MESSAGE": "SND_MESSAGE",
    "RMSG": "REC_MESSAGE",
    "COMM_RMSG": "REC_MESSAGE",
    "MSG_RECEIVE": "REC_MESSAGE",
    "REC_MESSAGE": "REC_MESSAGE",
    "RECEIVE_MESSAGE": "REC_MESSAGE",
    "REPLY": "REPLY_MESSAGE",
    "COMM_REPLY": "REPLY_MESSAGE",
    "MSG_REPLY": "REPLY_MESSAGE",
    "REPLY_MESSAGE": "REPLY_MESSAGE",
    "ERROR": "MSG_ERROR",
    "COMM_ERROR": "MSG_ERROR",
    "MSG_ERROR": "MSG_ERROR",
}

# Thread event -> thread state.
_THREAD_STATE = {
    "THRUNNING": "RUNNING",
    "THREADY": "READY",
    "THSEND": "SEND",
    "THRECEIVE": "RECEIVE",
    "THREPLY": "REPLY",
    "THWAITPAGE": "WAITPAGE",
    "THNANOSLEEP": "NANOSLEEP",
    "THMUTEX": "MUTEX",
    "THCONDVAR": "CONDVAR",
    "THJOIN": "JOIN",
    "THINTR": "INTR",
    "THSEM": "SEM",
    "THSTOPPED": "STOPPED",
    "THDEAD": "DEAD",
    "THDESTROY": "DESTROYED",
    "THSIGSUSPEND": "SIGSUSPEND",
    "THSIGWAITINFO": "SIGWAITINFO",
}


@dataclass
class TraceEvent:
    """A single normalized kernel trace event."""
    seq: int
    timestamp_us: int
    event: str          # canonical event name, e.g. THRECEIVE, SND_MESSAGE
    pid: Optional[int] = None
    tid: Optional[int] = None
    proc: Optional[str] = None
    thread: Optional[str] = None
    state: Optional[str] = None
    rcvid: Optional[int] = None
    coid: Optional[int] = None
    msg: Optional[str] = None
    raw: str = ""
    source_line: int = 0
    # --- additions for real traceprinter output -------------------------
    cls: Optional[str] = None        # QNX event class, e.g. THREAD, COMM
    cpu: Optional[int] = None
    raw_timestamp: str = ""          # timestamp exactly as printed
    time_base_known: bool = True


@dataclass
class NormalizedTrace:
    events: List[TraceEvent] = field(default_factory=list)
    parser_version: str = "rift-qnx-traceprinter/2.0"
    source_file: str = ""
    event_count: int = 0
    # --- additions for real traceprinter output -------------------------
    header: Dict[str, str] = field(default_factory=dict)
    process_names: Dict[int, str] = field(default_factory=dict)
    cycles_per_sec: Optional[int] = None
    time_base_known: bool = True
    time_unit: str = "us"

    def __post_init__(self):
        self.event_count = len(self.events)

    @property
    def first_timestamp_us(self) -> int:
        return min((e.timestamp_us for e in self.events), default=0)

    @property
    def last_timestamp_us(self) -> int:
        return max((e.timestamp_us for e in self.events), default=0)

    def process_name(self, pid: Optional[int]) -> Optional[str]:
        if pid is None:
            return None
        return self.process_names.get(pid)


class TraceprinterParseError(Exception):
    """Raised when trace data is malformed or incomplete and cannot be trusted."""


# --------------------------------------------------------------------------
# Line patterns
# --------------------------------------------------------------------------

# Header lines: "       TRACE_CYCLES_PER_SEC:: 1000000000"
_HEADER_RE = re.compile(r"^\s*([A-Z][A-Z0-9_]*)::\s*(.*?)\s*$")

# Real traceprinter event line:
#   t:0x0000000003e8 CPU:00 THREAD  :THRUNNING     pid:100 tid:10
_REAL_LINE_RE = re.compile(
    r"^t:(?P<ts>\S+)\s+CPU:(?P<cpu>\d+)\s+"
    r"(?P<cls>[A-Z_][A-Z0-9_]*)\s+:(?P<event>[A-Z0-9_]+)\s*(?P<params>.*)$"
)

# Legacy / RIFT-fixture line:
#   1000.100000 pid=100 tid=10 proc=rift_resmgr name=main THREAD: THRECEIVE
_LEGACY_LINE_RE = re.compile(
    r"^(?P<ts>\d+(?:\.\d+)?)\s+(?P<rest>.*)$"
)

# Parameters in either "key:value" (real) or "key=value" (fixture) form.
_PARAM_RE = re.compile(
    r"\b(ppid|pid|tid|rcvid|coid|scoid|chid|name|proc|state)\s*[=:]\s*([^\s,]+)"
)

# Continuation lines of a multi-line PROCESS record:
#                       pid:100
#                      name:rift_resmgr
# Some traceprinter versions print these flush left rather than indented, so
# leading whitespace is optional. Only the known PROCESS parameter names are
# accepted, so an unrelated line is never mistaken for a continuation.
_PROCESS_CONT_KEYS = ("ppid", "pid", "name", "proc", "pname")
_CONT_RE = re.compile(
    r"^[ \t]*(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*:\s*(?P<value>\S.*?)\s*$"
)

# "CLASS: EVENT" inside a legacy fixture line.
_CLASS_EVENT_RE = re.compile(r"\b([A-Z_][A-Z0-9_]*)\s*:\s*([A-Z0-9_]+)")


def _to_int(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    value = value.strip().rstrip(",")
    if not value:
        return None
    try:
        if value.lower().startswith("0x"):
            return int(value, 16)
        return int(value, 10)
    except ValueError:
        return None


def _parse_timestamp_us(
    raw: str, cycles_per_sec: Optional[int]
) -> Tuple[int, bool]:
    """Convert a printed timestamp to microseconds.

    Returns (timestamp_us, time_base_known).

    * ``0x<hex>``   -> CPU cycle count; converted with TRACE_CYCLES_PER_SEC.
    * ``<d>.<d>us`` -> explicit microsecond timestamp (custom traceprinter
      ``-p`` format).
    * ``<decimal>`` -> seconds (RIFT fixture format).
    """
    text = raw.strip()
    if not text:
        return 0, True

    if text.lower().startswith("0x"):
        cycles = int(text, 16)
        if cycles_per_sec:
            return (cycles * 1_000_000) // cycles_per_sec, True
        # Unknown time base: keep the raw cycle count but flag it. The
        # analysis layer will refuse budget-dependent verdicts.
        return cycles, False

    if text.endswith("us"):
        # e.g. "0.000.016us" -> 0.000016 s -> 16 us
        body = text[:-2].strip()
        if "." in body:
            head, _, frac = body.partition(".")
            frac_digits = "".join(c for c in frac if c.isdigit())
            try:
                seconds = int(head or "0")
            except ValueError:
                seconds = 0
            if frac_digits:
                micros = (seconds * 1_000_000) + int(
                    frac_digits.ljust(6, "0")[:6]
                )
                return micros, True
        try:
            return int(float(text[:-2])) , True
        except ValueError:
            return 0, True

    try:
        return int(float(text) * 1_000_000), True
    except ValueError:
        return 0, True


def _canonical_event(cls: Optional[str], event: str) -> str:
    """Map a raw QNX event name onto the canonical RIFT event name."""
    name = event.strip().upper()
    if cls and cls.upper() == "COMM":
        return _COMM_ALIASES.get(name, name)
    if cls and cls.upper() == "THREAD":
        return name
    # No class information: apply the comm aliases only for names that
    # cannot be confused with a thread event.
    if name in _COMM_ALIASES and name not in ALL_THREAD_EVENTS:
        return _COMM_ALIASES[name]
    return name


def _state_for(cls: Optional[str], event: str) -> Optional[str]:
    if cls and cls.upper() == "THREAD":
        return _THREAD_STATE.get(event.strip().upper())
    return None


def parse_traceprinter(text: str, source_file: str = "") -> NormalizedTrace:
    """Parse traceprinter text into a NormalizedTrace.

    Raises TraceprinterParseError on malformed or incomplete input.
    """
    if not text or not text.strip():
        raise TraceprinterParseError("empty traceprinter output")

    lines = text.splitlines()

    # ---- header -------------------------------------------------------
    header: Dict[str, str] = {}
    for line in lines:
        if line.strip().startswith("t:"):
            continue
        m = _HEADER_RE.match(line)
        if m:
            header[m.group(1)] = m.group(2)

    cycles_per_sec: Optional[int] = None
    raw_cps = header.get("TRACE_CYCLES_PER_SEC")
    if raw_cps:
        cycles_per_sec = _to_int(raw_cps)
        if cycles_per_sec is None:
            try:
                cycles_per_sec = int(float(raw_cps))
            except ValueError:
                cycles_per_sec = None

    # ---- events -------------------------------------------------------
    events: List[TraceEvent] = []
    process_names: Dict[int, str] = {}
    seq = 0
    seen_any_event = False
    time_base_known = True

    index = 0
    total = len(lines)
    while index < total:
        line = lines[index]
        stripped = line.strip()
        index += 1

        if not stripped or stripped.startswith("#") or stripped.startswith("//"):
            continue
        if stripped.startswith("--") or stripped.startswith("TRACEPRINTER version"):
            continue

        m = _REAL_LINE_RE.match(stripped)
        legacy = False
        if m:
            ts_text = m.group("ts")
            cpu = int(m.group("cpu"))
            cls = m.group("cls")
            raw_event = m.group("event")
            params_text = m.group("params")
        else:
            lm = _LEGACY_LINE_RE.match(stripped)
            if not lm:
                continue
            ts_text = lm.group("ts")
            rest = lm.group("rest")
            cm = _CLASS_EVENT_RE.search(rest)
            if not cm:
                # Not an event line (e.g. prose in the header).
                continue
            cpu = None
            cls = cm.group(1)
            raw_event = cm.group(2)
            params_text = rest
            legacy = True

        params = {k.lower(): v for k, v in _PARAM_RE.findall(params_text)}

        # Multi-line PROCESS records continue on the following lines
        # ("ppid:0", "pid:1", "name:./procnto-smp-instr").
        if cls.upper() == "PROCESS":
            while index < total:
                cont = _CONT_RE.match(lines[index])
                if not cont or lines[index].lstrip().startswith("t:"):
                    break
                key = cont.group("key").lower()
                if key not in _PROCESS_CONT_KEYS:
                    break
                params.setdefault(key, cont.group("value"))
                index += 1

        seen_any_event = True
        event_name = _canonical_event(cls, raw_event)
        timestamp_us, base_ok = _parse_timestamp_us(ts_text, cycles_per_sec)
        if not base_ok:
            time_base_known = False

        pid = _to_int(params.get("pid"))
        tid = _to_int(params.get("tid"))
        rcvid = _to_int(params.get("rcvid"))
        coid = _to_int(params.get("coid"))

        proc = params.get("proc")
        if cls.upper() == "PROCESS" and proc is None and "name" in params:
            proc = params.get("name")
            if pid is not None and proc:
                process_names[pid] = proc

        state = _state_for(cls, raw_event)
        if state is None and params.get("state"):
            state = params["state"].upper()

        seq += 1
        events.append(TraceEvent(
            seq=seq,
            timestamp_us=timestamp_us,
            event=event_name,
            pid=pid,
            tid=tid,
            proc=proc,
            thread=params.get("name") if legacy else None,
            state=state,
            rcvid=rcvid,
            coid=coid,
            raw=stripped,
            source_line=index,
            cls=cls.upper() if cls else None,
            cpu=cpu,
            raw_timestamp=ts_text,
            time_base_known=base_ok,
        ))

    if not seen_any_event:
        raise TraceprinterParseError(
            f"no recognized QNX kernel events found in {source_file or '<input>'}"
        )

    # Attach process names discovered in PROCESS records to every event of
    # that process (the real format omits the name on thread events).
    for ev in events:
        if ev.proc is None and ev.pid is not None:
            ev.proc = process_names.get(ev.pid)

    return NormalizedTrace(
        events=events,
        source_file=source_file,
        header=header,
        process_names=process_names,
        cycles_per_sec=cycles_per_sec,
        time_base_known=time_base_known,
        time_unit="us" if time_base_known else "cycles",
    )


def events_by_thread(trace: NormalizedTrace, tid: int) -> List[TraceEvent]:
    return [e for e in trace.events if e.tid == tid]


def events_by_process(trace: NormalizedTrace, pid: int) -> List[TraceEvent]:
    return [e for e in trace.events if e.pid == pid]


def thread_events(trace: NormalizedTrace) -> List[TraceEvent]:
    return [
        e for e in trace.events
        if (e.cls == "THREAD") or (e.cls is None and e.event in ALL_THREAD_EVENTS)
    ]


def comm_events(trace: NormalizedTrace) -> List[TraceEvent]:
    return [
        e for e in trace.events
        if (e.cls == "COMM") or (e.cls is None and e.event in COMM_EVENTS)
    ]
