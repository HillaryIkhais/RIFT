"""Trace capture: the RIFT-QNX capture store and the QNX target runner.

Two responsibilities:

1. **CaptureStore** — the on-disk record of every run, frozen incident and
   exported receipt. Everything the tool produces is written here so a judge
   can inspect the artifacts without trusting the console output.

2. **QnxTargetRunner** — runs the resource manager and the concurrent
   workload on a real QNX 8.0 target and retrieves the kernel trace, the
   normalized trace and the client measurements.

The runner never invents evidence. If the QNX environment is not available
(qnxrun missing, target unreachable, binaries not built) it raises
CaptureEnvironmentError, which the CLI turns into exit code 3 (environment
failure) — never into a successful run.

Transports
----------
``qnxrun``
    The QNX SDP's remote execution tool, used from a QNX SDP 8.0 development
    host. Files are retrieved with a target-side ``od`` hex dump, which is
    binary safe and needs nothing beyond the base QNX utilities.

``ssh``
    Plain ssh/scp against a reachable target (a QNX target with sshd, or a
    QEMU guest with sshd). Used when the target is on the network.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
# The store lives in the repository, not in whatever directory the command
# happened to be invoked from, so `make -C qnx verify` and
# `python3 qnx/tests/run_all.py` write to the same place.
_REPO_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", "..", ".."))
DEFAULT_STORE = os.path.join(_REPO_ROOT, ".rift_store", "qnx")
SCRIPT_NAME = "capture_run.sh"


class CaptureEnvironmentError(Exception):
    """Raised when the QNX target environment is required but unavailable."""


@dataclass
class CommandResult:
    argv: List[str]
    exit_code: Optional[int] = None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and self.error is None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "argv": list(self.argv),
            "exit_code": self.exit_code,
            "stdout_tail": self.stdout[-4000:],
            "stderr_tail": self.stderr[-4000:],
            "timed_out": self.timed_out,
            "error": self.error,
        }


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------
class CaptureStore:
    """On-disk store for runs, incidents, CI artifacts and exports."""

    def __init__(self, root: Optional[str] = None):
        self.root = os.path.abspath(
            root or os.environ.get("RIFT_QNX_STORE") or DEFAULT_STORE
        )

    # ---- layout ----
    @property
    def runs_dir(self) -> str:
        return os.path.join(self.root, "runs")

    @property
    def incidents_dir(self) -> str:
        return os.path.join(self.root, "incidents")

    @property
    def exports_dir(self) -> str:
        return os.path.join(self.root, "exports")

    @property
    def ci_dir(self) -> str:
        return os.path.join(self.root, "ci")

    def ensure(self) -> None:
        for d in (self.runs_dir, self.incidents_dir, self.exports_dir, self.ci_dir):
            os.makedirs(d, exist_ok=True)

    # ---- ids ----
    def next_run_id(self) -> str:
        os.makedirs(self.runs_dir, exist_ok=True)
        used = []
        for name in os.listdir(self.runs_dir):
            if name.startswith("run_"):
                try:
                    used.append(int(name[4:]))
                except ValueError:
                    continue
        return "run_%03d" % ((max(used) + 1) if used else 1)

    def next_incident_id(self) -> str:
        os.makedirs(self.incidents_dir, exist_ok=True)
        used = []
        for name in os.listdir(self.incidents_dir):
            if name.startswith("RIFT-QNX-INC-"):
                try:
                    used.append(int(name.rsplit("-", 1)[1]))
                except (ValueError, IndexError):
                    continue
        return "RIFT-QNX-INC-%03d" % ((max(used) + 1) if used else 1)

    # ---- paths ----
    def run_dir(self, run_id: str) -> str:
        return os.path.join(self.runs_dir, run_id)

    def incident_dir(self, incident_id: str) -> str:
        return os.path.join(self.incidents_dir, incident_id)

    def export_path(self, incident_id: str) -> str:
        return os.path.join(self.exports_dir, f"{incident_id}.json")

    # ---- listing ----
    def list_runs(self) -> List[str]:
        if not os.path.isdir(self.runs_dir):
            return []
        return sorted(
            name for name in os.listdir(self.runs_dir)
            if os.path.isdir(os.path.join(self.runs_dir, name))
        )

    def list_incidents(self) -> List[str]:
        if not os.path.isdir(self.incidents_dir):
            return []
        return sorted(
            name for name in os.listdir(self.incidents_dir)
            if os.path.isdir(os.path.join(self.incidents_dir, name))
        )

    def latest_run(self) -> Optional[str]:
        runs = self.list_runs()
        return runs[-1] if runs else None

    def latest_incident(self) -> Optional[str]:
        incidents = self.list_incidents()
        return incidents[-1] if incidents else None

    def read_run(self, run_id: str) -> Dict[str, Any]:
        path = os.path.join(self.run_dir(run_id), "run.json")
        if not os.path.exists(path):
            raise FileNotFoundError(f"no such run: {run_id}")
        with open(path) as fh:
            return json.load(fh)


# ---------------------------------------------------------------------------
# Transports
# ---------------------------------------------------------------------------
class TargetTransport:
    """Runs commands on a QNX target and retrieves files from it."""

    name = "base"

    def available(self) -> bool:
        raise NotImplementedError

    def missing_reason(self) -> str:
        return "transport not configured"

    def exec(self, argv: List[str], timeout_s: int = 300) -> CommandResult:
        raise NotImplementedError

    def fetch(self, remote_path: str, local_path: str, timeout_s: int = 300) -> CommandResult:
        raise NotImplementedError


class QnxrunTransport(TargetTransport):
    """QNX SDP `qnxrun` transport (requires a QNX SDP 8.0 development host)."""

    name = "qnxrun"

    def __init__(self, qnxrun_binary: str = "qnxrun", target_name: str = "ntox86_64"):
        self.qnxrun_binary = qnxrun_binary
        self.target_name = target_name

    def available(self) -> bool:
        return shutil.which(self.qnxrun_binary) is not None

    def missing_reason(self) -> str:
        return (
            f"{self.qnxrun_binary!r} not found on PATH — a QNX SDP 8.0 "
            f"development host is required (source qnxsdp-env.sh)"
        )

    def _base_argv(self) -> List[str]:
        return [self.qnxrun_binary, "-t", self.target_name]

    def exec(self, argv: List[str], timeout_s: int = 300) -> CommandResult:
        cmd = self._base_argv() + argv
        return _run_subprocess(cmd, timeout_s)

    def run_script(self, script_path: str, script_args: List[str],
                   timeout_s: int = 300) -> CommandResult:
        cmd = self._base_argv() + ["-r", script_path] + script_args
        return _run_subprocess(cmd, timeout_s)

    def fetch(self, remote_path: str, local_path: str, timeout_s: int = 300) -> CommandResult:
        """Retrieve a file with a target-side hex dump (binary safe)."""
        result = self.exec(["od", "-An", "-v", "-tx1", remote_path], timeout_s=timeout_s)
        if not result.ok:
            return result
        try:
            data = bytes.fromhex("".join(result.stdout.split()))
        except ValueError as exc:
            return CommandResult(
                argv=["od", remote_path], exit_code=result.exit_code,
                stdout="", stderr=str(exc), error="target hex dump was not parseable",
            )
        os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
        with open(local_path, "wb") as fh:
            fh.write(data)
        return CommandResult(
            argv=["od", remote_path], exit_code=0,
            stdout=f"retrieved {len(data)} bytes", stderr="",
        )


class SshTransport(TargetTransport):
    """ssh/scp transport against a reachable QNX target."""

    name = "ssh"

    def __init__(self, host: str, user: Optional[str] = None,
                 ssh_binary: str = "ssh", scp_binary: str = "scp",
                 port: Optional[int] = None,
                 ssh_options: Optional[List[str]] = None):
        self.host = host
        self.user = user
        self.ssh_binary = ssh_binary
        self.scp_binary = scp_binary
        self.port = port
        # Extra ssh options, e.g. ["-o", "StrictHostKeyChecking=no"] for a
        # freshly booted QEMU guest whose host key is unknown.
        self.ssh_options = list(ssh_options or [])

    def _target(self, path: str) -> str:
        if self.user:
            return f"{self.user}@{self.host}:{path}"
        return f"{self.host}:{path}"

    def available(self) -> bool:
        return bool(self.host) and shutil.which(self.ssh_binary) is not None

    def missing_reason(self) -> str:
        if not self.host:
            return "no target host configured for the ssh transport"
        return f"{self.ssh_binary!r} not found on PATH"

    def _ssh_argv(self) -> List[str]:
        cmd = [self.ssh_binary]
        if self.port:
            cmd += ["-p", str(self.port)]
        cmd += self.ssh_options
        cmd.append(self.host)
        return cmd

    def _scp_argv(self) -> List[str]:
        cmd = [self.scp_binary]
        if self.port:
            cmd += ["-P", str(self.port)]
        cmd += self.ssh_options
        return cmd

    def exec(self, argv: List[str], timeout_s: int = 300) -> CommandResult:
        cmd = self._ssh_argv() + argv
        return _run_subprocess(cmd, timeout_s)

    def run_script(self, script_path: str, script_args: List[str],
                   timeout_s: int = 300) -> CommandResult:
        cmd = self._ssh_argv() + ["sh", script_path] + script_args
        return _run_subprocess(cmd, timeout_s)

    def fetch(self, remote_path: str, local_path: str, timeout_s: int = 300) -> CommandResult:
        os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
        cmd = self._scp_argv() + [self._target(remote_path), local_path]
        return _run_subprocess(cmd, timeout_s)

    def push(self, local_path: str, remote_path: str, timeout_s: int = 300) -> CommandResult:
        """Copy a file from the host onto the target."""
        cmd = self._scp_argv() + [local_path, self._target(remote_path)]
        return _run_subprocess(cmd, timeout_s)


def _run_subprocess(cmd: List[str], timeout_s: int) -> CommandResult:
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout_s,
        )
        return CommandResult(
            argv=list(cmd), exit_code=proc.returncode,
            stdout=proc.stdout or "", stderr=proc.stderr or "",
        )
    except subprocess.TimeoutExpired:
        return CommandResult(
            argv=list(cmd), exit_code=None, timed_out=True,
            error=f"command timed out after {timeout_s}s",
        )
    except FileNotFoundError as exc:
        return CommandResult(argv=list(cmd), exit_code=None, error=str(exc))
    except Exception as exc:  # pragma: no cover - environment dependent
        return CommandResult(argv=list(cmd), exit_code=None, error=str(exc))


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------
@dataclass
class CaptureResult:
    run_id: str
    run_dir: str
    ok: bool = False
    error: Optional[str] = None
    trace_kev_path: Optional[str] = None
    trace_text_path: Optional[str] = None
    measurements_path: Optional[str] = None
    pidinfo_path: Optional[str] = None
    commands: List[Dict[str, Any]] = field(default_factory=list)
    scenario: Dict[str, Any] = field(default_factory=dict)
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "run_dir": self.run_dir,
            "ok": self.ok,
            "error": self.error,
            "trace_kev_path": self.trace_kev_path,
            "trace_text_path": self.trace_text_path,
            "measurements_path": self.measurements_path,
            "pidinfo_path": self.pidinfo_path,
            "commands": list(self.commands),
            "scenario": dict(self.scenario),
            "details": dict(self.details),
        }


class QnxTargetRunner:
    """Executes a scenario on a QNX target and retrieves the evidence."""

    def __init__(
        self,
        transport: Optional[TargetTransport] = None,
        store: Optional[CaptureStore] = None,
        rm_binary: str = "rift_resmgr",
        workload_binary: str = "workload_controller",
        client_binary: str = "load_client",
        script_path: Optional[str] = None,
        target_workdir: str = "/tmp/rift_qnx",
    ):
        self.transport = transport or QnxrunTransport()
        self.store = store or CaptureStore()
        self.rm_binary = rm_binary
        self.workload_binary = workload_binary
        self.client_binary = client_binary
        self.target_workdir = target_workdir
        here = os.path.dirname(os.path.abspath(__file__))
        default_script = os.path.abspath(
            os.path.join(here, "..", "..", "..", "target", "scripts", SCRIPT_NAME)
        )
        self.script_path = script_path or default_script

    # ---- environment ----
    def check_environment(self) -> None:
        """Raise CaptureEnvironmentError when the target cannot be driven."""
        if not self.transport.available():
            raise CaptureEnvironmentError(self.transport.missing_reason())
        if not os.path.exists(self.script_path):
            raise CaptureEnvironmentError(
                f"target capture script not found: {self.script_path}"
            )
        for binary, label in (
            (self.rm_binary, "resource-manager binary"),
            (self.workload_binary, "workload controller binary"),
            (self.client_binary, "client binary"),
        ):
            if not os.path.exists(binary):
                raise CaptureEnvironmentError(
                    f"{label} not found: {binary} — build the QNX target first "
                    f"(requires QNX SDP 8.0)"
                )

    # ---- capture ----
    def _normalize_trace_on_host(
        self, kev_path: str, out_path: str
    ) -> Optional[str]:
        """Run the host's `traceprinter` on a raw .kev file.

        QNX's traceprinter checks for a valid QNX licence key before it does
        anything, so a target that has no activated licence cannot normalize
        its own trace. The SDP development host that drives the target does
        have an activated licence, so the normalization is done there.

        Returns the output path on success, None otherwise. Never raises: a
        missing traceprinter is an environment condition that the caller
        turns into a clear error message.
        """
        printer = shutil.which("traceprinter")
        if not printer:
            return None
        if not os.path.exists(kev_path):
            return None

        attempts = (
            [printer, "-f", kev_path, "-o", out_path],
            [printer, "-f", kev_path],
        )
        for cmd in attempts:
            try:
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, timeout=300,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            if cmd[-1] == out_path:
                # "-o out_file" mode: the utility wrote the file itself.
                if proc.returncode == 0 and os.path.exists(out_path) \
                        and os.path.getsize(out_path) > 0:
                    return out_path
            else:
                # stdout mode: the utility printed the trace.
                if proc.returncode == 0 and proc.stdout:
                    with open(out_path, "w") as fh:
                        fh.write(proc.stdout)
                    return out_path
        return None

    def capture_scenario(
        self,
        scenario: Dict[str, Any],
        run_id: Optional[str] = None,
        handler_mode: Optional[str] = None,
        timeout_s: int = 600,
    ) -> CaptureResult:
        """Run the scenario on the target and retrieve the trace + measurements."""
        self.check_environment()
        self.store.ensure()

        run_id = run_id or self.store.next_run_id()
        run_dir = self.store.run_dir(run_id)
        os.makedirs(run_dir, exist_ok=True)

        rm_cfg = dict(scenario.get("resource_manager") or {})
        pool = dict(scenario.get("pool_configuration") or {})
        workload = dict(scenario.get("workload") or {})
        mode = handler_mode or rm_cfg.get("mode") or "blocking"

        args = [
            self.target_workdir,
            self.rm_binary,
            str(mode),
            str(pool.get("lo_water", 1)),
            str(pool.get("increment", 1)),
            str(pool.get("hi_water", 4)),
            str(pool.get("maximum", 4)),
            str(workload.get("clients", 8)),
            str(workload.get("concurrency", 1)),
            str(workload.get("requests_per_client", 40)),
            str(workload.get("response_budget_ns", 100_000_000)),
            self.workload_binary,
            self.client_binary,
        ]

        result = CaptureResult(run_id=run_id, run_dir=run_dir, scenario=dict(scenario))
        run = self.transport.run_script(self.script_path, args, timeout_s=timeout_s)
        result.commands.append(run.to_dict())

        if run.timed_out:
            result.error = f"target capture timed out after {timeout_s}s"
        elif run.exit_code not in (0, None) or run.error:
            result.error = (
                f"target capture failed (exit {run.exit_code}): "
                f"{(run.stderr or run.error or '').strip()[:500]}"
            )

        trailer = _parse_trailer(run.stdout)
        remote = trailer.get("remote", {})

        local_map = {
            "trace_kev": ("trace.kev", "trace_kev_path"),
            "trace_text": ("trace.traceprinter.txt", "trace_text_path"),
            "measurements": ("measurements.jsonl", "measurements_path"),
            "pidinfo": ("pidinfo.txt", "pidinfo_path"),
        }
        for key, (local_name, attr) in local_map.items():
            remote_path = remote.get(key)
            if not remote_path:
                continue
            local_path = os.path.join(run_dir, local_name)
            fetch = self.transport.fetch(remote_path, local_path, timeout_s=timeout_s)
            result.commands.append(fetch.to_dict())
            if fetch.ok and os.path.exists(local_path):
                setattr(result, attr, local_path)
            elif key == "trace_kev":
                result.error = result.error or (
                    f"could not retrieve {key} from the target: "
                    f"{fetch.error or fetch.stderr.strip()[:300]}"
                )
            elif key == "trace_text":
                # traceprinter checks for a valid QNX licence key before it
                # does anything, so a target without an activated licence
                # cannot normalize its own trace. That is expected, not a
                # capture failure: the raw .kev is normalized on the host
                # below, where the SDP licence is activated.
                result.details["target_trace_text_missing"] = (
                    fetch.error or fetch.stderr.strip()[:300]
                )

        # Host-side normalization fallback: the SDP host that drives the
        # target has an activated licence, so traceprinter can be run here on
        # the raw .kev retrieved from the target.
        if not result.trace_text_path and result.trace_kev_path:
            normalized = self._normalize_trace_on_host(
                result.trace_kev_path, os.path.join(run_dir, "trace.traceprinter.txt")
            )
            if normalized:
                result.trace_text_path = normalized
            else:
                result.error = result.error or (
                    "no normalized trace was retrieved and the host could not "
                    "run traceprinter on the raw .kev"
                )

        if not result.trace_text_path:
            result.error = result.error or "no normalized trace was retrieved"

        result.ok = bool(result.trace_text_path) and not result.error

        with open(os.path.join(run_dir, "run.json"), "w") as fh:
            json.dump(
                {
                    "run_id": run_id,
                    "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    "ok": result.ok,
                    "error": result.error,
                    "transport": self.transport.name,
                    "handler_mode": mode,
                    "scenario": dict(scenario),
                    "commands": result.commands,
                    "artifacts": {
                        "trace_kev": result.trace_kev_path,
                        "trace_text": result.trace_text_path,
                        "measurements": result.measurements_path,
                        "pidinfo": result.pidinfo_path,
                    },
                },
                fh, indent=2, default=str,
            )
        return result


def _parse_trailer(stdout: str) -> Dict[str, Any]:
    """Read the machine-readable trailer printed by the target script."""
    out: Dict[str, Any] = {"remote": {}}
    for line in (stdout or "").splitlines():
        line = line.strip()
        if line == "RIFT_CAPTURE_OK":
            out["ok"] = True
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if key in ("trace_kev", "trace_text", "measurements", "pidinfo"):
            out["remote"][key] = value
        else:
            out[key] = value
    return out
