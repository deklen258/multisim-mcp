"""Reusable Python MCP stdio client for ``multisim-mcp``."""

from __future__ import annotations

import collections
import contextlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .server import PROTOCOL_VERSION


class MultisimMcpClient:
    """Standard JSON-RPC 2.0 over stdio client for a ``multisim-mcp`` server process."""

    def __init__(
        self,
        command: list[str] | None = None,
        env: dict[str, str] | None = None,
        timeout: float = 180.0,
        client_name: str = "multisim-mcp-python-client",
        client_version: str = "0.1.0",
    ) -> None:
        self.command = list(command) if command is not None else [sys.executable, "-m", "multisim_mcp", "serve"]
        self.env = {**os.environ, **(env or {})}
        self.timeout = float(timeout)
        self.client_name = client_name
        self.client_version = client_version

        self._proc: subprocess.Popen[str] | None = None
        self._resp_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._stderr_lines: collections.deque[str] = collections.deque(maxlen=200)
        self._id = 0
        self.call_log: list[dict[str, Any]] = []

    @classmethod
    def from_mcp_config(
        cls,
        config_path: str | Path,
        server_name: str = "multisim",
        timeout: float = 180.0,
    ) -> MultisimMcpClient:
        """Instantiate a client from a standard ``mcp_config.json`` file."""
        cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
        servers = cfg.get("mcpServers") or {}
        if server_name not in servers:
            raise KeyError(f"Server {server_name!r} not found in {config_path}")
        srv = servers[server_name]
        cmd = [str(srv["command"]), *[str(a) for a in (srv.get("args") or [])]]
        return cls(command=cmd, env=srv.get("env") or {}, timeout=timeout)

    def __enter__(self) -> MultisimMcpClient:
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def _drain_stdout(self, proc: subprocess.Popen[str], q: queue.Queue[tuple[str, Any]]) -> None:
        assert proc.stdout is not None
        try:
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    q.put(("msg", json.loads(line)))
                except json.JSONDecodeError:
                    continue
        except (OSError, ValueError):
            pass
        finally:
            q.put(("eof", None))

    def _drain_stderr(self, proc: subprocess.Popen[str], buf: collections.deque[str]) -> None:
        assert proc.stderr is not None
        try:
            for raw_line in proc.stderr:
                buf.append(raw_line.rstrip())
        except (OSError, ValueError):
            pass

    def start(self) -> dict[str, Any]:
        """Launch the MCP server subprocess and perform the initialize handshake."""
        self.close()
        self._resp_queue = queue.Queue()
        self._stderr_lines = collections.deque(maxlen=200)
        self._proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self.env,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        threading.Thread(
            target=self._drain_stdout,
            args=(self._proc, self._resp_queue),
            daemon=True,
        ).start()
        threading.Thread(
            target=self._drain_stderr,
            args=(self._proc, self._stderr_lines),
            daemon=True,
        ).start()

        try:
            init_res = self._request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": self.client_name, "version": self.client_version},
                },
            )
            self._notify("notifications/initialized", {})
            return init_res
        except Exception:
            self.close()
            raise

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("MCP client is not started.")
        self._proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": method, "params": params}, ensure_ascii=False, allow_nan=False)
            + "\n"
        )
        self._proc.stdin.flush()

    def _request(self, method: str, params: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("MCP client is not started.")
        self._id += 1
        req_id = self._id
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        self._proc.stdin.write(json.dumps(msg, ensure_ascii=False, allow_nan=False) + "\n")
        self._proc.stdin.flush()

        wait_s = float(timeout) if timeout is not None else self.timeout
        deadline = time.monotonic() + wait_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                err_tail = "\n".join(self._stderr_lines)
                raise TimeoutError(
                    f"MCP server timed out after {wait_s:.1f}s waiting for {method!r}.\nstderr:\n{err_tail}"
                )
            try:
                kind, item = self._resp_queue.get(timeout=remaining)
            except queue.Empty as exc:
                err_tail = "\n".join(self._stderr_lines)
                raise TimeoutError(
                    f"MCP server timed out after {wait_s:.1f}s waiting for {method!r}.\nstderr:\n{err_tail}"
                ) from exc

            if kind == "eof":
                err_tail = "\n".join(self._stderr_lines)
                raise RuntimeError(f"MCP server exited before responding to {method!r}.\nstderr:\n{err_tail}")

            resp = item
            if isinstance(resp, dict) and resp.get("id") == req_id:
                if "error" in resp:
                    raise RuntimeError(f"MCP error ({method}): {resp['error']}")
                return resp["result"]

    def ping(self) -> dict[str, Any]:
        return self._request("ping", {})

    def list_tools(self) -> list[dict[str, Any]]:
        return self._request("tools/list", {})["tools"]

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        res = self._request("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
        text_parts = [c.get("text", "") for c in res.get("content", []) if c.get("type") == "text"]
        combined = "\n".join(text_parts)
        if res.get("isError"):
            raise RuntimeError(f"MCP tool '{name}' failed: {combined}")
        parsed = json.loads(combined)
        self.call_log.append(
            {
                "tool": name,
                "case_name": (arguments or {}).get("case_name"),
                "engine": parsed.get("engine") or parsed.get("version"),
                "n_points": parsed.get("n_points"),
                "elapsed_seconds": parsed.get("elapsed_seconds"),
                "csv_path": parsed.get("csv_path"),
            }
        )
        return parsed

    # High-level convenience wrappers
    def status(self) -> dict[str, Any]:
        return self.call_tool("multisim_status")

    def run_spice(
        self,
        case_name: str,
        netlist: str,
        analysis_cmd: str,
        *,
        output_csv: str | Path | None = None,
        output_cir: str | Path | None = None,
        output_log: str | Path | None = None,
        output_raw: str | Path | None = None,
        complex_csv_format: str = "re_im_mag_phase",
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "case_name": case_name,
            "netlist": netlist,
            "analysis_cmd": analysis_cmd,
            "complex_csv_format": complex_csv_format,
            "timeout": timeout,
        }
        if output_csv is not None:
            args["output_csv"] = str(output_csv)
        if output_cir is not None:
            args["output_cir"] = str(output_cir)
        if output_log is not None:
            args["output_log"] = str(output_log)
        if output_raw is not None:
            args["output_raw"] = str(output_raw)
        return self.call_tool("multisim_run_spice", args, timeout=max(self.timeout, timeout + 40.0))

    def open_circuit(self, path: str | Path) -> dict[str, Any]:
        return self.call_tool("multisim_open_circuit", {"path": str(path)})

    def list_components(self) -> dict[str, Any]:
        return self.call_tool("multisim_list_components")

    def export_image(self, path: str | Path, image_format: int = 0) -> dict[str, Any]:
        return self.call_tool("multisim_export_image", {"path": str(path), "format": image_format})

    def set_rlc(self, component: str, value: float) -> dict[str, Any]:
        return self.call_tool("multisim_set_rlc", {"component": component, "value": value})

    def disconnect(self) -> dict[str, Any]:
        return self.call_tool("multisim_disconnect")

    def parse_raw(
        self,
        raw_path: str | Path,
        *,
        output_csv: str | Path | None = None,
        complex_csv_format: str = "re_im_mag_phase",
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "raw_path": str(raw_path),
            "complex_csv_format": complex_csv_format,
        }
        if output_csv is not None:
            args["output_csv"] = str(output_csv)
        return self.call_tool("multisim_parse_raw", args)

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            proc.wait(timeout=10.0)
        except (OSError, subprocess.SubprocessError):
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
