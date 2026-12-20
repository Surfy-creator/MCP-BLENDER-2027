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

    def test_replayed_proof_is_rejected(self):
        c, ns, nc = self.auth()
        wire.read_frame(c)
        recorded = nc + wire.proof(self.s.key, b"client", ns, nc)
        c2 = self.connect()
        wire.read_frame(c2)  # fresh server nonce
        wire.write_frame(c2, recorded)
        self.assert_closed(c2)

    def test_short_proof_is_rejected(self):
        c = self.connect()
        wire.read_frame(c)
        wire.write_frame(c, b"\1" * 10)
        self.assert_closed(c)

    def test_stalled_handshakes_do_not_block_clients(self):
        stalled = [self.connect() for _ in range(srv.MAX_CLIENTS)]
        c, _, _ = self.auth()
        wire.read_frame(c)
        self.assertIn("ok", self.call(c, "x"))
        self.assertEqual(len(stalled), srv.MAX_CLIENTS)

    def test_handshake_has_an_overall_deadline(self):
        old = srv.HANDSHAKE_TIMEOUT
        srv.HANDSHAKE_TIMEOUT = 0.5
        self.addCleanup(setattr, srv, "HANDSHAKE_TIMEOUT", old)
        c = self.connect()
        wire.read_frame(c)
        c.sendall(b"\0\0")  # trickle: half a header, then nothing
        c.settimeout(3)
        self.assert_closed(c)

    def test_close_removes_session_file(self):
        path = self.s.session_path
        self.s.close()
        self.assertFalse(os.path.exists(path))


class TimeoutTest(unittest.TestCase):
    def test_timed_out_call_never_runs_later(self):
        d = tempfile.mkdtemp(prefix="bmcp-test-")
        s = srv.Server(execute, d, call_timeout=0.3)  # no main loop: nothing drains the queue
        self.addCleanup(os.rmdir, d)
        self.addCleanup(s.close)
        c = socket.create_connection(("127.0.0.1", s.port), timeout=5)
        self.addCleanup(c.close)
        ns = wire.read_frame(c)[len(wire.MAGIC):]
        nc = os.urandom(32)
        wire.write_frame(c, nc + wire.proof(s.key, b"client", ns, nc))
        wire.read_frame(c)
        wire.write_frame(c, json.dumps({"id": 1, "op": "x"}).encode())
        self.assertIn("cancelled before Blender ran it", json.loads(wire.read_frame(c))["err"])
        s.drain(budget=0.5)
        self.assertEqual(s.executed, 0)


if __name__ == "__main__":
    unittest.main()
