"""End-to-end MCP protocol test over stdio.

Spawns the deterministic fixture server (production tools, database and service;
only Alpaca's network responses are fixed) and drives it with raw JSON-RPC, so it
checks the wire contract independently of the installed MCP SDK version.
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_TOOLS = {"paper_trade_record", "paper_trade_get", "paper_trade_list", "paper_trade_evaluate", "paper_trade_close"}


class McpProtocolTest(unittest.TestCase):
    def setUp(self):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "tests" / "claude_fixture_server.py")],
            cwd=ROOT, env=env, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.next_id = 0
        init = self.rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                       "clientInfo": {"name": "protocol-test", "version": "0"}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "paper-trader")
        self.notify("notifications/initialized")

    def tearDown(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()
        self.proc.stderr.close()

    def notify(self, method, params=None):
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def rpc(self, method, params=None):
        self.next_id += 1
        message = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            message["params"] = params
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                self.fail("server exited: " + self.proc.stderr.read()[-2000:])
            response = json.loads(line)
            if response.get("id") == self.next_id:
                return response

    def call(self, name, **arguments):
        result = self.rpc("tools/call", {"name": name, "arguments": arguments})["result"]
        return result, result.get("structuredContent")

    def test_lists_tools(self):
        tools = self.rpc("tools/list")["result"]["tools"]
        self.assertEqual({tool["name"] for tool in tools}, EXPECTED_TOOLS)

    def test_trade_lifecycle(self):
        entry = dict(request_id="r1", symbol="AAPL", position_side="long", quantity=10, order_type="market",
                     submitted_at="2026-08-07T14:00:00Z", backtest=True)
        result, recorded = self.call("paper_trade_record", **entry)
        self.assertFalse(result.get("isError"))
        self.assertFalse(recorded["live_order_sent"])
        self.assertEqual(recorded["state"], "pending_data")
        trade_id = recorded["trade_id"]

        result, retried = self.call("paper_trade_record", **entry)
        self.assertFalse(result.get("isError"), "identical retry must be idempotent")

        result, _ = self.call("paper_trade_record", **{**entry, "quantity": 11})
        self.assertTrue(result.get("isError"), "reused request_id with different input must be rejected")

        result, evaluated = self.call("paper_trade_evaluate", request_id="e1", trade_id=trade_id, as_of="2026-08-07T15:00:00Z")
        self.assertFalse(result.get("isError"))
        self.assertEqual(evaluated["outcome"], "filled_entry_and_marked")

        result, closing = self.call("paper_trade_close", request_id="c1", trade_id=trade_id,
                                    submitted_at="2026-08-07T19:00:00Z", backtest=True)
        self.assertEqual(closing["state"], "exit_pending")

        result, exited = self.call("paper_trade_evaluate", request_id="e2", trade_id=trade_id, as_of="2026-08-07T19:30:00Z")
        self.assertEqual(exited["outcome"], "filled_exit")

        result, fetched = self.call("paper_trade_get", trade_id=trade_id)
        trade = fetched["trade"]
        self.assertEqual((trade["state"], trade["entry_price"], trade["exit_price"]), ("closed", "100.00", "101.00"))

        result, listed = self.call("paper_trade_list", state="closed")
        self.assertEqual([t["id"] for t in listed["trades"]], [trade_id])

    def test_rejects_invalid_input(self):
        for arguments in (
            dict(request_id="r", symbol="AAPL", position_side="long", quantity=0, order_type="market"),
            dict(request_id="r", symbol="aapl!", position_side="long", quantity=1, order_type="market"),
            dict(request_id="r", symbol="AAPL", position_side="long", quantity=1, order_type="limit"),
            dict(request_id="r", symbol="AAPL", position_side="long", quantity=1, order_type="market",
                 submitted_at="2026-08-07T14:00:00Z"),
        ):
            with self.subTest(arguments=arguments):
                result, _ = self.call("paper_trade_record", **arguments)
                self.assertTrue(result.get("isError"))
        result = self.rpc("tools/call", {"name": "no_such_tool", "arguments": {}})["result"]
        self.assertTrue(result.get("isError"))


if __name__ == "__main__":
    unittest.main()
