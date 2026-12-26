"""Protocol, tool-validation, and end-to-end stdio tests for MultisimMcpServer & Client."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from multisim_mcp.client import MultisimMcpClient
from multisim_mcp.server import TOOLS, MultisimMcpServer, sanitize_case_name

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class MockComWorker:
    """In-memory COM worker stub simulating Multisim responses."""

    def __init__(self, raw_fixture: Path, log_text: str = "XSPICE run completed cleanly.\n", raw_override_text: str | None = None) -> None:
        self.raw_fixture = raw_fixture
        self.log_text = log_text
        self.raw_override_text = raw_override_text
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        p = dict(params or {})
        self.calls.append((method, p))
        if method == "status":
            return {
                "connected": True,
                "version": "14.3.0-mock",
                "path": "C:\\Program Files (x86)\\National Instruments\\Circuit Design Suite 14.3",
                "worker_bits": 32,
                "worker_pid": 9999,
            }
        if method == "open_circuit":
            # Deliberately return a scalar string for components to test PowerShell 5.1 normalization
            return {
                "name": "DemoCircuit",
                "file": p["path"],
                "state": 0,
                "components": "R1",
                "outputs": ["V(out)"],
            }
        if method == "list_components":
            return {
                "name": "DemoCircuit",
                "file": "demo.ms14",
                "state": 0,
                "components": ["R1", "C1"],
                "outputs": "V(out)",
            }
        if method == "get_circuit_image":
            Path(p["path"]).write_bytes(b"\x89PNG\r\n\x1a\n")
            return {"path": p["path"], "exists": True}
        if method == "set_rlc_value":
            return {"component": p["component"], "value": p["value"]}
        if method == "disconnect":
            return {"connected": False}
        if method == "run_command_file":
            cmd_text = Path(p["command_file"]).read_text(encoding="utf-8")
            raw_line = next(ln for ln in cmd_text.splitlines() if ln.startswith("write "))
            raw_dest = Path(raw_line[len("write ") :].strip())
            if self.raw_override_text is not None:
                raw_dest.write_text(self.raw_override_text, encoding="utf-8")
            else:
                shutil.copy2(self.raw_fixture, raw_dest)
            Path(p["log_file"]).write_text(self.log_text, encoding="utf-8")
            return {
                "state": 0,
                "timed_out": False,
                "elapsed_seconds": 0.123,
                "last_error": "",
                "log_exists": True,
            }
        raise RuntimeError(f"Unexpected method: {method}")

    def close(self) -> None:
        self.closed = True


class TestServerProtocol(unittest.TestCase):
    def test_sanitize_case_name(self) -> None:
        self.assertEqual(sanitize_case_name("../../evil/path!"), "evil_path")
        self.assertEqual(sanitize_case_name("   ***  "), "sim_case")
        self.assertEqual(sanitize_case_name("rc_lowpass-01"), "rc_lowpass-01")

    def test_jsonrpc_lifecycle_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worker = MockComWorker(FIXTURES / "sample_tran.raw")
            server = MultisimMcpServer(worker=worker, workdir=td)

            # Initialize (supports 2025-03-26 negotiation)
            init_resp = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26"},
                }
            )
            assert init_resp is not None
            self.assertEqual(init_resp["result"]["protocolVersion"], "2025-03-26")

            # Notification (with or without 'notifications/' prefix, any message without 'id') produces None
            self.assertIsNone(
                server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
            )
            self.assertIsNone(
                server.handle_message({"jsonrpc": "2.0", "method": "initialized", "params": {}})
            )

            # Ping
            ping_resp = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
            assert ping_resp is not None
            self.assertEqual(ping_resp["result"], {})

            # tools/list returns all 8 registered tools
            list_resp = server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
            assert list_resp is not None
            names = [t["name"] for t in list_resp["result"]["tools"]]
            self.assertEqual(len(names), len(TOOLS))
            self.assertIn("multisim_run_spice", names)
            self.assertIn("multisim_parse_raw", names)

            # Unknown method -> -32601
            unk = server.handle_message({"jsonrpc": "2.0", "id": 4, "method": "nope/method"})
            assert unk is not None
            self.assertEqual(unk["error"]["code"], -32601)

            # Invalid request -> -32600
            inv = server.handle_message(["not-an-object"])
            assert inv is not None
            self.assertEqual(inv["error"]["code"], -32600)

    def test_all_tools_and_argument_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            worker = MockComWorker(FIXTURES / "sample_ac_complex.raw")
            server = MultisimMcpServer(worker=worker, workdir=td_path / "work")

            # Status
            st = server.handle_tool_call("multisim_status", {})
            self.assertTrue(st["connected"])
            self.assertEqual(st["worker_bits"], 32)

            # Open circuit normalizes scalar components into list
            opened = server.handle_tool_call("multisim_open_circuit", {"path": str(td_path / "a.ms14")})
            self.assertEqual(opened["components"], ["R1"])
            self.assertEqual(opened["outputs"], ["V(out)"])

            # List components normalizes scalar outputs into list
            listed = server.handle_tool_call("multisim_list_components", {})
            self.assertEqual(listed["components"], ["R1", "C1"])
            self.assertEqual(listed["outputs"], ["V(out)"])

            # Export image
            img_path = td_path / "imgs" / "sch.png"
            exported = server.handle_tool_call("multisim_export_image", {"path": str(img_path), "format": 0})
            self.assertTrue(exported["exists"])
            self.assertTrue(img_path.is_file())

            # Set RLC
            rlc = server.handle_tool_call("multisim_set_rlc", {"component": "R1", "value": 4700.0})
            self.assertEqual(rlc["value"], 4700.0)

            # Validation rejections (including schema additionalProperties: False enforcement)
            with self.assertRaisesRegex(ValueError, "Unexpected argument"):
                server.handle_tool_call("multisim_status", {"unexpected": True})
            with self.assertRaisesRegex(ValueError, "Unexpected argument"):
                server.handle_tool_call("multisim_parse_raw", {"raw_path": "a.raw", "csv_path": "typo.csv"})
            with self.assertRaises(ValueError):
                server.handle_tool_call("multisim_set_rlc", {"component": "R1", "value": -10.0})
            with self.assertRaises(ValueError):
                server.handle_tool_call("multisim_export_image", {"path": str(img_path), "format": 9})
            with self.assertRaises(ValueError):
                server.handle_tool_call(
                    "multisim_run_spice",
                    {"case_name": "no_end", "netlist": "* missing end\nR1 1 0 1k", "analysis_cmd": "op"},
                )
            with self.assertRaises(ValueError):
                server.handle_tool_call(
                    "multisim_run_spice",
                    {
                        "case_name": "multiline_cmd",
                        "netlist": "* ok\nR1 1 0 1k\n.end",
                        "analysis_cmd": "op\nshell whoami",
                    },
                )
            with self.assertRaisesRegex(ValueError, "output_csv"):
                server.handle_tool_call(
                    "multisim_parse_raw",
                    {"raw_path": str(FIXTURES / "sample_tran.raw"), "output_csv": True},
                )
            with self.assertRaisesRegex(ValueError, "complex_csv_format"):
                server.handle_tool_call(
                    "multisim_parse_raw",
                    {"raw_path": str(FIXTURES / "sample_ac_complex.raw"), "complex_csv_format": "bogus"},
                )
            with self.assertRaisesRegex(ValueError, "output_raw"):
                server.handle_tool_call(
                    "multisim_run_spice",
                    {
                        "case_name": "bad_path_type",
                        "netlist": "* ok\nR1 1 0 1k\n.end",
                        "analysis_cmd": "op",
                        "output_raw": 12345,
                    },
                )

            # Full run_spice (complex AC) with leading-dot command normalization & optional artifacts
            out_csv = td_path / "out" / "ac.csv"
            out_cir = td_path / "out" / "ac.cir"
            out_log = td_path / "out" / "ac.log"
            out_raw = td_path / "out" / "ac.raw"
            sim = server.handle_tool_call(
                "multisim_run_spice",
                {
                    "case_name": "rc_ac",
                    "netlist": "* RC\nVin in 0 DC 0 AC 1\nR1 in out 1k\nC1 out 0 100n\n.end",
                    "analysis_cmd": ".ac dec 20 10 100k",
                    "output_csv": str(out_csv),
                    "output_cir": str(out_cir),
                    "output_log": str(out_log),
                    "output_raw": str(out_raw),
                    "complex_csv_format": "mag_phase",
                },
            )
            run_txt = (Path(sim["work_dir"]) / "run.txt").read_text(encoding="utf-8")
            self.assertIn("\nac dec 20 10 100k\n", run_txt)
            self.assertTrue(sim["is_complex"])
            self.assertEqual(sim["n_points"], 3)
            self.assertTrue(out_csv.is_file())
            self.assertTrue(out_cir.is_file())
            self.assertTrue(out_log.is_file())
            self.assertTrue(out_raw.is_file())

            # Disconnect
            disc = server.handle_tool_call("multisim_disconnect", {})
            self.assertFalse(disc["connected"])

            # XSPICE Error: lines in run.log must fail cleanly even if Multisim wrote a dummy .raw
            err_worker = MockComWorker(
                FIXTURES / "sample_dc.raw",
                log_text="Error: Element 'r1': Unknown variable 'notanumber' used in expression\n",
            )
            err_server = MultisimMcpServer(worker=err_worker, workdir=td_path / "work_err")
            with self.assertRaisesRegex(RuntimeError, "Unknown variable 'notanumber'"):
                err_server.handle_tool_call(
                    "multisim_run_spice",
                    {
                        "case_name": "broken_net",
                        "netlist": "* bad\nR1 n1 0 NOTANUMBER\n.end",
                        "analysis_cmd": "op",
                    },
                )

            # Unparseable header-only raw file must surface the Multisim run.log diagnostic
            hdr_worker = MockComWorker(
                FIXTURES / "sample_dc.raw",
                log_text="Command:>bad_cmd\nbad_cmd: failed cleanly\n",
                raw_override_text="Title: Constant values\nDate: Sat Aug 16 10:55:15 PDT 1986\n",
            )
            hdr_server = MultisimMcpServer(worker=hdr_worker, workdir=td_path / "work_hdr")
            with self.assertRaisesRegex(RuntimeError, "bad_cmd: failed cleanly"):
                hdr_server.handle_tool_call(
                    "multisim_run_spice",
                    {
                        "case_name": "bad_cmd",
                        "netlist": "* ok\nR1 1 0 1k\n.end",
                        "analysis_cmd": "bad_cmd",
                    },
                )

    def test_real_subprocess_client_server_roundtrip_offline_tool(self) -> None:
        """Spawn the real MCP server subprocess and invoke offline multisim_parse_raw over stdio."""
        with tempfile.TemporaryDirectory() as td:
            csv_out = Path(td) / "parsed.csv"
            env = {
                **os.environ,
                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            }
            with MultisimMcpClient(
                command=[sys.executable, "-m", "multisim_mcp", "serve", "--workdir", td],
                env=env,
                timeout=15.0,
            ) as client:
                self.assertEqual(client.ping(), {})
                tools = client.list_tools()
                self.assertGreaterEqual(len(tools), 8)

                parsed = client.parse_raw(
                    FIXTURES / "sample_tran.raw",
                    output_csv=csv_out,
                )
                self.assertEqual(parsed["n_points"], 4)
                self.assertFalse(parsed["is_complex"])
                self.assertTrue(csv_out.is_file())
                self.assertEqual(len(client.call_log), 1)

                # Invalid tool call returns structured MCP error raised as RuntimeError
                with self.assertRaisesRegex(RuntimeError, "Unknown tool"):
                    client.call_tool("nonexistent_tool", {})

            # Test loading client from an mcp_config.json file (including null args handling)
            cfg_path = Path(td) / "mcp_config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "multisim": {
                                "command": sys.executable,
                                "args": ["-m", "multisim_mcp", "serve", "--workdir", td],
                                "env": {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
                            },
                            "null_args_srv": {
                                "command": sys.executable,
                                "args": None,
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            null_client = MultisimMcpClient.from_mcp_config(cfg_path, server_name="null_args_srv")
            self.assertEqual(null_client.command, [sys.executable])
            with MultisimMcpClient.from_mcp_config(cfg_path, server_name="multisim", timeout=15.0) as client2:
                ac_res = client2.parse_raw(FIXTURES / "sample_ac_complex.raw")
                self.assertTrue(ac_res["is_complex"])


if __name__ == "__main__":
    unittest.main()
