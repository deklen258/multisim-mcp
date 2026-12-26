# Architecture: 64-Bit MCP to 32-Bit Multisim COM Bridge

## Why a Dual-Process Architecture Is Necessary

NI Multisim 14.x registers its COM Automation interface (`MultisimInterface.MultisimApp`) as a **32-bit** COM server. Modern AI coding environments, Python 3.10+ distributions, and MCP host runtimes run as **64-bit** processes, where attempting to instantiate the 32-bit COM interface directly fails with `REGDB_E_CLASSNOTREG` / class-not-registered errors.

`multisim-mcp` resolves this cleanly with zero external Python COM packages (`pywin32` / `comtypes` not required):

```text
+-----------------------------------+      JSON-RPC 2.0 (stdio)      +-----------------------------------+
| AI Agent / MCP Host               | <============================> | multisim-mcp (64-bit Python)      |
| (Claude Desktop, Cursor, Codex,   |                                | - MCP 2024-11-05 / 2025-03-26     |
|  Antigravity, Python Client)      |                                | - Schema & parameter validation   |
+-----------------------------------+                                | - ASCII .raw parser (real/complex)|
                                                                     | - CSV exporter & signal stats     |
                                                                     +-----------------+-----------------+
                                                                                       |
                                                                   newline-delimited JSON over pipes
                                                                   (daemon stdout/stderr drain threads +
                                                                    per-call timeout & crash recovery)
                                                                                       |
                                                                     +-----------------v-----------------+
                                                                     | SysWOW64 32-bit PowerShell Worker |
                                                                     | com_worker_32.ps1                 |
                                                                     | - MultisimInterface.MultisimApp   |
                                                                     | - DoCommandLine / OpenFile / RLC  |
                                                                     +-----------------+-----------------+
                                                                                       |
                                                                          32-bit Windows COM
                                                                                       |
                                                                     +-----------------v-----------------+
                                                                     | NI Multisim 14.x XSPICE Engine    |
                                                                     +-----------------------------------+
```

## Key Engineering Safeguards

1. **No Pipe Deadlocks**: Both `stdout` and `stderr` of the 32-bit PowerShell worker are continuously drained on dedicated daemon threads. Bounded stderr history (last 200 lines) is attached to crash/timeout errors.
2. **Stuck-Worker Recovery**: If NI Multisim blocks on a modal dialog or simulation hang beyond the allotted timeout, `ComWorkerBridge` terminates the stuck worker, resets internal state, and raises `ComWorkerTimeoutError` so the MCP server remains responsive for subsequent tool calls.
3. **ASCII / Space-Free Workdir Resolution**: Legacy NI Multisim XSPICE Nutmeg commands (`source <path>`, `write <path>`) can break on file paths containing spaces or non-ASCII characters (for example localized Windows user profiles). `resolve_default_workdir()` automatically selects an ASCII space-free path unless overridden via `MULTISIM_MCP_WORKDIR`.
4. **Full Real & Complex ASCII `.raw` Support**: Parses NI Multisim's 4-column `Variables:` layout (including multi-word internal node names such as `qdis:xu1#collector prime 2`), standard 3-column SPICE3 headers, and both real (`tran`, `dc`, `op`, `noise`) and complex (`ac`) datasets, exporting real/imag/magnitude/phase CSV columns.

## Worker Protocol (Internal)

Requests sent from Python to `com_worker_32.ps1` (one JSON object per line):

```json
{"id": 1, "method": "status", "params": {}}
```

Responses returned from `com_worker_32.ps1` (one JSON object per line):

```json
{"id": 1, "ok": true, "result": {"connected": true, "version": "14.3", "worker_bits": 32}}
```
