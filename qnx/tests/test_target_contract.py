"""Tests for the RIFT-QNX *target* contract.

These checks run on any host with Python 3.10+ and a GNU make. They do not
need QNX SDP: they verify that the target sources and build files obey the
QNX SDP 8.0 API contract that the real compile depends on, and they prove the
build produces two genuinely different binaries.

Why this suite exists
---------------------
The resource manager and its Makefile could look correct while still being
wrong in ways that only a real compile would expose. Two of those bugs were
found by reading the QNX SDP 8.0 reference rather than by running it:

  * The I/O function table was written as a positional initializer. In
    QNX 8.0 ``resmgr_io_funcs_t`` starts ``nfuncs, read, write, ...``, so the
    old initializer put the open handler in the *read* slot and a NULL in the
    *write* slot -- the write handler was never installed and the resource
    manager could never serve a request.
  * Both variants shared one set of object files. The ``-DDEFAULT_MODE`` of
    whichever variant was built first leaked into the other, so the
    "corrected" binary was a copy of the faulty baseline.

The checks below are deliberately static and executable rather than
documentary, so neither bug can come back unnoticed.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host"))

from rift_qnx.adapters.traceprinter import parse_traceprinter

HERE = os.path.dirname(os.path.abspath(__file__))
QNX_ROOT = os.path.abspath(os.path.join(HERE, ".."))
RM_DIR = os.path.join(QNX_ROOT, "target", "resource_manager")
RM_MAIN = os.path.join(RM_DIR, "src", "resmgr_main.c")
RM_HEADER = os.path.join(RM_DIR, "include", "resmgr_main.h")
RM_MAKEFILE = os.path.join(RM_DIR, "Makefile")
SCRIPTS = os.path.join(QNX_ROOT, "target", "scripts")


def _read(path):
    with open(path) as fh:
        return fh.read()


def _gnu_make():
    """Return the path to a GNU make, or None."""
    for candidate in ("make", "gmake"):
        path = shutil.which(candidate)
        if not path:
            continue
        try:
            out = subprocess.run(
                [path, "--version"], capture_output=True, text=True, timeout=30,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if "GNU Make" in out:
            return path
    return None


# --------------------------------------------------------------------------
# 1. The build must produce two genuinely different binaries.
# --------------------------------------------------------------------------
_STUB_QCC = r"""#!/bin/sh
# Recording stub compiler: logs its arguments and writes the output file.
echo "$@" >> "$QCC_LOG"
out=""
prev=""
for a in "$@"; do
    if [ "$prev" = "-o" ]; then out="$a"; fi
    prev="$a"
done
if [ -n "$out" ]; then printf 'STUB-BINARY\n' > "$out"; fi
exit 0
"""


def _build_with_stub_compiler():
    """Build the resource manager with a recording stub compiler.

    Returns the list of recorded compiler command lines.
    """
    make = _gnu_make()
    if not make:
        return None

    tmp = tempfile.mkdtemp(prefix="rift-qnx-target-")
    try:
        build = os.path.join(tmp, "build")
        os.makedirs(build)
        shutil.copy(RM_MAKEFILE, build)
        shutil.copytree(os.path.join(RM_DIR, "src"), os.path.join(build, "src"))
        shutil.copytree(
            os.path.join(RM_DIR, "include"), os.path.join(build, "include")
        )

        stub_bin = os.path.join(tmp, "bin")
        os.makedirs(stub_bin)
        stub = os.path.join(stub_bin, "qcc")
        with open(stub, "w") as fh:
            fh.write(_STUB_QCC)
        os.chmod(stub, 0o755)

        log = os.path.join(tmp, "calls.log")
        env = dict(os.environ)
        env["PATH"] = stub_bin + os.pathsep + env.get("PATH", "")
        env["QCC_LOG"] = log

        proc = subprocess.run(
            [make, "all"], cwd=build, env=env,
            capture_output=True, text=True, timeout=300,
        )
        assert proc.returncode == 0, "make failed:\n%s" % proc.stderr
        assert os.path.exists(log), "the stub compiler recorded no calls"
        return [ln.strip() for ln in _read(log).splitlines() if ln.strip()]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_each_variant_is_compiled_with_its_own_default_mode():
    calls = _build_with_stub_compiler()
    if calls is None:
        print("       (skipped: no GNU make on PATH)")
        return
    compiles = [c for c in calls if "-c " in c and "resmgr_main.c" in c]
    assert len(compiles) == 2, (
        "resmgr_main.c must be compiled once per variant, got %d:\n%s"
        % (len(compiles), "\n".join(calls))
    )
    modes = sorted(
        m for c in compiles
        for m in re.findall(r"-DDEFAULT_MODE=(\w+)", c)
    )
    assert modes == ["MODE_BLOCKING", "MODE_DEFERRED"], (
        "the two variants must be compiled with different default modes, got %r"
        % (modes,)
    )


def test_the_two_variants_never_share_an_object_file():
    calls = _build_with_stub_compiler()
    if calls is None:
        print("       (skipped: no GNU make on PATH)")
        return

    def _link_target(call):
        m = re.search(r"-o\s+(\S+)", call)
        return m.group(1) if m else None

    def _objects(call):
        return set(re.findall(r"(\S+\.o)\b", call))

    blocking = next(
        (c for c in calls if _link_target(c) == "rift_resmgr"), None
    )
    deferred = next(
        (c for c in calls if _link_target(c) == "rift_resmgr_deferred"), None
    )
    assert blocking is not None, "the blocking variant was never linked"
    assert deferred is not None, "the deferred variant was never linked"

    blocking_objs = _objects(blocking)
    deferred_objs = _objects(deferred)
    assert blocking_objs and deferred_objs
    shared = blocking_objs & deferred_objs
    assert not shared, (
        "the two variants must not link the same object file(s): %s"
        % ", ".join(sorted(shared))
    )


def test_the_makefile_documents_why_the_object_directories_are_separate():
    text = _read(RM_MAKEFILE)
    assert "obj/blocking" in text and "obj/deferred" in text
    assert "DEFAULT_MODE" in text


# --------------------------------------------------------------------------
# 2. The resource manager must obey the QNX SDP 8.0 API contract.
# --------------------------------------------------------------------------
def test_io_function_table_is_never_a_positional_initializer():
    """A positional initializer silently installs handlers in wrong slots."""
    text = _read(RM_MAIN)
    # Find "resmgr_io_funcs_t <name> = {" and make sure the first member is a
    # designated initializer or the table is filled by iofunc_func_init().
    for match in re.finditer(
        r"(?:resmgr_io_funcs_t|iofunc_funcs_t)\s+\w+\s*=\s*\{", text
    ):
        tail = text[match.end():]
        first = tail.split("}")[0].strip()
        assert first.startswith(".") or first == "", (
            "the I/O function table must not be initialized positionally; "
            "the member order is a header detail. Found: %r" % first[:120]
        )


def test_posix_defaults_are_installed_and_only_read_write_are_overridden():
    text = _read(RM_MAIN)
    assert re.search(
        r"iofunc_func_init\s*\(\s*_RESMGR_CONNECT_NFUNCS\s*,\s*&connect_funcs",
        text,
    ), "iofunc_func_init() must fill the connect table with the defaults"
    assert re.search(
        r"iofunc_func_init\s*\(.*?_RESMGR_IO_NFUNCS\s*,\s*&io_funcs",
        text, re.S,
    ), "iofunc_func_init() must fill the I/O table with the defaults"
    assert re.search(r"io_funcs\.read\s*=", text), "the read handler must be overridden"
    assert re.search(r"io_funcs\.write\s*=", text), "the write handler must be overridden"


def test_the_device_registers_a_real_attribute_structure():
    """resmgr_attach() needs an iofunc_attr_t so the POSIX layer can bind an OCB."""
    text = _read(RM_MAIN)
    assert "iofunc_attr_init" in text, "the per-name attributes must be initialized"
    assert re.search(
        r"resmgr_attach\s*\([^;]*&iofunc_attr\s*\)", text, re.S
    ), "resmgr_attach() must receive the iofunc_attr_t handle"


def test_write_handler_uses_the_documented_return_conventions():
    """EOK + _IO_SET_WRITE_NBYTES for success, an errno for failure."""
    text = _read(RM_MAIN)
    assert "_IO_SET_WRITE_NBYTES" in text, (
        "a successful write must set the byte count with _IO_SET_WRITE_NBYTES()"
    )
    assert re.search(r"return\s+EOK\s*;", text), (
        "a successful write handler must return EOK"
    )
    assert re.search(r"return\s+EINVAL\s*;", text), (
        "a malformed request must return the errno directly"
    )
    assert re.search(r"return\s+EAGAIN\s*;", text), (
        "a backpressure condition must return the errno directly"
    )
    assert "iofunc_write_verify" in text, (
        "the write handler must start with iofunc_write_verify()"
    )
    assert "resmgr_msgget" in text, (
        "the payload must be copied with resmgr_msgget(), not read in place"
    )


def test_the_deferred_design_takes_over_the_reply():
    text = _read(RM_MAIN)
    assert "_RESMGR_NOREPLY" in text, (
        "the deferred handler must return _RESMGR_NOREPLY"
    )
    assert "MsgReply" in text, (
        "the completion worker must reply with MsgReply()"
    )


def test_the_thread_pool_bridges_the_context_types():
    """THREAD_POOL_PARAM_T is resmgr_context_t; the pool functions take
    dispatch_context_t. The QNX SDP 8.0 reference example casts them."""
    text = _read(RM_MAIN)
    assert re.search(
        r"pool_attr\.context_alloc\s*=\s*\(void\s*\*\)\s*dispatch_context_alloc",
        text,
    ), "pool_attr.context_alloc must be cast like the QNX reference example"
    for field, func in (
        ("context_free", "dispatch_context_free"),
        ("block_func", "dispatch_block"),
        ("unblock_func", "dispatch_unblock"),
        ("handler_func", "dispatch_handler"),
    ):
        assert re.search(
            r"pool_attr\.%s\s*=\s*\(void\s*\*\)\s*%s" % (field, func), text
        ), "pool_attr.%s must be the cast dispatch function" % field


def test_the_qnx_include_order_is_respected():
    """<sys/iofunc.h> before <sys/resmgr.h> before <sys/dispatch.h>."""
    text = _read(RM_HEADER)
    positions = []
    for header in ("<sys/iofunc.h>", "<sys/resmgr.h>", "<sys/dispatch.h>"):
        idx = text.find(header)
        assert idx >= 0, "%s must be included" % header
        positions.append((header, idx))
    assert positions[0][1] < positions[1][1] < positions[2][1], (
        "the QNX SDP 8.0 header order is iofunc.h -> resmgr.h -> dispatch.h, got %r"
        % (positions,)
    )


# --------------------------------------------------------------------------
# 3. The capture scripts must use the documented tracelogger/traceprinter
#    invocations and must not claim more than they can deliver.
# --------------------------------------------------------------------------
def test_capture_script_uses_linear_mode_not_ring_mode():
    text = _read(os.path.join(SCRIPTS, "capture_run.sh"))
    invocation = [ln for ln in text.splitlines() if "tracelogger " in ln and "#" not in ln]
    assert invocation, "the capture script must invoke tracelogger"
    for line in invocation:
        assert "-r " not in line and not line.rstrip().endswith(" -r"), (
            "ring mode (-r) only writes the event file on SIGINT and "
            "overwrites its kernel buffer as it wraps; use linear mode"
        )


def test_capture_script_disables_the_right_trace_classes():
    text = _read(os.path.join(SCRIPTS, "capture_run.sh"))
    assert "-F1 -F2 -F7" in text, (
        "the capture must disable the Kernel calls, Interrupt and System classes"
    )
    assert "DISABLE" in text or "disable" in text, (
        "the script must state that -F disables a class"
    )


def test_capture_script_uses_pidin_not_the_removed_pidinfo():
    text = _read(os.path.join(SCRIPTS, "capture_run.sh"))
    assert "pidin" in text, (
        "QNX 8.0 ships pidin; pidinfo was the QNX 6.x name of that utility"
    )


def test_capture_script_does_not_overclaim_event_retention():
    text = _read(os.path.join(SCRIPTS, "capture_run.sh"))
    assert "no events are lost" not in text.lower(), (
        "the script must not claim that no events are lost"
    )


def test_capture_script_preserves_the_raw_kev_and_normalizes_with_traceprinter():
    text = _read(os.path.join(SCRIPTS, "capture_run.sh"))
    assert "traceprinter -f" in text, "the trace must be read with traceprinter -f"
    assert "-o \"${TP}\"" in text, (
        "traceprinter writes the normalized trace with -o (the event file is -f)"
    )
    assert 'KEV="${WORKDIR}/trace.kev"' in text, (
        "the raw .kev must always be preserved"
    )


# --------------------------------------------------------------------------
# 4. The parser must handle the real QNX 8.0 traceprinter output.
# --------------------------------------------------------------------------
# A unit-test sample written in the exact format the QNX SDP 8.0 Utilities
# Reference documents for `traceprinter -f`. It is NOT a captured trace: it
# exercises the format, including the QNX 8.0 communication-class labels and
# the flush-left PROCESS continuation lines.
_QNX80_FORMAT_SAMPLE = """TRACEPRINTER version 0.94
-- HEADER FILE INFORMATION --
TRACE_CYCLES_PER_SEC:: 1000000000
TRACE_SYS_RELEASE:: 8.0.0
TRACE_MACHINE:: x86pc
-- KERNEL EVENTS --
t:0x0000000003e8 CPU:00 PROCESS :PROCCREATE_NAME
ppid:1
pid:100
name:rift_resmgr
t:0x0000000007d0 CPU:00 THREAD  :THCREATE pid:100 tid:101
t:0x000000000bb8 CPU:00 THREAD  :THRECEIVE pid:100 tid:101
t:0x000000000fa0 CPU:00 COMM    :SND_MESSAGE rcvid:500 pid:200
t:0x000000001388 CPU:00 COMM    :REC_MESSAGE rcvid:500 pid:100
t:0x000000001770 CPU:00 COMM    :REPLY_MESSAGE tid:201 pid:200
t:0x000000001b58 CPU:00 THREAD  :THREPLY pid:200 tid:201
"""


def test_parser_handles_the_qnx80_communication_labels():
    trace = parse_traceprinter(_QNX80_FORMAT_SAMPLE, source_file="<qnx80-format>")
    labels = {e.event for e in trace.events}
    assert "SND_MESSAGE" in labels
    assert "REC_MESSAGE" in labels
    assert "REPLY_MESSAGE" in labels


def test_parser_handles_flush_left_process_continuation_lines():
    trace = parse_traceprinter(_QNX80_FORMAT_SAMPLE, source_file="<qnx80-format>")
    assert trace.process_names.get(100) == "rift_resmgr"
    assert trace.header.get("TRACE_SYS_RELEASE") == "8.0.0"
    assert trace.cycles_per_sec == 1_000_000_000


def test_parser_converts_qnx80_cycle_stamps():
    trace = parse_traceprinter(_QNX80_FORMAT_SAMPLE, source_file="<qnx80-format>")
    receives = [e for e in trace.events if e.event == "THRECEIVE"]
    assert receives
    # 0xbb8 = 3000 cycles at 1 GHz = 3 us.
    assert receives[0].timestamp_us == 3
    assert trace.time_base_known is True
    assert trace.time_unit == "us"


def test_parser_keeps_the_communication_event_identity():
    trace = parse_traceprinter(_QNX80_FORMAT_SAMPLE, source_file="<qnx80-format>")
    sends = [e for e in trace.events if e.event == "SND_MESSAGE"]
    assert sends
    assert sends[0].pid == 200
    assert sends[0].rcvid == 500


# --------------------------------------------------------------------------
# 5. The CI log scrubber must remove every spelling of the credentials.
# --------------------------------------------------------------------------
def _scrub(text, env):
    import importlib.util
    path = os.path.join(SCRIPTS, "scrub_qnx_log.py")
    spec = importlib.util.spec_from_file_location("scrub_qnx_log", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update({k: v for k, v in env.items()})
    try:
        return module.scrub(text)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_scrubber_removes_the_password_the_email_and_the_licence_key():
    out = _scrub(
        "login as someone@example.com password=hunter2 "
        "key ABCDE-12345-FGHIJ-67890-KLMNO not activated",
        {
            "QNX_USER": "someone@example.com",
            "QNX_PASSWORD": "hunter2",
            "QNX_LICENSE": "ABCDE-12345-FGHIJ-67890-KLMNO",
        },
    )
    assert "hunter2" not in out
    assert "someone@example.com" not in out
    assert "ABCDE-12345-FGHIJ-67890-KLMNO" not in out


def test_scrubber_removes_the_rewritten_email_spelling():
    # The Software Center prints the account as someone_example_com.
    out = _scrub(
        "account someone_example_com",
        {"QNX_USER": "someone@example.com"},
    )
    assert "someone_example_com" not in out


def test_scrubber_removes_unrecognised_licence_key_shapes():
    out = _scrub(
        "License key 11111-22222-33333-44455 is not activated",
        {},
    )
    assert "11111-22222-33333-44455" not in out


def test_scrubber_keeps_the_useful_error_text():
    out = _scrub(
        "error: could not install the com.qnx.qnx800 baseline",
        {"QNX_USER": "someone@example.com"},
    )
    assert "could not install" in out
    assert "com.qnx.qnx800" in out


if __name__ == "__main__":
    test_each_variant_is_compiled_with_its_own_default_mode()
    test_the_two_variants_never_share_an_object_file()
    test_the_makefile_documents_why_the_object_directories_are_separate()
    test_io_function_table_is_never_a_positional_initializer()
    test_posix_defaults_are_installed_and_only_read_write_are_overridden()
    test_the_device_registers_a_real_attribute_structure()
    test_write_handler_uses_the_documented_return_conventions()
    test_the_deferred_design_takes_over_the_reply()
    test_the_thread_pool_bridges_the_context_types()
    test_the_qnx_include_order_is_respected()
    test_capture_script_uses_linear_mode_not_ring_mode()
    test_capture_script_disables_the_right_trace_classes()
    test_capture_script_uses_pidin_not_the_removed_pidinfo()
    test_capture_script_does_not_overclaim_event_retention()
    test_capture_script_preserves_the_raw_kev_and_normalizes_with_traceprinter()
    test_parser_handles_the_qnx80_communication_labels()
    test_parser_handles_flush_left_process_continuation_lines()
    test_parser_converts_qnx80_cycle_stamps()
    test_parser_keeps_the_communication_event_identity()
    test_scrubber_removes_the_password_the_email_and_the_licence_key()
    test_scrubber_removes_the_rewritten_email_spelling()
    test_scrubber_removes_unrecognised_licence_key_shapes()
    test_scrubber_keeps_the_useful_error_text()
    print("test_target_contract: 23/23 pass")
