"""Command-line interface for ``multisim-mcp``."""

from __future__ import annotations

import argparse
import json
import os
import platform
import struct
import sys
from pathlib import Path
from typing import Any

from .com_bridge import DEFAULT_PS32_EXE, DEFAULT_WORKER_SCRIPT, ComWorkerBridge
from .raw_parser import RawParseError, parse_ascii_raw, summarize_dataset, write_csv
from .server import (
    SERVER_VERSION,
    MultisimMcpServer,
    _is_ascii_no_spaces,
    resolve_default_workdir,
)


def _check_multisim_com_registry() -> bool | None:
    """Check HKCR\\MultisimInterface.MultisimApp without launching Multisim GUI."""
    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "MultisimInterface.MultisimApp"):
            return True
    except OSError:
        return False


def run_doctor(*, probe_com: bool = False, workdir: str | None = None) -> dict[str, Any]:
    """Inspect local environment readiness for running ``multisim-mcp``."""
    ps32_path = os.environ.get("MULTISIM_PS32_EXE", DEFAULT_PS32_EXE)
    resolved_workdir = Path(workdir) if workdir else resolve_default_workdir()
    com_registered = _check_multisim_com_registry()

    report: dict[str, Any] = {
        "version": SERVER_VERSION,
        "platform": platform.system(),
        "python_version": platform.python_version(),
        "python_bits": struct.calcsize("P") * 8,
        "ps32_exe": ps32_path,
        "ps32_exists": os.path.isfile(ps32_path),
        "worker_script": str(DEFAULT_WORKER_SCRIPT),
        "worker_script_exists": DEFAULT_WORKER_SCRIPT.is_file(),
        "com_progid_registered": com_registered,
        "workdir": str(resolved_workdir),
        "workdir_ascii_no_spaces": _is_ascii_no_spaces(resolved_workdir),
        "ready_for_com": bool(
            os.name == "nt"
            and os.path.isfile(ps32_path)
            and DEFAULT_WORKER_SCRIPT.is_file()
            and com_registered is True
        ),
    }

    if probe_com:
        try:
            with ComWorkerBridge(powershell_exe=ps32_path) as bridge:
                report["com_probe"] = {"ok": True, "status": bridge.call("status", timeout=30.0)}
        except Exception as exc:  # noqa: BLE001
            report["com_probe"] = {"ok": False, "error": str(exc)}

    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="multisim-mcp",
        description="MCP stdio server and diagnostics for NI Multisim COM Automation.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {SERVER_VERSION}")
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="Run the MCP JSON-RPC 2.0 stdio server (default).")
    p_serve.add_argument(
        "--workdir",
        default=None,
        help="Override working directory for temporary .cir/.raw/.log files (ASCII no-space path recommended).",
    )

    p_doc = sub.add_parser("doctor", help="Check OS, 32-bit PowerShell, Multisim COM registration, and workdir.")
    p_doc.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    p_doc.add_argument(
        "--probe-com",
        action="store_true",
        help="Actually connect to MultisimInterface.MultisimApp via 32-bit PowerShell (may launch NI Multisim).",
    )
    p_doc.add_argument("--workdir", default=None, help="Check a specific workdir path.")

    p_raw = sub.add_parser("parse-raw", help="Parse an ASCII SPICE3/Nutmeg .raw file and optionally export CSV.")
    p_raw.add_argument("raw_file", help="Path to the ASCII .raw file.")
    p_raw.add_argument("--csv", dest="output_csv", default=None, help="Optional CSV output path.")
    p_raw.add_argument(
        "--complex-format",
        choices=["re_im_mag_phase", "mag_phase", "re_im"],
        default="re_im_mag_phase",
        help="CSV expansion format for complex AC raw files.",
    )
    p_raw.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    cmd = args.command or "serve"
    if cmd == "serve":
        workdir = getattr(args, "workdir", None)
        server = MultisimMcpServer(workdir=workdir)
        server.serve_forever()
        return 0

    if cmd == "doctor":
        report = run_doctor(probe_com=args.probe_com, workdir=args.workdir)
        if args.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
        else:
            print(f"multisim-mcp {report['version']} environment diagnostics")
            print(f"  Platform            : {report['platform']} (Python {report['python_version']}, {report['python_bits']}-bit)")
            print(f"  32-bit PowerShell   : {'OK' if report['ps32_exists'] else 'MISSING'} ({report['ps32_exe']})")
            print(f"  COM Worker Script   : {'OK' if report['worker_script_exists'] else 'MISSING'}")
            reg_str = "N/A (non-Windows)" if report["com_progid_registered"] is None else ("OK" if report["com_progid_registered"] else "NOT FOUND")
            print(f"  Multisim COM ProgID : {reg_str}")
            print(f"  Default Workdir     : {report['workdir']} (ASCII/no-space: {report['workdir_ascii_no_spaces']})")
            print(f"  COM Ready           : {report['ready_for_com']}")
            if "com_probe" in report:
                print(f"  COM Live Probe      : {json.dumps(report['com_probe'], ensure_ascii=False)}")
        probe_ok = report.get("com_probe", {}).get("ok", True)
        return 0 if (report["ready_for_com"] and probe_ok) else 1

    if cmd == "parse-raw":
        try:
            dataset = parse_ascii_raw(args.raw_file)
            summary: dict[str, Any] = {
                "title": dataset.title,
                "plotname": dataset.plotname,
                "flags": dataset.flags,
                "is_complex": dataset.is_complex,
                "n_variables": dataset.n_variables,
                "n_points": dataset.n_points,
                "variables": dataset.column_names,
                "stats": summarize_dataset(dataset),
            }
            if args.output_csv:
                csv_path = write_csv(dataset, args.output_csv, complex_format=args.complex_format)
                summary["csv_path"] = str(csv_path)
        except (FileNotFoundError, RawParseError, ValueError, OSError) as exc:
            print(f"Failed to parse raw file: {exc}", file=sys.stderr)
            return 2
        if args.as_json:
            print(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))
        else:
            print(f"Title     : {summary['title']}")
            print(f"Plotname  : {summary['plotname']} ({'complex' if summary['is_complex'] else 'real'})")
            print(f"Points    : {summary['n_points']} x {summary['n_variables']} variables")
            for vname, st in summary["stats"].items():
                print(f"  - {vname}: {st}")
            if "csv_path" in summary:
                print(f"Exported CSV: {summary['csv_path']}")
        return 0

    parser.print_help()
    return 2
