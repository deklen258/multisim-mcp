"""Standard MCP (Model Context Protocol) JSON-RPC 2.0 stdio server for NI Multisim.

Implements newline-delimited JSON-RPC 2.0 over stdin/stdout (MCP specifications
``2024-11-05`` and ``2025-03-26``) and delegates COM operations to a persistent
32-bit PowerShell COM worker hosting ``MultisimInterface.MultisimApp``.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Protocol, TextIO

from .com_bridge import ComWorkerBridge
from .raw_parser import RawParseError, parse_ascii_raw, summarize_dataset, write_csv

SERVER_NAME = "multisim-mcp"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26")


class WorkerProtocol(Protocol):
    """Minimal protocol required by :class:`MultisimMcpServer` for COM calls."""

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]: ...

    def close(self) -> None: ...


def _is_ascii_no_spaces(path: Path) -> bool:
    s = str(path)
    return s.isascii() and (" " not in s) and ("\t" not in s)


def resolve_default_workdir() -> Path:
    """Resolve an ASCII, whitespace-free working directory suitable for Multisim XSPICE.

    Legacy NI Multisim ``DoCommandLine`` / Nutmeg ``source`` & ``write`` commands
    can fail on paths containing spaces or non-ASCII characters (for example,
    localized Windows user profile directories). When the system temp directory
    contains spaces or non-ASCII characters on Windows, this falls back to
    ``<SystemDrive>\\multisim_mcp_work`` if writable.
    """
    env_dir = os.environ.get("MULTISIM_MCP_WORKDIR", "").strip()
    if env_dir:
        return Path(env_dir)

    temp_candidate = Path(tempfile.gettempdir()) / "multisim_mcp_work"
    if _is_ascii_no_spaces(temp_candidate):
        return temp_candidate

    if os.name == "nt":
        drive = os.environ.get("SystemDrive", "C:").rstrip("\\/")
        return Path(f"{drive}\\multisim_mcp_work")

    return temp_candidate


def sanitize_case_name(raw_name: str) -> str:
    """Convert an arbitrary simulation case identifier into a safe ASCII token."""
    cleaned = "".join(c if (c.isascii() and (c.isalnum() or c in "_-")) else "_" for c in str(raw_name))
    cleaned = cleaned.strip("_-")[:64]
    return cleaned or "sim_case"


def _normalize_string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return [str(value)]


TOOLS: list[dict[str, Any]] = [
    {
        "name": "multisim_status",
        "description": (
            "Connect to the locally installed NI Multisim via the 32-bit COM Automation "
            "worker and report version, install path, connection status, and worker bitness."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "multisim_run_spice",
        "description": (
            "Execute a SPICE netlist inside NI Multisim's XSPICE engine via COM DoCommandLine "
            "(supports transient, AC complex, DC sweep, and OP analyses), parse the ASCII .raw "
            "output, export CSV waveforms, and return per-signal statistics and run log excerpt."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "case_name": {
                    "type": "string",
                    "description": "ASCII identifier for this simulation case (used for folder/CSV naming).",
                },
                "netlist": {
                    "type": "string",
                    "description": "Complete SPICE netlist ending with a '.end' directive.",
                },
                "analysis_cmd": {
                    "type": "string",
                    "description": "Single-line Nutmeg/SPICE analysis command, e.g. 'tran 1u 2m uic' or 'ac dec 50 10 1meg'.",
                },
                "output_csv": {
                    "type": "string",
                    "description": "Optional destination CSV path for extracted waveforms.",
                },
                "output_cir": {
                    "type": "string",
                    "description": "Optional destination path to save the generated .cir netlist.",
                },
                "output_log": {
                    "type": "string",
                    "description": "Optional destination path to save Multisim's run log.",
                },
                "output_raw": {
                    "type": "string",
                    "description": "Optional destination path to copy the raw ASCII .raw file.",
                },
                "complex_csv_format": {
                    "type": "string",
                    "enum": ["re_im_mag_phase", "mag_phase", "re_im"],
                    "description": "Column expansion format when exporting complex AC raw files to CSV (default 're_im_mag_phase').",
                },
                "timeout": {
                    "type": "number",
                    "description": "Simulation timeout in seconds (must be > 0, default 120).",
                },
            },
            "required": ["case_name", "netlist", "analysis_cmd"],
            "additionalProperties": False,
        },
    },
    {
        "name": "multisim_open_circuit",
        "description": "Open an existing .ms14 circuit in NI Multisim and list its components and outputs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the .ms14 circuit file."},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "multisim_list_components",
        "description": "List components, outputs, and simulation state of the currently open NI Multisim circuit.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "multisim_export_image",
        "description": "Export the currently open NI Multisim circuit schematic image (PNG/JPG/BMP) via GetCircuitImage.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Destination image path."},
                "format": {
                    "type": "integer",
                    "enum": [0, 1, 2],
                    "description": "Image format: 0=PNG, 1=JPG, 2=BMP (default 0).",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "multisim_set_rlc",
        "description": "Set an R/L/C component value on the currently open NI Multisim circuit and return the readback value.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "component": {"type": "string", "description": "Component reference designator (e.g. R1, C2, L1)."},
                "value": {"type": "number", "description": "Positive numeric value in SI units (ohms, farads, henries)."},
            },
            "required": ["component", "value"],
            "additionalProperties": False,
        },
    },
    {
        "name": "multisim_disconnect",
        "description": "Disconnect the COM Automation session and release the active circuit handle without stopping the MCP server.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "multisim_parse_raw",
        "description": (
            "Parse an existing SPICE3/Nutmeg ASCII .raw waveform file offline (without launching Multisim), "
            "returning metadata and signal statistics and optionally exporting a CSV."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "raw_path": {"type": "string", "description": "Path to an ASCII .raw file."},
                "output_csv": {"type": "string", "description": "Optional destination CSV path."},
                "complex_csv_format": {
                    "type": "string",
                    "enum": ["re_im_mag_phase", "mag_phase", "re_im"],
                    "description": "Column expansion format for complex AC raw files (default 're_im_mag_phase').",
                },
            },
            "required": ["raw_path"],
            "additionalProperties": False,
        },
    },
]


_TOOL_ALLOWED_ARGS: dict[str, set[str]] = {
    t["name"]: set(t["inputSchema"].get("properties", {}).keys()) for t in TOOLS
}
_DOT_ANALYSIS_RE = re.compile(r"^\.(tran|ac|dc|op|noise|tf|sens|pz|disto)\b", re.IGNORECASE)
_END_DIRECTIVE_RE = re.compile(r"^\.end(?:\s|$)", re.IGNORECASE)
_XSPICE_ERROR_RE = re.compile(
    r"^\s*(?:Error:\s*.*|.*no such command available in XSPICE.*|.*run simulation\(s\) aborted.*)$",
    re.IGNORECASE | re.MULTILINE,
)
_VALID_COMPLEX_FORMATS = frozenset({"re_im_mag_phase", "mag_phase", "re_im"})


def _validate_complex_format(raw_val: Any) -> str:
    if raw_val is None:
        return "re_im_mag_phase"
    if not isinstance(raw_val, str) or raw_val not in _VALID_COMPLEX_FORMATS:
        raise ValueError(
            f"Unsupported 'complex_csv_format': {raw_val!r}. "
            "Expected 're_im_mag_phase', 'mag_phase', or 're_im'."
        )
    return raw_val


def _opt_nonempty_str(args: dict[str, Any], key: str) -> str | None:
    val = args.get(key)
    if val is None:
        return None
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{key!r} must be a non-empty string when provided.")
    return val.strip()


def _normalize_analysis_cmd(cmd: str) -> str:
    """Strip an accidental leading SPICE dot on Nutmeg analysis commands (e.g. '.ac' -> 'ac')."""
    stripped = cmd.strip()
    if _DOT_ANALYSIS_RE.match(stripped):
        return stripped[1:]
    return stripped


class MultisimMcpServer:
    """MCP JSON-RPC 2.0 stdio server bridging clients to NI Multisim."""

    def __init__(
        self,
        worker: WorkerProtocol | None = None,
        workdir: str | Path | None = None,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
    ) -> None:
        self.worker: WorkerProtocol = worker if worker is not None else ComWorkerBridge()
        self.workdir = Path(workdir) if workdir is not None else resolve_default_workdir()
        self._stdin = stdin if stdin is not None else sys.stdin
        self._stdout = stdout if stdout is not None else sys.stdout

    def handle_tool_call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(args, dict):
            raise ValueError("Tool arguments must be a JSON object.")  # noqa: TRY004
        if name not in _TOOL_ALLOWED_ARGS:
            raise ValueError(f"Unknown tool: {name}")
        extra_keys = sorted(set(args.keys()) - _TOOL_ALLOWED_ARGS[name])
        if extra_keys:
            raise ValueError(
                f"Unexpected argument(s) for {name!r}: {', '.join(extra_keys)}"
            )

        if name == "multisim_status":
            return self.worker.call("status")

        if name == "multisim_disconnect":
            return self.worker.call("disconnect")

        if name == "multisim_list_components":
            res = self.worker.call("list_components")
            res["components"] = _normalize_string_list(res.get("components"))
            res["outputs"] = _normalize_string_list(res.get("outputs"))
            return res

        if name == "multisim_open_circuit":
            raw_path = args.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ValueError("'path' must be a non-empty string.")
            res = self.worker.call("open_circuit", {"path": os.path.abspath(raw_path)})
            res["components"] = _normalize_string_list(res.get("components"))
            res["outputs"] = _normalize_string_list(res.get("outputs"))
            return res

        if name == "multisim_export_image":
            raw_path = args.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ValueError("'path' must be a non-empty string.")
            fmt_raw = args.get("format", 0)
            if isinstance(fmt_raw, bool) or not isinstance(fmt_raw, int) or fmt_raw not in (0, 1, 2):
                raise ValueError("'format' must be an integer: 0 (PNG), 1 (JPG), or 2 (BMP).")
            out_path = os.path.abspath(raw_path)
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            return self.worker.call("get_circuit_image", {"path": out_path, "format": fmt_raw})

        if name == "multisim_set_rlc":
            component = args.get("component")
            if not isinstance(component, str) or not component.strip():
                raise ValueError("'component' must be a non-empty reference designator (e.g. 'R1').")
            val_raw = args.get("value")
            if isinstance(val_raw, bool) or not isinstance(val_raw, (int, float)):
                raise ValueError("'value' must be a finite numeric value.")
            val = float(val_raw)
            if not math.isfinite(val) or val <= 0.0:
                raise ValueError("'value' must be a positive finite number in SI units.")
            return self.worker.call("set_rlc_value", {"component": component.strip(), "value": val})

        if name == "multisim_parse_raw":
            raw_path = args.get("raw_path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ValueError("'raw_path' must be a non-empty string.")
            complex_fmt = _validate_complex_format(args.get("complex_csv_format"))
            output_csv = _opt_nonempty_str(args, "output_csv")
            dataset = parse_ascii_raw(raw_path)
            payload: dict[str, Any] = {
                "raw_path": os.path.abspath(raw_path),
                "title": dataset.title,
                "date": dataset.date,
                "plotname": dataset.plotname,
                "flags": dataset.flags,
                "is_complex": dataset.is_complex,
                "n_variables": dataset.n_variables,
                "n_points": dataset.n_points,
                "variables": dataset.column_names,
                "stats": summarize_dataset(dataset),
            }
            if output_csv is not None:
                csv_out = write_csv(dataset, output_csv, complex_format=complex_fmt)
                payload["csv_path"] = str(csv_out)
            return payload

        if name == "multisim_run_spice":
            return self._handle_run_spice(args)

        raise ValueError(f"Unknown tool: {name}")

    def _handle_run_spice(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_case = args.get("case_name")
        if not isinstance(raw_case, str) or not raw_case.strip():
            raise ValueError("'case_name' must be a non-empty string.")
        raw_netlist = args.get("netlist")
        if not isinstance(raw_netlist, str) or not raw_netlist.strip():
            raise ValueError("'netlist' must be a non-empty SPICE netlist string.")
        raw_cmd = args.get("analysis_cmd")
        if not isinstance(raw_cmd, str) or not raw_cmd.strip():
            raise ValueError("'analysis_cmd' must be a non-empty single-line analysis command.")
        if "\n" in raw_cmd or "\r" in raw_cmd:
            raise ValueError("'analysis_cmd' must be a single line without embedded newlines.")

        netlist_lines = [ln.rstrip() for ln in raw_netlist.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        if not any(_END_DIRECTIVE_RE.match(ln.strip()) for ln in netlist_lines):
            raise ValueError("SPICE netlist must contain a '.end' directive.")
        netlist = "\n".join(netlist_lines).strip() + "\n"
        analysis_cmd = _normalize_analysis_cmd(raw_cmd)

        timeout_raw = args.get("timeout", 120.0)
        if isinstance(timeout_raw, bool) or not isinstance(timeout_raw, (int, float)):
            raise ValueError("'timeout' must be a positive number.")  # noqa: TRY004
        timeout = float(timeout_raw)
        if not math.isfinite(timeout) or timeout <= 0.0:
            raise ValueError("'timeout' must be a positive finite number.")

        complex_fmt = _validate_complex_format(args.get("complex_csv_format"))

        output_csv = _opt_nonempty_str(args, "output_csv")
        output_cir = _opt_nonempty_str(args, "output_cir")
        output_log = _opt_nonempty_str(args, "output_log")
        output_raw = _opt_nonempty_str(args, "output_raw")

        case_name = sanitize_case_name(raw_case)
        run_id = f"{case_name}_{uuid.uuid4().hex[:8]}"
        work_dir = self.workdir / run_id
        work_dir.mkdir(parents=True, exist_ok=True)

        warnings: list[str] = []
        if not _is_ascii_no_spaces(work_dir):
            warnings.append(
                f"Working directory {str(work_dir)!r} contains spaces or non-ASCII characters; "
                "NI Multisim XSPICE Nutmeg commands work best with an ASCII space-free path "
                "(set MULTISIM_MCP_WORKDIR)."
            )

        cir_path = work_dir / "circuit.cir"
        cmd_path = work_dir / "run.txt"
        log_path = work_dir / "run.log"
        raw_path = work_dir / "result.raw"

        cir_path.write_text(netlist, encoding="ascii", errors="replace")
        cmd_lines = [
            f"source {cir_path}",
            analysis_cmd,
            "set filetype=ascii",
            f"write {raw_path}",
        ]
        cmd_text = "\n".join(cmd_lines) + "\n"
        cmd_encoding = "mbcs" if (os.name == "nt" and not cmd_text.isascii()) else "utf-8"
        cmd_path.write_text(cmd_text, encoding=cmd_encoding, errors="replace")

        sim_res = self.worker.call(
            "run_command_file",
            {
                "command_file": str(cmd_path),
                "log_file": str(log_path),
                "timeout": timeout,
            },
            timeout=timeout + 30.0,
        )

        log_text = ""
        if log_path.is_file():
            log_text = log_path.read_text(encoding="utf-8", errors="replace")

        if output_cir is not None:
            dst = Path(output_cir).resolve()
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cir_path, dst)
        if output_log is not None and log_path.is_file():
            dst = Path(output_log).resolve()
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(log_path, dst)

        if not raw_path.is_file() or raw_path.stat().st_size == 0:
            raise RuntimeError(
                f"Multisim produced no raw output for {case_name}. "
                f"state={sim_res.get('state')}, timed_out={sim_res.get('timed_out')}, "
                f"last_error={sim_res.get('last_error')}\nLOG:\n{log_text[-2000:]}"
            )

        xspice_errors = list(dict.fromkeys(m.strip() for m in _XSPICE_ERROR_RE.findall(log_text) if m.strip()))
        if xspice_errors:
            raise RuntimeError(
                f"Multisim XSPICE reported error(s) for {case_name}: "
                f"{'; '.join(xspice_errors)}\nLOG:\n{log_text[-2000:]}"
            )

        if output_raw is not None:
            dst = Path(output_raw).resolve()
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(raw_path, dst)

        try:
            dataset = parse_ascii_raw(raw_path)
        except RawParseError as exc:
            raise RuntimeError(
                f"Multisim produced an unparseable raw file for {case_name} ({exc}). "
                f"last_error={sim_res.get('last_error')}\nLOG:\n{log_text[-2000:]}"
            ) from exc
        csv_dest = Path(output_csv) if output_csv is not None else (work_dir / f"{case_name}.csv")
        csv_written = write_csv(dataset, csv_dest, complex_format=complex_fmt)

        response: dict[str, Any] = {
            "case_name": case_name,
            "engine": "NI Multisim (COM DoCommandLine XSPICE)",
            "elapsed_seconds": sim_res.get("elapsed_seconds"),
            "timed_out": bool(sim_res.get("timed_out", False)),
            "plotname": dataset.plotname,
            "flags": dataset.flags,
            "is_complex": dataset.is_complex,
            "date": dataset.date,
            "n_points": dataset.n_points,
            "variables": dataset.column_names,
            "stats": summarize_dataset(dataset),
            "csv_path": str(csv_written),
            "raw_path": str(raw_path),
            "work_dir": str(work_dir),
            "log_excerpt": log_text[-1500:],
        }
        if warnings:
            response["warnings"] = warnings
        return response

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        """Process a single decoded JSON-RPC 2.0 request and return a response dict or None."""
        if not isinstance(msg, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request: expected JSON object."},
            }

        method = msg.get("method")
        if not isinstance(method, str) or not method:
            return {
                "jsonrpc": "2.0",
                "id": msg.get("id"),
                "error": {"code": -32600, "message": "Invalid Request: missing method string."},
            }

        # Per JSON-RPC 2.0 Section 4.1, any message without an "id" member is a Notification
        # and MUST NOT receive a response.
        if "id" not in msg:
            return None

        msg_id = msg.get("id")

        params = msg.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "Invalid params: expected JSON object."},
            }

        try:
            if method == "initialize":
                requested_ver = params.get("protocolVersion")
                negotiated = (
                    requested_ver
                    if isinstance(requested_ver, str) and requested_ver in SUPPORTED_PROTOCOL_VERSIONS
                    else PROTOCOL_VERSION
                )
                result: dict[str, Any] = {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                tool_name = params.get("name")
                if not isinstance(tool_name, str) or not tool_name:
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32602, "message": "Invalid params: missing tool 'name'."},
                    }
                tool_args = params.get("arguments")
                if tool_args is None:
                    tool_args = {}
                payload = self.handle_tool_call(tool_name, tool_args)
                result = {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
                        }
                    ],
                    "isError": False,
                }
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }

            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        except Exception as exc:  # noqa: BLE001
            if method == "tools/call":
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                        "isError": True,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32000, "message": str(exc)},
            }

    def serve_forever(self) -> None:
        """Run the blocking newline-delimited JSON-RPC stdio event loop."""
        try:
            for raw_line in self._stdin:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError as exc:
                    self._send(
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32700, "message": f"Parse error: {exc}"},
                        }
                    )
                    continue

                resp = self.handle_message(msg)
                if resp is not None:
                    self._send(resp)
        finally:
            self.worker.close()

    def _send(self, obj: dict[str, Any]) -> None:
        self._stdout.write(json.dumps(obj, ensure_ascii=False, allow_nan=False) + "\n")
        self._stdout.flush()
