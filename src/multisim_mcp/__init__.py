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
from .server import PROTOCOL_VERSION, SERVER_NAME, TOOLS, MultisimMcpServer

__version__ = "0.1.0"

__all__ = [
    "PROTOCOL_VERSION",
    "SERVER_NAME",
    "TOOLS",
    "ComBridgeError",
    "ComWorkerBridge",
    "ComWorkerCrashedError",
    "ComWorkerTimeoutError",
    "MultisimMcpClient",
    "MultisimMcpServer",
    "RawDataset",
    "RawParseError",
    "RawVariable",
    "__version__",
    "parse_ascii_raw",
    "parse_ascii_raw_text",
    "summarize_dataset",
    "write_csv",
]
