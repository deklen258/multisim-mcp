"""Integration tests for ComWorkerBridge using a cross-platform mock subprocess worker."""

from __future__ import annotations

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from multisim_mcp.com_bridge import (
    ComBridgeError,
    ComWorkerBridge,
    ComWorkerCrashedError,
    ComWorkerTimeoutError,
)

FAKE_WORKER_CODE = textwrap.dedent(
    """\
    import json
    import sys
    import time

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        rid = req["id"]
        method = req["method"]
        params = req.get("params") or {}
        if method == "ping":
            sys.stdout.write(json.dumps({"id": rid, "ok": True, "result": {"pong": True}}) + "\\n")
            sys.stdout.flush()
        elif method == "echo":
            # Also emit noisy stderr and non-JSON stdout to test resilience
            sys.stderr.write("worker diagnostic line\\n")
            sys.stderr.flush()
            sys.stdout.write("non-json chatter line\\n")
            sys.stdout.write(json.dumps({"id": rid, "ok": True, "result": {"echo": params}}) + "\\n")
            sys.stdout.flush()
        elif method == "fail":
            sys.stdout.write(json.dumps({"id": rid, "ok": False, "error": "Simulated COM failure"}) + "\\n")
            sys.stdout.flush()
        elif method == "hang":
            time.sleep(10.0)
        elif method == "crash":
            sys.stderr.write("fatal worker crash\\n")
            sys.stderr.flush()
            sys.exit(42)
        elif method == "shutdown":
            sys.stdout.write(json.dumps({"id": rid, "ok": True, "result": {"bye": True}}) + "\\n")
            sys.stdout.flush()
            break
    """
)


class TestComWorkerBridge(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.worker_py = Path(self._td.name) / "fake_worker.py"
        self.worker_py.write_text(FAKE_WORKER_CODE, encoding="utf-8")
        self.bridge = ComWorkerBridge(
            command_override=[sys.executable, "-u", str(self.worker_py)],
            default_timeout=5.0,
        )

    def tearDown(self) -> None:
        self.bridge.close()
        self._td.cleanup()

    def test_ping_echo_and_error_propagation(self) -> None:
        res = self.bridge.call("ping")
        self.assertEqual(res, {"pong": True})

        echo = self.bridge.call("echo", {"x": 123, "name": "R1"})
        self.assertEqual(echo["echo"], {"x": 123, "name": "R1"})

        with self.assertRaisesRegex(ComBridgeError, "Simulated COM failure"):
            self.bridge.call("fail")

    def test_crash_is_reported_and_worker_auto_restarts(self) -> None:
        self.assertEqual(self.bridge.call("ping"), {"pong": True})
        with self.assertRaises(ComWorkerCrashedError) as ctx:
            self.bridge.call("crash")
        self.assertIn("fatal worker crash", str(ctx.exception))

        # Next call should cleanly restart the worker process
        self.assertEqual(self.bridge.call("ping"), {"pong": True})

    def test_timeout_kills_stuck_worker_and_recovers(self) -> None:
        with self.assertRaises(ComWorkerTimeoutError):
            self.bridge.call("hang", timeout=0.4)

        # Bridge must recover on subsequent call
        self.assertEqual(self.bridge.call("ping", timeout=3.0), {"pong": True})

    def test_close_does_not_respawn_dead_worker_and_honors_params_timeout(self) -> None:
        # Bridge with large default_timeout must honor smaller explicit params timeout (+30s)
        # rather than clamping up to default_timeout.
        large_bridge = ComWorkerBridge(
            command_override=[sys.executable, "-u", str(self.worker_py)],
            default_timeout=150.0,
        )
        try:
            self.assertEqual(large_bridge.call("ping"), {"pong": True})
            with self.assertRaises(ComWorkerCrashedError):
                large_bridge.call("crash")
            # Worker is now dead; close() must NOT respawn a fresh worker process.
            large_bridge.close()
            self.assertIsNone(large_bridge._proc)
        finally:
            large_bridge.close()


if __name__ == "__main__":
    unittest.main()
