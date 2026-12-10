"""Tests for the QNX traceprinter parser adapter.

The fixtures are written in the format QNX SDP 8.0 `traceprinter -f <file>`
produces: a header block, cycle-stamped timestamps, `pid:`/`tid:` parameters
and multi-line PROCESS records.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host"))

from rift_qnx.adapters.traceprinter import (
    parse_traceprinter, TraceprinterParseError,
    thread_events, comm_events, events_by_process, events_by_thread,
)

FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures")
FIXTURE = os.path.join(FIXTURE_DIR, "sample_blocking.traceprinter.txt")
DEFERRED_FIXTURE = os.path.join(FIXTURE_DIR, "sample_deferred.traceprinter.txt")


def _parse(path=FIXTURE):
    with open(path) as fh:
        return parse_traceprinter(fh.read(), source_file=path)


def test_parse_real_traceprinter_output():
    trace = _parse()
    assert trace.event_count > 0
    assert trace.source_file == FIXTURE


def test_reads_the_trace_header():
    trace = _parse()
    assert trace.header.get("TRACE_SYS_RELEASE") == "8.0.0"
    assert trace.cycles_per_sec == 1_000_000_000
    assert trace.time_base_known is True
    assert trace.time_unit == "us"


def test_converts_cycle_timestamps_to_microseconds():
    trace = _parse()
    # The first worker enters RECEIVE 210 us into the trace.
    receives = [e for e in trace.events if e.event == "THRECEIVE"]
    assert receives
    assert min(e.timestamp_us for e in receives) == 210


def test_preserves_process_and_thread_identity():
    trace = _parse()
    rms = events_by_process(trace, 100)
    assert any(e.tid in (101, 102, 103, 104) for e in rms)
    clients = events_by_process(trace, 200)
    assert any(e.tid in (201, 202, 203, 204, 205) for e in clients)


def test_learns_process_names_from_process_records():
    trace = _parse()
    assert trace.process_names[100] == "rift_resmgr"
    assert trace.process_names[200] == "load_client"
    # The name is attached to the thread events of that process too.
    assert all(e.proc == "rift_resmgr" for e in events_by_process(trace, 100))


def test_identifies_thread_and_communication_events():
    trace = _parse()
    te = thread_events(trace)
    ce = comm_events(trace)
    assert any(e.event == "THSEND" for e in te)
    assert any(e.event == "THRECEIVE" for e in te)
    assert any(e.event == "SND_MESSAGE" for e in ce)
    assert any(e.event == "REPLY_MESSAGE" for e in ce)
    assert any(e.event == "REC_MESSAGE" for e in ce) or any(e.event == "RMSG" for e in ce)


def test_derives_thread_state_from_the_event_name():
    trace = _parse()
    by_tid = events_by_thread(trace, 101)
    states = {e.event: e.state for e in by_tid}
    assert states["THRECEIVE"] == "RECEIVE"
    assert states["THRUNNING"] == "RUNNING"
    assert states["THNANOSLEEP"] == "NANOSLEEP"


def test_communication_events_carry_the_rcvid():
    trace = _parse()
    sends = [e for e in comm_events(trace) if e.event == "SND_MESSAGE"]
    assert sends
    assert all(e.rcvid is not None for e in sends)
    assert all(e.pid == 200 for e in sends)


def test_deferred_fixture_parses():
    trace = _parse(DEFERRED_FIXTURE)
    assert trace.event_count > 0
    assert trace.process_names[100] == "rift_resmgr"


def test_rejects_empty_input():
    try:
        parse_traceprinter("", source_file="<empty>")
        assert False, "should have raised"
    except TraceprinterParseError:
        pass


def test_rejects_input_without_kernel_events():
    try:
        parse_traceprinter("just some random text\nno events here", source_file="<bad>")
        assert False, "should have raised"
    except TraceprinterParseError:
        pass


def test_cycle_trace_without_cycles_per_sec_has_unknown_time_base():
    text = (
        "t:0x0000000003e8 CPU:00 THREAD          :THRECEIVE"
        "           pid:100 tid:101\n"
    )
    trace = parse_traceprinter(text, source_file="<no-header>")
    assert trace.time_base_known is False
    assert trace.time_unit == "cycles"


if __name__ == "__main__":
    test_parse_real_traceprinter_output()
    test_reads_the_trace_header()
    test_converts_cycle_timestamps_to_microseconds()
    test_preserves_process_and_thread_identity()
    test_learns_process_names_from_process_records()
    test_identifies_thread_and_communication_events()
    test_derives_thread_state_from_the_event_name()
    test_communication_events_carry_the_rcvid()
    test_deferred_fixture_parses()
    test_rejects_empty_input()
    test_rejects_input_without_kernel_events()
    test_cycle_trace_without_cycles_per_sec_has_unknown_time_base()
    print("test_trace_parser: 12/12 pass")
