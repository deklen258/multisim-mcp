"""Persistent 64-bit-to-32-bit Windows PowerShell COM worker bridge for NI Multisim.

NI Multisim's COM Automation API (``MultisimInterface.MultisimApp``) is a 32-bit
out-of-process/in-process COM server that cannot be directly bound by standard
64-bit Python runtimes. This module maintains a persistent 32-bit PowerShell
child process speaking newline-delimited JSON over stdin/stdout, with dedicated
reader threads, bounded stderr capture (preventing OS pipe deadlocks), and
per-request timeouts with automatic stuck-worker recovery.
"""

from __future__ import annotations

import collections
import contextlib
import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_PS32_EXE = r"C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe"
DEFAULT_WORKER_SCRIPT = Path(__file__).resolve().parent / "worker" / "com_worker_32.ps1"


class ComBridgeError(RuntimeError):
    """Base error for failures in the 32-bit Multisim COM worker bridge."""


class ComWorkerTimeoutError(ComBridgeError):
    """Raised when the COM worker does not reply within the allotted timeout."""


class ComWorkerCrashedError(ComBridgeError):
    """Raised when the COM worker exits unexpectedly while handling a request."""


class ComWorkerBridge:
    """Thread-safe persistent subprocess bridge to the 32-bit Multisim COM worker."""

    def __init__(
        self,
        worker_script: str | Path | None = None,
        powershell_exe: str | None = None,
        command_override: list[str] | None = None,
        default_timeout: float = 150.0,
    ) -> None:
        self.worker_script = Path(worker_script) if worker_script is not None else DEFAULT_WORKER_SCRIPT
        self.powershell_exe = powershell_exe or os.environ.get("MULTISIM_PS32_EXE", DEFAULT_PS32_EXE)
        self.command_override = list(command_override) if command_override is not None else None
        self.default_timeout = float(default_timeout)

        self._proc: subprocess.Popen[str] | None = None
        self._resp_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._stderr_lines: collections.deque[str] = collections.deque(maxlen=200)
        self._lock = threading.Lock()
        self._req_counter = 0

    def __enter__(self) -> ComWorkerBridge:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def _build_command(self) -> list[str]:
        if self.command_override is not None:
            return list(self.command_override)
        if not os.path.isfile(self.powershell_exe):
            raise ComBridgeError(
                f"32-bit Windows PowerShell not found at {self.powershell_exe!r}. "
                "NI Multisim COM automation requires Windows with SysWOW64 PowerShell."
            )
        if not self.worker_script.is_file():
            raise ComBridgeError(f"COM worker script not found: {self.worker_script}")
        return [
            self.powershell_exe,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(self.worker_script),
        ]

    def _drain_stdout(
        self,
        proc: subprocess.Popen[str],
        resp_queue: queue.Queue[tuple[str, Any]],
    ) -> None:
        assert proc.stdout is not None
        try:
            for raw_line in proc.stdout:
                line = raw_line.lstrip("\ufeff").strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    resp = json.loads(line)
                except json.JSONDecodeError:
                    continue
                resp_queue.put(("msg", resp))
        except (OSError, ValueError):
            pass
        finally:
            resp_queue.put(("eof", None))

    def _drain_stderr(
        self,
        proc: subprocess.Popen[str],
        stderr_buf: collections.deque[str],
    ) -> None:
        assert proc.stderr is not None
        try:
            for raw_line in proc.stderr:
                stderr_buf.append(raw_line.rstrip())
        except (OSError, ValueError):
            pass

    def _reset_process(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        with contextlib.suppress(OSError):
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except (OSError, subprocess.SubprocessError):
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    proc.kill()
                    proc.wait(timeout=2.0)
        for stream in (proc.stdout, proc.stderr):
            with contextlib.suppress(OSError):
                if stream is not None and not stream.closed:
                    stream.close()

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc

        self._reset_process()
        cmd = self._build_command()
        self._resp_queue = queue.Queue()
        self._stderr_lines = collections.deque(maxlen=200)

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._proc = proc

        t_out = threading.Thread(
            target=self._drain_stdout,
            args=(proc, self._resp_queue),
            daemon=True,
            name="multisim-worker-stdout",
        )
        t_err = threading.Thread(
            target=self._drain_stderr,
            args=(proc, self._stderr_lines),
            daemon=True,
            name="multisim-worker-stderr",
        )
        t_out.start()
        t_err.start()
        return proc

    def _send_and_wait_locked(
        self,
        proc: subprocess.Popen[str],
        method: str,
        params_dict: dict[str, Any],
        call_timeout: float,
    ) -> dict[str, Any]:
        assert proc.stdin is not None
        self._req_counter += 1
        req_id = self._req_counter
        payload = {"id": req_id, "method": method, "params": params_dict}
        try:
            proc.stdin.write(json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n")
            proc.stdin.flush()
        except OSError as exc:
            stderr_tail = "\n".join(self._stderr_lines)
            self._reset_process()
            raise ComWorkerCrashedError(
                f"Failed writing to 32-bit Multisim COM worker ({exc}). stderr:\n{stderr_tail}"
            ) from exc

        deadline = time.monotonic() + call_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                stderr_tail = "\n".join(self._stderr_lines)
                self._reset_process()
                raise ComWorkerTimeoutError(
                    f"32-bit Multisim COM worker timed out after {call_timeout:.1f}s "
                    f"waiting for {method!r}. Worker was terminated.\nstderr:\n{stderr_tail}"
                )
            try:
                kind, item = self._resp_queue.get(timeout=remaining)
            except queue.Empty as exc:
                stderr_tail = "\n".join(self._stderr_lines)
                self._reset_process()
                raise ComWorkerTimeoutError(
                    f"32-bit Multisim COM worker timed out after {call_timeout:.1f}s "
                    f"waiting for {method!r}. Worker was terminated.\nstderr:\n{stderr_tail}"
                ) from exc

            if kind == "eof":
                stderr_tail = "\n".join(self._stderr_lines)
                self._reset_process()
                raise ComWorkerCrashedError(
                    f"32-bit Multisim COM worker exited unexpectedly while running {method!r}. "
                    f"stderr:\n{stderr_tail}"
                )

            resp = item
            if not isinstance(resp, dict):
                continue
            if resp.get("id") == req_id:
                if not resp.get("ok"):
                    raise ComBridgeError(resp.get("error") or "Unknown Multisim COM error")
                result = resp.get("result")
                return result if isinstance(result, dict) else {"value": result}

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Invoke a JSON-RPC-like method on the persistent 32-bit COM worker."""
        params_dict = dict(params or {})
        if timeout is not None:
            call_timeout = float(timeout)
        elif "timeout" in params_dict and params_dict["timeout"] is not None:
            call_timeout = float(params_dict["timeout"]) + 30.0
        else:
            call_timeout = self.default_timeout

        with self._lock:
            proc = self._ensure_started()
            return self._send_and_wait_locked(proc, method, params_dict, call_timeout)

    def close(self) -> None:
        """Gracefully shut down the persistent worker process without respawning a dead worker."""
        with self._lock:
            proc = self._proc
            if proc is not None and proc.poll() is None:
                with contextlib.suppress(ComBridgeError, OSError, subprocess.SubprocessError):
                    self._send_and_wait_locked(proc, "shutdown", {}, call_timeout=3.0)
            self._reset_process()
