"""Exercise the newline-delimited local MCP protocol without launching design programs."""
from io import BytesIO
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import library
import mcp_dialog
import mcp_server


def request(method, id=1, **params):
    msg = dict(jsonrpc="2.0", method=method, params=params)
    if id is not None:
        msg["id"] = id
    return (json.dumps(msg, ensure_ascii=False) + "\n").encode()


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "catalogue.sqlite"
        self.init = request("initialize", 0, protocolVersion="2025-11-25")

    def exchange(self, *lines):
        out = BytesIO()
        mcp_server.serve(BytesIO(b"".join(lines)), out, self.db)
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_negotiation_notifications_and_read_only_empty_library(self):
        r = self.exchange(request("tools/list"), self.init, request("notifications/initialized", None),
                          request("ping", "你好"), request("tools/list", 2),
                          request("tools/call", 3, name="list_customers"))
        self.assertEqual(len(r), 5)
        self.assertEqual(r[0]["error"]["code"], -32002)
        self.assertEqual(r[1]["result"]["serverInfo"]["name"], "juzi_search")
        self.assertEqual(r[2]["id"], "你好")
        self.assertEqual({x["name"] for x in r[3]["result"]["tools"]},
                         {"search_files", "search_image", "list_customers", "open_file"})
        self.assertTrue(r[4]["result"]["isError"])
        self.assertFalse(self.db.exists())

    def test_structured_results_and_fallback_to_older_clients(self):
        db = library.initialize(self.db)
        library.add_root(db, self.db.parent)
        db.close()
        for version in mcp_server.SUPPORTED:
            begin, result = self.exchange(request("initialize", 0, protocolVersion=version),
                                          request("tools/call", 2, name="list_customers"))
            self.assertEqual(begin["result"]["protocolVersion"], version)
            data = result["result"]
            self.assertFalse(data["isError"])
            content = json.loads(data["content"][0]["text"])
            self.assertEqual(len(content["customers"]), 1)
            if version in mcp_server.SUPPORTED[:2]:
                self.assertEqual(data["structuredContent"], content)
            else:
                self.assertNotIn("structuredContent", data)

    def test_errors_stay_in_protocol_and_invalid_messages_never_open_files(self):
        with patch("mcp_tools._launch") as launch, patch.object(mcp_server, "MAX_LINE", 250):
            r = self.exchange(b"broken\n", self.init, b"X" * 610 + b"\n", request("not-a-method"),
                              request("tools/call", 3, name="delete"),
                              request("tools/call", None, name="open_file", arguments={"file_ref": "x"}),
                              request("tools/call", 4, name="open_file", arguments={"path":"x"}),
                              request("ping", 7))
            self.assertEqual([p["error"]["code"] for p in (r[0], r[2], r[3], r[4])],
                             [-32700, -32600, -32601, -32602])
            self.assertTrue(r[-2]["result"]["isError"])
            self.assertEqual(r[-1]["result"], {})
            launch.assert_not_called()

    def test_copied_json_and_toml_match_windows_launch_with_spaces(self):
        with patch.object(mcp_dialog.sys, "frozen", True, create=True), \
             patch.object(mcp_dialog.sys, "executable", r"C:\Apps With Space\桔子搜索.exe"):
            spec = json.loads(mcp_dialog.mcp_json())["mcpServers"]["juzi_search"]
            self.assertEqual(spec, tomllib.loads(mcp_dialog.codex_toml())["mcp_servers"]["juzi_search"])
            self.assertEqual(spec["args"], ["--mcp"])
            self.assertEqual(spec["command"], mcp_dialog.sys.executable)
