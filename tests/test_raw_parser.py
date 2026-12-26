"""Unit tests for SPICE3/Nutmeg ASCII .raw parsing and CSV export."""

from __future__ import annotations

import csv
import math
import tempfile
import unittest
from pathlib import Path

from multisim_mcp.raw_parser import (
    RawParseError,
    parse_ascii_raw,
    parse_ascii_raw_text,
    summarize_dataset,
    write_csv,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class TestRawParser(unittest.TestCase):
    def test_parse_multisim_transient_with_multiword_signal_name(self) -> None:
        ds = parse_ascii_raw(FIXTURES / "sample_tran.raw")
        self.assertFalse(ds.is_complex)
        self.assertEqual(ds.n_variables, 4)
        self.assertEqual(ds.n_points, 4)
        self.assertEqual(
            ds.column_names,
            ["time", "V(in)", "V(out)", "q1:xu1#collector prime 2"],
        )
        self.assertAlmostEqual(ds.columns["V(out)"][1], 3.160602794142788, places=9)
        self.assertAlmostEqual(ds.columns["q1:xu1#collector prime 2"][0], -1.0)
        self.assertAlmostEqual(ds.columns["q1:xu1#collector prime 2"][3], 4.0)

        stats = summarize_dataset(ds)
        self.assertAlmostEqual(stats["V(out)"]["min"], 0.0)
        self.assertAlmostEqual(stats["V(out)"]["max"], 4.966310265004573, places=9)
        self.assertGreater(stats["V(out)"]["rms"], 3.0)

    def test_parse_complex_ac_and_export_csv_formats(self) -> None:
        ds = parse_ascii_raw(FIXTURES / "sample_ac_complex.raw")
        self.assertTrue(ds.is_complex)
        self.assertEqual(ds.n_variables, 3)
        self.assertEqual(ds.n_points, 3)
        # At fc = 1.5915 kHz, H = 0.5 - 0.5j -> |H| = 1/sqrt(2), phase = -45 deg
        v_fc = ds.columns["V(out)"][1]
        assert isinstance(v_fc, complex)
        self.assertAlmostEqual(abs(v_fc), 1.0 / math.sqrt(2.0), places=9)

        stats = summarize_dataset(ds)
        self.assertIn("min", stats["frequency"])
        self.assertAlmostEqual(stats["frequency"]["min"], 10.0)
        self.assertAlmostEqual(stats["frequency"]["max"], 1e5)
        self.assertAlmostEqual(stats["V(out)"]["mag_max"], 1.0, places=3)
        self.assertAlmostEqual(stats["V(out)"]["mag_db_max"], 0.0, places=3)
        self.assertAlmostEqual(stats["V(out)"]["phase_deg_last"], -89.088, places=2)

        with tempfile.TemporaryDirectory() as td:
            csv_full = Path(td) / "ac_full.csv"
            write_csv(ds, csv_full, complex_format="re_im_mag_phase")
            with csv_full.open("r", encoding="utf-8") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(
                rows[0],
                [
                    "frequency",
                    "V(in)_re",
                    "V(in)_im",
                    "V(in)_mag",
                    "V(in)_phase_deg",
                    "V(out)_re",
                    "V(out)_im",
                    "V(out)_mag",
                    "V(out)_phase_deg",
                ],
            )
            self.assertEqual(len(rows), 4)
            # Row 2 is fc -> V(out)_mag = 0.70710678, phase = -45.0
            self.assertAlmostEqual(float(rows[2][7]), 1.0 / math.sqrt(2.0), places=6)
            self.assertAlmostEqual(float(rows[2][8]), -45.0, places=6)

            csv_mp = Path(td) / "ac_mp.csv"
            write_csv(ds, csv_mp, complex_format="mag_phase")
            with csv_mp.open("r", encoding="utf-8") as fh:
                rows_mp = list(csv.reader(fh))
            self.assertEqual(rows_mp[0], ["frequency", "V(in)_mag", "V(in)_phase_deg", "V(out)_mag", "V(out)_phase_deg"])

            csv_ri = Path(td) / "ac_ri.csv"
            write_csv(ds, csv_ri, complex_format="re_im")
            with csv_ri.open("r", encoding="utf-8") as fh:
                rows_ri = list(csv.reader(fh))
            self.assertEqual(rows_ri[0], ["frequency", "V(in)_re", "V(in)_im", "V(out)_re", "V(out)_im"])

    def test_parse_standard_3_column_spice3_dc(self) -> None:
        ds = parse_ascii_raw(FIXTURES / "sample_dc.raw")
        self.assertFalse(ds.is_complex)
        self.assertEqual(ds.column_names, ["v-sweep", "v(out)"])
        self.assertEqual(ds.columns["v(out)"], [0.0, 1.25, 2.5])

    def test_duplicate_variable_names_are_deduplicated(self) -> None:
        raw_text = """Title: Dup Test
Flags: real
No. Variables: 3
No. Points: 1
Variables:
	0	n1	time	time
	1	n2	voltage	V(node)
	2	n3	voltage	V(node)
Values:
 0	0.0
	1.0
	2.0
"""
        ds = parse_ascii_raw_text(raw_text)
        self.assertEqual(ds.column_names, ["time", "V(node)", "V(node)#2"])
        self.assertEqual(ds.columns["V(node)"], [1.0])
        self.assertEqual(ds.columns["V(node)#2"], [2.0])

    def test_zero_magnitude_complex_has_json_safe_none_db(self) -> None:
        raw_text = """Title: Zero Mag
Flags: complex
No. Variables: 2
No. Points: 1
Variables:
	0	frequency	frequency
	1	V(zero)	voltage
Values:
 0	100.0,0.0
	0.0,0.0
"""
        ds = parse_ascii_raw_text(raw_text)
        stats = summarize_dataset(ds)
        self.assertIsNone(stats["V(zero)"]["mag_db_min"])
        self.assertIsNone(stats["V(zero)"]["mag_db_max"])

    def test_strip_spice3_variable_attributes_and_sanitize_non_finite_json(self) -> None:
        import json

        # Real NI Multisim 14.3 AC .raw emits "0 n1 frequency frequency grid=3"
        # and SPICE3/ngspice can emit "1 v(out) voltage grid=3".
        raw_text = """Title: Multisim AC Attrs + NaN
Flags: complex
No. Variables: 3
No. Points: 2
Variables:
	0	n1	frequency	frequency grid=3
	1	v(out)	voltage	grid=3
	2	n3	voltage	V(div zero) grid=3 color=2
Values:
 0	1.0e+01,0.0e+00
	1.0e+00,0.0e+00
	nan,0.0
 1	1.0e+02,0.0e+00
	1.#QNAN00e+000,-1.#INF00e+000
	5.0e-01,-5.0e-01
"""
        ds = parse_ascii_raw_text(raw_text)
        self.assertEqual(ds.column_names, ["frequency", "v(out)", "V(div zero)"])
        stats = summarize_dataset(ds)
        # Must serialize cleanly with strict RFC 8259 allow_nan=False
        serialized = json.dumps(stats, allow_nan=False)
        self.assertIn('"frequency"', serialized)
        self.assertIsNone(stats["v(out)"]["mag_last"])
        self.assertIsNone(stats["V(div zero)"]["mag_first"])
        self.assertAlmostEqual(stats["V(div zero)"]["mag_min"], math.hypot(0.5, -0.5), places=9)

        # Verify MSVC -1.#IND00e+000 real dataset also parses cleanly without NaN JSON leaks
        msvc_real = (
            "\ufeffTitle: MSVC Real\nFlags: real\nNo. Variables: 2\nNo. Points: 2\n"
            "Variables:\n\t0\ttime\ttime\n\t1\tv(out)\tvoltage\n"
            "Values:\n 0\t0.0\n\t-1.#IND00e+000\n 1\t1.0\n\t1.#INF00e+000\n"
        )
        ds_real = parse_ascii_raw_text(msvc_real)
        self.assertEqual(ds_real.title, "MSVC Real")
        real_stats = summarize_dataset(ds_real)
        json.dumps(real_stats, allow_nan=False)
        self.assertIsNone(real_stats["v(out)"]["mean"])

    def test_error_cases(self) -> None:
        # Missing Values section
        with self.assertRaises(RawParseError):
            parse_ascii_raw_text("Title: Empty\nVariables:\n\t0 t time\n")

        # Binary marker rejected cleanly
        with self.assertRaises(RawParseError):
            parse_ascii_raw_text("Title: Bin\nVariables:\n\t0 t time\nBinary:\n\x00\x01")

        # Truncated point
        with self.assertRaises(RawParseError):
            parse_ascii_raw_text(
                "Title: Trunc\nFlags: real\nNo. Variables: 2\nVariables:\n\t0 t time\n\t1 v voltage\nValues:\n 0 0.0\n"
            )

        # Declared variable count mismatch
        with self.assertRaises(RawParseError):
            parse_ascii_raw_text(
                "Title: Mismatch\nNo. Variables: 5\nVariables:\n\t0 t time\nValues:\n 0 0.0\n"
            )

        # Invalid complex_format
        ds = parse_ascii_raw(FIXTURES / "sample_ac_complex.raw")
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                write_csv(ds, Path(td) / "bad.csv", complex_format="invalid")


if __name__ == "__main__":
    unittest.main()
