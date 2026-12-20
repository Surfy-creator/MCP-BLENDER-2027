# SPDX-License-Identifier: GPL-3.0-or-later
"""Server tests without Blender: `python -m unittest discover -s addon/tests` (stdlib only)."""

import json
import os
import socket
import struct
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from bmcp import server as srv  # noqa: E402
from bmcp import wire  # noqa: E402


def execute(op, args):
    if op == "fail":
        raise ValueError("boom")
    return {"op": op, "args": args}


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="bmcp-test-")
        self.s = srv.Server(execute, self.dir)
        threading.Thread(target=self.s.serve_forever, daemon=True).start()

    def tearDown(self):
        self.s.close()
        os.rmdir(self.dir)

    def connect(self):
        c = socket.create_connection(("127.0.0.1", self.s.port), timeout=5)
        self.addCleanup(c.close)
        return c

    def auth(self, key=None, role=b"client"):
        c = self.connect()
        hello = wire.read_frame(c)
        ns = hello[len(wire.MAGIC):]
        nc = os.urandom(32)
        wire.write_frame(c, nc + wire.proof(key or self.s.key, role, ns, nc))
        return c, ns, nc

    def call(self, c, op, args=None, rid=1):
        wire.write_frame(c, json.dumps({"id": rid, "op": op, "args": args or {}}).encode())
        return json.loads(wire.read_frame(c))

    def assert_closed(self, c):
        with self.assertRaises((wire.ProtocolError, OSError)):
            wire.read_frame(c)

    def test_session_file_and_loopback(self):
        with open(self.s.session_path) as f:
            data = json.load(f)
        self.assertEqual((data["port"], data["key"]), (self.s.port, self.s.key.hex()))
        self.assertEqual(self.s._sock.getsockname()[0], "127.0.0.1")

    def test_authenticated_call_and_server_proof(self):
        c, ns, nc = self.auth()
        self.assertEqual(wire.read_frame(c), wire.proof(self.s.key, b"server", nc, ns))
        self.assertEqual(self.call(c, "x", {"a": 1}), {"id": 1, "ok": {"op": "x", "args": {"a": 1}}})

    def test_wrong_key_runs_nothing(self):
        c, _, _ = self.auth(key=b"\0" * 32)
        self.assert_closed(c)
        self.assertEqual(self.s.executed, 0)

    def test_reflected_role_label_is_rejected(self):
        c, _, _ = self.auth(role=b"server")
        self.assert_closed(c)
        self.assertEqual(self.s.executed, 0)

    def test_command_before_handshake_runs_nothing(self):
        c = self.connect()
        wire.read_frame(c)
        wire.write_frame(c, json.dumps({"id": 1, "op": "x"}).encode())
        self.assert_closed(c)
        self.assertEqual(self.s.executed, 0)

    def test_oversized_frame_closes_connection(self):
        c, _, _ = self.auth()
        wire.read_frame(c)
        c.sendall(struct.pack(">I", 0xFFFFFFFF))
        self.assert_closed(c)
        c2, _, _ = self.auth()
        wire.read_frame(c2)
        self.assertIn("ok", self.call(c2, "still-alive"))

    def test_malformed_request_keeps_connection(self):
        c, _, _ = self.auth()
        wire.read_frame(c)
        for raw in (b"{not json", b"[1,2]", b'{"id":1,"op":2}', b'{"id":1,"op":"x","args":[]}'):
            wire.write_frame(c, raw)
            self.assertTrue(json.loads(wire.read_frame(c))["err"].startswith("bad request"))
        self.assertEqual(self.s.executed, 0)
        self.assertIn("ok", self.call(c, "x"))

    def test_op_error_is_one_line(self):
        c, _, _ = self.auth()
        wire.read_frame(c)
        self.assertEqual(self.call(c, "fail"), {"id": 1, "err": "ValueError: boom"})

    def test_close_removes_session_file(self):
        path = self.s.session_path
        self.s.close()
        self.assertFalse(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
