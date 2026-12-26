"""NI Multisim MCP (Model Context Protocol) server, 32-bit COM bridge, and ASCII raw parser."""

from .client import MultisimMcpClient
from .com_bridge import (
    ComBridgeError,
    ComWorkerBridge,
    ComWorkerCrashedError,
    ComWorkerTimeoutError,
)
from .raw_parser import (
    RawDataset,
    RawParseError,
    RawVariable,
    parse_ascii_raw,
    parse_ascii_raw_text,
    summarize_dataset,
    write_csv,
)
from .server import MultisimMcpServer, PROTOCOL_VERSION, SERVER_NAME, TOOLS

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "ComBridgeError",
    "ComWorkerBridge",
    "ComWorkerCrashedError",
    "ComWorkerTimeoutError",
    "MultisimMcpClient",
    "MultisimMcpServer",
    "PROTOCOL_VERSION",
    "RawDataset",
    "RawParseError",
    "RawVariable",
    "SERVER_NAME",
    "TOOLS",
    "parse_ascii_raw",
    "parse_ascii_raw_text",
    "summarize_dataset",
    "write_csv",
]
