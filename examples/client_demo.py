#!/usr/bin/env python3
"""Minimal end-to-end example using MultisimMcpClient over MCP stdio."""

from __future__ import annotations

import json
from pathlib import Path

from multisim_mcp import MultisimMcpClient


def main() -> None:
    examples_dir = Path(__file__).resolve().parent
    netlist = (examples_dir / "rc_lowpass.cir").read_text(encoding="utf-8")

    with MultisimMcpClient() as client:
        tools = client.list_tools()
        print("Available MCP tools:", [t["name"] for t in tools])

        status = client.status()
        print("Multisim status:", json.dumps(status, ensure_ascii=False, indent=2))

        tran = client.run_spice(
            case_name="rc_lowpass_tran",
            netlist=netlist,
            analysis_cmd="tran 1u 1m uic",
        )
        print("Transient summary:", json.dumps(tran["stats"], ensure_ascii=False, indent=2))

        ac = client.run_spice(
            case_name="rc_lowpass_ac",
            netlist=netlist,
            analysis_cmd="ac dec 50 10 1meg",
            complex_csv_format="re_im_mag_phase",
        )
        print("AC summary:", json.dumps(ac["stats"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
