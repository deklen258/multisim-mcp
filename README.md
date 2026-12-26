# multisim-mcp

**NI Multisim Model Context Protocol (MCP) Server & 64-Bit-to-32-Bit COM Automation Bridge**

**面向 AI Agent 的 NI Multisim 开源 MCP 服务器（64 位 Python ↔ 32 位 PowerShell COM 桥接）**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Unofficial Community](https://img.shields.io/badge/Status-Unofficial%20Community%20Project-yellow.svg)](#)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](pyproject.toml)
[![MCP Spec](https://img.shields.io/badge/MCP-2024--11--05%20%7C%202025--03--26-purple.svg)](#mcp-tools--工具一览)
[![Zero Dependencies](https://img.shields.io/badge/Runtime%20Deps-Zero%20(Stdlib)-brightgreen.svg)](pyproject.toml)

> **Unofficial / Community Project（非官方社区开源实现）**：`multisim-mcp` is an independent, community-built, zero-dependency **64-bit-to-32-bit COM Automation bridge** for NI Multisim (no 32-bit Python runtime or `pywin32` required). It is not affiliated with, endorsed by, or officially supported by National Instruments / Emerson.

`multisim-mcp` connects AI coding agents (**Claude Desktop, Claude Code, Cursor, Codex, Antigravity**, or custom Python scripts) directly to a locally installed **NI Multisim (14.x)** instance via the standard **MCP JSON-RPC 2.0 stdio protocol**.

Because NI Multisim exposes a **32-bit Windows COM Automation API** (`MultisimInterface.MultisimApp`) while modern AI toolchains run on **64-bit Python**, `multisim-mcp` bridges the bitness boundary cleanly through a persistent 32-bit SysWOW64 PowerShell worker—with **zero external Python dependencies**, deadlock-free stream draining, per-call timeouts with stuck-worker recovery, and a complete real/complex SPICE3/Nutmeg ASCII `.raw` parser.

---

## Key Features / 核心特性

- **Zero-Dependency Standard MCP Server**：纯 Python 标准库实现 MCP JSON-RPC 2.0（newline-delimited stdio，兼容 `2024-11-05` 与 `2025-03-26`）。
- **64-Bit ↔ 32-Bit Persistent COM Bridge**：通过持久化 32 位 `SysWOW64\WindowsPowerShell` 子进程驱动 `MultisimInterface.MultisimApp`，无需安装 32 位 Python 或 `pywin32`。
- **Real & Complex XSPICE Automation**：支持瞬态（`tran`）、交流小信号复数扫描（`ac`）、直流扫描（`dc`）、工作点（`op`）仿真；自动解析 Multisim 4 列含空格节点名的 ASCII `.raw` 并导出 CSV（含实部/虚部/幅值/相位）与信号统计摘要。
- **Schematic Inspection & Parameter Tuning**：支持打开 `.ms14` 工程、枚举元器件/输出节点、修改 R/L/C 数值并回读验证、导出 PNG/JPG/BMP 原理图。
- **ASCII-Safe Workdir & Timeout Recovery**：自动规避中文用户名/含空格路径导致 Multisim Nutmeg `source`/`write` 失败的问题；内置独立超时与卡死进程清理恢复机制。
- **Offline Raw Parser & Diagnostics CLI**：自带 `multisim-mcp doctor` 环境自检与 `multisim-mcp parse-raw` 离线波形转换命令（Linux/macOS/Windows 跨平台可用）。

---

## Quick Start / 快速上手

### 1. Install / 安装

```bash
git clone https://github.com/deklen258/multisim-mcp.git
cd multisim-mcp
pip install -e .
```

### 2. Run Environment Diagnostics / 环境自检

```bash
multisim-mcp doctor
```

Checks Python bitness, 32-bit PowerShell availability, `MultisimInterface.MultisimApp` COM registration (without launching the GUI), and ASCII/space-free working directory safety. To actively connect to Multisim, pass `--probe-com`.

### 3. Configure in Your MCP Host / 接入 AI 客户端

Add to your MCP client configuration (Claude Desktop, Cursor, Antigravity, Codex, etc.; see [`examples/mcp_config_examples.json`](examples/mcp_config_examples.json)):

```json
{
  "mcpServers": {
    "multisim": {
      "command": "multisim-mcp",
      "args": ["serve"],
      "env": {
        "MULTISIM_MCP_WORKDIR": "C:\\multisim_mcp_work"
      }
    }
  }
}
```

### 4. Use Programmatically from Python / Python 客户端调用

```python
from multisim_mcp import MultisimMcpClient

netlist = """* RC Low-Pass Filter
Vin in 0 DC 0 AC 1
R1 in out 1k
C1 out 0 100n
.end
"""

with MultisimMcpClient() as client:
    print(client.status())
    res = client.run_spice(
        case_name="rc_ac_sweep",
        netlist=netlist,
        analysis_cmd="ac dec 50 10 1meg",
        complex_csv_format="re_im_mag_phase",
    )
    print(res["csv_path"], res["stats"])
```

---

## MCP Tools / 工具一览

| Tool | Description | Requires Live Multisim |
|---|---|---|
| `multisim_status` | Connect to NI Multisim via 32-bit COM and report version, path, connection state, and worker bitness | Yes (Windows) |
| `multisim_run_spice` | Run a SPICE netlist (`tran`/`ac`/`dc`/`op`) via `DoCommandLine`, parse ASCII `.raw`, export CSV, and return signal stats & log excerpt | Yes (Windows) |
| `multisim_open_circuit` | Open an existing `.ms14` circuit and list its components and outputs | Yes (Windows) |
| `multisim_list_components` | List components, outputs, and simulation state of the currently open circuit | Yes (Windows) |
| `multisim_export_image` | Export schematic image (`0=PNG`, `1=JPG`, `2=BMP`) via `GetCircuitImage` | Yes (Windows) |
| `multisim_set_rlc` | Modify an R/L/C component value in SI units and return the readback value | Yes (Windows) |
| `multisim_disconnect` | Cleanly disconnect the COM session without stopping the MCP server | Yes (Windows) |
| `multisim_parse_raw` | Offline parser for SPICE3/Nutmeg ASCII `.raw` files (real & complex) with stats and CSV export | No (Cross-platform) |

---

## CLI Commands / 命令行工具

```bash
# Start MCP stdio server (default subcommand)
multisim-mcp serve --workdir C:\multisim_mcp_work

# Check environment & COM ProgID registration
multisim-mcp doctor --json

# Offline convert an ASCII .raw file (real or complex AC) to CSV + summary
multisim-mcp parse-raw path/to/result.raw --csv waveforms.csv --complex-format mag_phase
```

---

## Declarative Regression with `analog-spec-bench` / 与 `analog-spec-bench` 联动

`multisim-mcp` integrates natively as a simulation backend for [`analog-spec-bench`](https://github.com/deklen258/analog-spec-bench), turning NI Multisim into a declarative specification verification engine (automated AC/transient/DC metric extraction, pass/fail margins, Markdown/JSON/JUnit CI reports, and plots):

```bash
pip install -e ./multisim-mcp
pip install -e ./analog-spec-bench
asb run analog-spec-bench/examples/rc_filter_bench/bench.yaml --backend multisim --case rc_ac --case rc_step --case rc_dc --out-dir reports/rc_multisim
```

---

## Requirements & Notes / 运行环境与注意事项

- **Live COM Simulation**: Windows 10/11 (64-bit) with **NI Multisim 14.x** installed and 32-bit Windows PowerShell at `C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe` (override via `MULTISIM_PS32_EXE`).
- **ASCII Space-Free Workdir**: NI Multisim's Nutmeg `source` / `write` commands can fail on paths containing spaces or non-ASCII characters. Set `MULTISIM_MCP_WORKDIR` to a short ASCII path such as `C:\multisim_mcp_work`.
- **Offline Parsing & Testing**: `parse_ascii_raw`, `write_csv`, `multisim_parse_raw`, and the full unit/protocol test suite run cross-platform on Windows, Linux, and macOS.

See [`docs/architecture.md`](docs/architecture.md) for protocol internals and troubleshooting.

---

## Running Tests / 运行测试

```bash
python -m unittest discover -s tests -v
```

---

## License

Released under the [MIT License](LICENSE).
