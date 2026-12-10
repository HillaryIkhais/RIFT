"""QEMU capture runner: drives a QNX 8.0 guest booted under QEMU.

`QemuRunner` implements the same interface as `QnxTargetRunner`
(`capture_scenario(...) -> CaptureResult`), so the whole pipeline — replay,
fix verification and CI — works unchanged whether the target is reached over
`qnxrun`, over `ssh`, or by booting a QNX 8.0 guest in QEMU.

The QEMU guest must be reachable over ssh (the boot script forwards the
guest's port 22 to a host port), because the capture itself is performed
*inside* the guest by `qnx/target/scripts/capture_run.sh` — that is where
`tracelogger` attaches to the instrumented kernel and where the workload is
actually injected.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from ..replay.qemu_replay import DEFAULT_GUEST_WORKDIR, DEFAULT_SSH_PORT, QemuReplay
from .trace_capture import CaptureEnvironmentError, CaptureResult, CaptureStore


class QemuRunner:
    """Capture a scenario on a QNX 8.0 guest running under QEMU."""

    name = "qemu"

    def __init__(
        self,
        store: Optional[CaptureStore] = None,
        qnx_image: str = "",
        qemu_binary: str = "qemu-system-x86_64",
        qemu_args: Optional[List[str]] = None,
        rm_binary: str = "",
        workload_binary: str = "",
        client_binary: str = "",
        ssh_port: int = DEFAULT_SSH_PORT,
        ssh_user: Optional[str] = None,
        guest_workdir: str = DEFAULT_GUEST_WORKDIR,
        script_path: Optional[str] = None,
        boot_timeout_s: int = 180,
        workdir: str = ".rift_qnx_qemu",
    ):
        self.store = store or CaptureStore()
        self.qnx_image = qnx_image
        self.qemu_binary = qemu_binary
        self.qemu_args = list(qemu_args or [])
        self.rm_binary = rm_binary
        self.workload_binary = workload_binary
        self.client_binary = client_binary
        self.ssh_port = ssh_port
        self.ssh_user = ssh_user
        self.guest_workdir = guest_workdir
        self.script_path = script_path
        self.boot_timeout_s = boot_timeout_s
        self.workdir = workdir

    # ---- environment --------------------------------------------------
    def check_environment(self) -> None:
        replayer = self._replayer()
        replayer.check_environment()

    def _replayer(self) -> QemuReplay:
        return QemuReplay(
            qemu_binary=self.qemu_binary,
            qnx_image=self.qnx_image,
            qemu_args=self.qemu_args,
            workdir=self.workdir,
            ssh_port=self.ssh_port,
            ssh_user=self.ssh_user,
            guest_workdir=self.guest_workdir,
            script_path=self.script_path,
            rm_binary=self.rm_binary,
            workload_binary=self.workload_binary,
            client_binary=self.client_binary,
            boot_timeout_s=self.boot_timeout_s,
        )

    # ---- capture ------------------------------------------------------
    def capture_scenario(
        self,
        scenario: Dict[str, Any],
        run_id: Optional[str] = None,
        handler_mode: Optional[str] = None,
        timeout_s: int = 600,
    ) -> CaptureResult:
        """Boot the guest, run the workload inside it, retrieve the trace."""
        self.store.ensure()
        run_id = run_id or self.store.next_run_id()
        run_dir = self.store.run_dir(run_id)
        os.makedirs(run_dir, exist_ok=True)

        result = CaptureResult(run_id=run_id, run_dir=run_dir, scenario=dict(scenario))

        replayer = self._replayer()
        try:
            replayer.check_environment()
        except CaptureEnvironmentError as exc:
            result.error = str(exc)
            self._write_run_metadata(result, scenario, handler_mode)
            return result

        # The handler mode selects the build under test.
        if handler_mode:
            scenario = dict(scenario)
            scenario["resource_manager"] = dict(scenario.get("resource_manager") or {})
            scenario["resource_manager"]["mode"] = handler_mode

        replay = replayer.replay_workload(
            scenario, out_dir=run_dir, timeout_s=timeout_s,
        )

        result.commands = [
            {"step": step.get("step"), "status": step.get("status"),
             "detail": step.get("detail")}
            for step in replay.steps
        ]
        result.trace_kev_path = replay.trace_kev_path
        result.trace_text_path = replay.trace_text_path
        result.measurements_path = replay.measurements_path
        result.pidinfo_path = replay.pidinfo_path
        result.error = replay.error
        result.ok = replay.ok

        self._write_run_metadata(result, scenario, handler_mode)
        return result

    def _write_run_metadata(
        self,
        result: CaptureResult,
        scenario: Dict[str, Any],
        handler_mode: Optional[str],
    ) -> None:
        import datetime
        import json

        with open(os.path.join(result.run_dir, "run.json"), "w") as fh:
            json.dump(
                {
                    "run_id": result.run_id,
                    "created_at": datetime.datetime.now(
                        datetime.timezone.utc).isoformat(),
                    "ok": result.ok,
                    "error": result.error,
                    "transport": self.name,
                    "qnx_image": self.qnx_image,
                    "handler_mode": handler_mode,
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
