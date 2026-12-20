# SPDX-License-Identifier: GPL-3.0-or-later
"""Loopback server: authenticates each client, then hands its requests to Blender's main
thread through a bounded queue. No bpy here: the executor is injected (testable outside Blender)."""

import json
import os
import queue
import secrets
import socket
import threading
import time

from . import wire

HANDSHAKE_TIMEOUT = 5.0
CALL_TIMEOUT = 300.0  # same as the Rust client's


def short_error(e):
    return f"{type(e).__name__}: {e}"[:200]


def write_session(directory, port, key):
    """Writes `<pid>.json` atomically; the folder lives in the user's profile (user-only ACL)."""
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{os.getpid()}.json")
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"pid": os.getpid(), "port": port, "key": key.hex()}, f)
    os.replace(tmp, path)
    return path


class Server:
    def __init__(self, execute, session_dir, max_clients=8, queue_size=64):
        self._execute = execute  # (op, args) -> JSON-able result; called on the main thread only
        self._queue = queue.Queue(queue_size)
        self._slots = threading.BoundedSemaphore(max_clients)
        self._stop = threading.Event()
        self.executed = 0
        self.key = secrets.token_bytes(32)
        self._sock = socket.create_server(("127.0.0.1", 0))  # loopback only, ephemeral port
        self.port = self._sock.getsockname()[1]
        self.session_path = write_session(session_dir, self.port, self.key)
        threading.Thread(target=self._accept, name="bmcp-accept", daemon=True).start()

    # -- socket threads -------------------------------------------------------------------
    def _accept(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            if not self._slots.acquire(blocking=False):
                conn.close()
                continue
            threading.Thread(target=self._serve, args=(conn,), name="bmcp-client", daemon=True).start()

    def _serve(self, conn):
        try:
            with conn:
                conn.settimeout(HANDSHAKE_TIMEOUT)
                wire.server_handshake(conn, self.key)
                conn.settimeout(None)
                while not self._stop.is_set():
                    wire.write_frame(conn, self._submit(wire.read_frame(conn)))
        except (OSError, wire.ProtocolError):
            pass  # unauthenticated, oversized or closed: drop the connection, nothing ran
        finally:
            self._slots.release()

    def _submit(self, raw):
        try:
            req = json.loads(raw)
            rid, op, args = req["id"], req["op"], req.get("args", {})
            if not isinstance(op, str) or not isinstance(args, dict):
                raise TypeError("op must be a string and args an object")
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            return _reply(None, err="bad request: " + short_error(e))
        box, done = {}, threading.Event()
        try:
            self._queue.put((op, args, box, done), timeout=5)
        except queue.Full:
            return _reply(rid, err="Blender busy: too many queued calls")
        if not done.wait(CALL_TIMEOUT):
            return _reply(rid, err="timeout: Blender did not run the call (modal dialog open?)")
        return _reply(rid, **box)

    # -- main thread ----------------------------------------------------------------------
    def _run(self, item):
        op, args, box, done = item
        try:
            box["ok"] = self._execute(op, args)
        except Exception as e:  # reported to the client, Blender keeps running
            box["err"] = short_error(e)
        finally:
            self.executed += 1
            done.set()

    def drain(self, budget=0.02):
        """GUI timer callback body: runs queued calls for at most `budget` seconds."""
        end = time.monotonic() + budget
        while time.monotonic() < end:
            try:
                self._run(self._queue.get_nowait())
            except queue.Empty:
                return

    def serve_forever(self):
        """Headless: blocks the main thread, running calls as they arrive."""
        while not self._stop.is_set():
            try:
                self._run(self._queue.get(timeout=0.2))
            except queue.Empty:
                continue

    def close(self):
        self._stop.set()
        self._sock.close()
        try:
            os.remove(self.session_path)
        except OSError:
            pass


def _reply(rid, **fields):
    try:
        return json.dumps({"id": rid, **fields}, separators=(",", ":")).encode()
    except (TypeError, ValueError) as e:
        return json.dumps({"id": rid, "err": "result not serialisable: " + short_error(e)}).encode()
