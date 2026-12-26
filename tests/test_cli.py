"""CLI tests for `multisim-mcp doctor` and `multisim-mcp parse-raw`."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from multisim_mcp.cli import main, run_doctor

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class TestCli(unittest.TestCase):
    def test_doctor_json_output(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["doctor", "--json"])
        payload = json.loads(buf.getvalue())
        self.assertIn(rc, (0, 1))
        self.assertIn("python_bits", payload)
        self.assertIn("worker_script_exists", payload)
        self.assertTrue(payload["worker_script_exists"])

    def test_doctor_function_respects_custom_workdir(self) -> None:
        report = run_doctor(probe_com=False, workdir="C:\\clean_ascii_dir")
        self.assertTrue(report["workdir_ascii_no_spaces"])

    def test_doctor_probe_com_failure_returns_nonzero_exit_code(self) -> None:
        from unittest.mock import patch

        fake_report = {
            "version": "0.1.0",
            "platform": "Windows",
            "python_version": "3.12.0",
            "python_bits": 64,
            "ps32_exe": "powershell.exe",
            "ps32_exists": True,
            "worker_script": "com_worker_32.ps1",
            "worker_script_exists": True,
            "com_progid_registered": True,
            "workdir": "C:\\multisim_mcp_work",
            "workdir_ascii_no_spaces": True,
            "ready_for_com": True,
            "com_probe": {"ok": False, "error": "Simulated COM failure"},
        }
        buf = io.StringIO()
        with patch("multisim_mcp.cli.run_doctor", return_value=fake_report):
            with redirect_stdout(buf):
                rc = main(["doctor", "--probe-com", "--json"])
        self.assertEqual(rc, 1)

    def test_parse_raw_cli_exports_csv_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            csv_path = Path(td) / "ac.csv"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(
                    [
                        "parse-raw",
                        str(FIXTURES / "sample_ac_complex.raw"),
                        "--csv",
                        str(csv_path),
                        "--complex-format",
                        "mag_phase",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["is_complex"])
            self.assertEqual(payload["n_points"], 3)
            self.assertTrue(csv_path.is_file())

            # Missing raw file must exit cleanly with code 2 (not uncaught traceback)
            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                rc_missing = main(["parse-raw", str(Path(td) / "does_not_exist.raw")])
            self.assertEqual(rc_missing, 2)
            self.assertIn("Failed to parse raw file", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
