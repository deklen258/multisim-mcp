"""SPICE3 / Nutmeg ASCII ``.raw`` waveform parser and CSV exporter for NI Multisim.

Supports both real-valued analyses (transient, DC sweep, operating point, noise)
and complex-valued analyses (AC small-signal sweep), including NI Multisim's
4-column variable table with multi-word signal names.
"""

from __future__ import annotations

import cmath
import csv
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class RawParseError(ValueError):
    """Raised when an ASCII SPICE3/Nutmeg ``.raw`` file cannot be parsed."""


@dataclass(frozen=True)
class RawVariable:
    """Metadata for a single variable column in a SPICE ``.raw`` dataset."""

    index: int
    col_id: str
    var_type: str
    name: str
    column_key: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "col": self.col_id,
            "type": self.var_type,
            "name": self.name,
            "column_key": self.column_key,
        }


@dataclass
class RawDataset:
    """Parsed ASCII SPICE3/Nutmeg waveform dataset."""

    title: str
    date: str
    plotname: str
    flags: str
    is_complex: bool
    n_variables: int
    n_points: int
    variables: list[RawVariable]
    columns: dict[str, list[float] | list[complex]]

    @property
    def column_names(self) -> list[str]:
        return [v.column_key for v in self.variables]


def _parse_scalar_token(token: str, expect_complex: bool) -> float | complex:
    cleaned = token.strip()
    if "," in cleaned:
        re_s, im_s = cleaned.split(",", 1)
        return complex(float(re_s.strip()), float(im_s.strip()))
    val = float(cleaned)
    return complex(val, 0.0) if expect_complex else val


def parse_ascii_raw_text(text: str, source: str = "<string>") -> RawDataset:
    """Parse ASCII SPICE3/Nutmeg ``.raw`` text into a :class:`RawDataset`."""
    lines = text.splitlines()

    header: dict[str, str] = {}
    raw_vars: list[tuple[int, str, str, str]] = []
    values_start = -1
    in_vars = False

    for idx, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line:
            continue
        if line == "Variables:":
            in_vars = True
            continue
        if line == "Values:":
            values_start = idx + 1
            break
        if line == "Binary:":
            raise RawParseError(
                f"Binary .raw format is not supported by parse_ascii_raw ({source}). "
                "Set 'set filetype=ascii' before writing the raw file."
            )
        if in_vars:
            parts = line.split()
            if len(parts) < 3:
                raise RawParseError(
                    f"Malformed Variables entry at line {idx + 1} in {source}: {raw_line!r}"
                )
            try:
                var_idx = int(parts[0])
            except ValueError as exc:
                raise RawParseError(
                    f"Invalid variable index at line {idx + 1} in {source}: {raw_line!r}"
                ) from exc

            if len(parts) >= 4:
                # NI Multisim format: <index> <col_id> <type> <signal name (may contain spaces)>
                col_id = parts[1]
                var_type = parts[2]
                name = " ".join(parts[3:])
            else:
                # Standard SPICE3 format: <index> <name> <type>
                col_id = parts[1]
                var_type = parts[2]
                name = parts[1]
            raw_vars.append((var_idx, col_id, var_type, name))
        elif ":" in line:
            key, val = line.split(":", 1)
            header[key.strip()] = val.strip()

    if not raw_vars or values_start < 0:
        raise RawParseError(f"Missing Variables or Values section in raw file: {source}")

    # Deduplicate column keys deterministically if a netlist emits colliding signal names
    seen_counts: dict[str, int] = {}
    variables: list[RawVariable] = []
    for var_idx, col_id, var_type, name in raw_vars:
        count = seen_counts.get(name, 0) + 1
        seen_counts[name] = count
        col_key = name if count == 1 else f"{name}#{count}"
        variables.append(
            RawVariable(
                index=var_idx,
                col_id=col_id,
                var_type=var_type,
                name=name,
                column_key=col_key,
            )
        )

    n_vars = len(variables)
    declared_vars = header.get("No. Variables")
    if declared_vars is not None:
        try:
            if int(declared_vars) != n_vars:
                raise RawParseError(
                    f"Header declares {declared_vars} variables but parsed {n_vars} in {source}"
                )
        except ValueError as exc:
            raise RawParseError(
                f"Invalid No. Variables header {declared_vars!r} in {source}"
            ) from exc

    flags = header.get("Flags", "")
    is_complex = "complex" in flags.lower()

    # Scan values; promote to complex if commas appear even if Flags omitted "complex"
    raw_points: list[list[float | complex]] = []
    current: list[float | complex] = []

    for offset, raw_line in enumerate(lines[values_start:], start=values_start + 1):
        s = raw_line.strip()
        if not s:
            continue
        parts = s.split()
        if len(current) == 0:
            if len(parts) >= 2:
                # Point start line: "<point_idx> <val0>"
                try:
                    int(parts[0])
                except ValueError as exc:
                    raise RawParseError(
                        f"Expected integer point index at line {offset} in {source}: {raw_line!r}"
                    ) from exc
                val_token = "".join(parts[1:])
            else:
                val_token = parts[0]
        else:
            val_token = "".join(parts)

        if "," in val_token:
            is_complex = True

        try:
            current.append(_parse_scalar_token(val_token, expect_complex=is_complex))
        except ValueError as exc:
            raise RawParseError(
                f"Invalid numeric value at line {offset} in {source}: {raw_line!r}"
            ) from exc

        if len(current) == n_vars:
            raw_points.append(current)
            current = []

    if current:
        raise RawParseError(
            f"Truncated data point at end of {source}: expected {n_vars} values, got {len(current)}"
        )

    if not raw_points:
        raise RawParseError(f"No waveform data points found in {source}")

    n_points = len(raw_points)
    columns: dict[str, list[float] | list[complex]] = {}
    for col_i, var in enumerate(variables):
        if is_complex:
            columns[var.column_key] = [
                pt[col_i] if isinstance(pt[col_i], complex) else complex(float(pt[col_i]), 0.0)
                for pt in raw_points
            ]
        else:
            columns[var.column_key] = [float(pt[col_i]) for pt in raw_points]

    return RawDataset(
        title=header.get("Title", ""),
        date=header.get("Date", ""),
        plotname=header.get("Plotname", ""),
        flags=flags,
        is_complex=is_complex,
        n_variables=n_vars,
        n_points=n_points,
        variables=variables,
        columns=columns,
    )


def parse_ascii_raw(raw_path: str | Path) -> RawDataset:
    """Read and parse an ASCII SPICE3/Nutmeg ``.raw`` file from disk."""
    path = Path(raw_path)
    if not path.is_file():
        raise FileNotFoundError(f"Raw file not found: {path}")
    text = path.read_text(encoding="utf-8", errors="replace")
    return parse_ascii_raw_text(text, source=str(path))


def _is_purely_real_axis(var: RawVariable, values: list[complex]) -> bool:
    if var.var_type.lower() in {"frequency", "time"}:
        return all(v.imag == 0.0 for v in values)
    return var.index == 0 and all(v.imag == 0.0 for v in values)


def _safe_db20(magnitude: float) -> float | None:
    if magnitude <= 0.0 or not math.isfinite(magnitude):
        return None
    return 20.0 * math.log10(magnitude)


def summarize_dataset(dataset: RawDataset) -> dict[str, dict[str, float | None]]:
    """Compute JSON-safe summary statistics for every variable in a dataset."""
    stats: dict[str, dict[str, float | None]] = {}
    for var in dataset.variables:
        col = dataset.columns[var.column_key]
        if not col:
            continue

        if dataset.is_complex:
            cvals = [v if isinstance(v, complex) else complex(v, 0.0) for v in col]
            if _is_purely_real_axis(var, cvals):
                reals = [v.real for v in cvals]
                stats[var.column_key] = {
                    "min": min(reals),
                    "max": max(reals),
                    "first": reals[0],
                    "last": reals[-1],
                }
            else:
                mags = [abs(v) for v in cvals]
                mag_min = min(mags)
                mag_max = max(mags)
                stats[var.column_key] = {
                    "mag_min": mag_min,
                    "mag_max": mag_max,
                    "mag_first": mags[0],
                    "mag_last": mags[-1],
                    "mag_db_min": _safe_db20(mag_min),
                    "mag_db_max": _safe_db20(mag_max),
                    "phase_deg_first": math.degrees(cmath.phase(cvals[0])),
                    "phase_deg_last": math.degrees(cmath.phase(cvals[-1])),
                }
        else:
            fvals = [float(v) for v in col]
            n = len(fvals)
            mean_v = sum(fvals) / n
            rms_v = math.sqrt(sum(v * v for v in fvals) / n)
            stats[var.column_key] = {
                "min": min(fvals),
                "max": max(fvals),
                "mean": mean_v,
                "rms": rms_v,
                "first": fvals[0],
                "last": fvals[-1],
            }
    return stats


def write_csv(
    dataset: RawDataset,
    csv_path: str | Path,
    complex_format: str = "re_im_mag_phase",
) -> Path:
    """Export a :class:`RawDataset` to a UTF-8 CSV file.

    For complex datasets (e.g., AC sweeps), ``complex_format`` controls how
    complex signals are expanded:
    - ``"re_im_mag_phase"``: ``<sig>_re``, ``<sig>_im``, ``<sig>_mag``, ``<sig>_phase_deg``
    - ``"mag_phase"``: ``<sig>_mag``, ``<sig>_phase_deg``
    - ``"re_im"``: ``<sig>_re``, ``<sig>_im``
    """
    valid_formats = {"re_im_mag_phase", "mag_phase", "re_im"}
    if complex_format not in valid_formats:
        raise ValueError(
            f"Unsupported complex_format {complex_format!r}; expected one of {sorted(valid_formats)}"
        )

    out_path = Path(csv_path).resolve()
    os.makedirs(out_path.parent, exist_ok=True)

    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        if not dataset.is_complex:
            keys = dataset.column_names
            writer.writerow(keys)
            cols = [dataset.columns[k] for k in keys]
            for i in range(dataset.n_points):
                writer.writerow([cols[j][i] for j in range(len(keys))])
            return out_path

        # Complex dataset export
        headers: list[str] = []
        col_specs: list[tuple[str, bool]] = []
        for var in dataset.variables:
            cvals = dataset.columns[var.column_key]
            assert isinstance(cvals, list)
            purely_real = _is_purely_real_axis(var, cvals)  # type: ignore[arg-type]
            col_specs.append((var.column_key, purely_real))
            if purely_real:
                headers.append(var.column_key)
            elif complex_format == "re_im_mag_phase":
                headers.extend(
                    [
                        f"{var.column_key}_re",
                        f"{var.column_key}_im",
                        f"{var.column_key}_mag",
                        f"{var.column_key}_phase_deg",
                    ]
                )
            elif complex_format == "mag_phase":
                headers.extend([f"{var.column_key}_mag", f"{var.column_key}_phase_deg"])
            else:
                headers.extend([f"{var.column_key}_re", f"{var.column_key}_im"])

        writer.writerow(headers)
        for i in range(dataset.n_points):
            row: list[float] = []
            for key, purely_real in col_specs:
                val = dataset.columns[key][i]
                cval = val if isinstance(val, complex) else complex(float(val), 0.0)
                if purely_real:
                    row.append(cval.real)
                elif complex_format == "re_im_mag_phase":
                    row.extend(
                        [
                            cval.real,
                            cval.imag,
                            abs(cval),
                            math.degrees(cmath.phase(cval)),
                        ]
                    )
                elif complex_format == "mag_phase":
                    row.extend([abs(cval), math.degrees(cmath.phase(cval))])
                else:
                    row.extend([cval.real, cval.imag])
            writer.writerow(row)

    return out_path
