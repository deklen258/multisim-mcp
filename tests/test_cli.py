"""CLI tests for `multisim-mcp doctor` and `multisim-mcp parse-raw`."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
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


if __name__ == "__main__":
    unittest.main()
