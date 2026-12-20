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

HANDSHAKE_TIMEOUT = 5.0  # whole handshake, not per read
CALL_TIMEOUT = 300.0  # same as the Rust client's
MAX_PENDING = 32  # connections still in their handshake
MAX_CLIENTS = 8  # authenticated connections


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


def listen_loopback():
    """127.0.0.1 on an ephemeral port; on Windows no other socket may bind the same port."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    s.bind(("127.0.0.1", 0))
    s.listen()
    return s


class Call:
    """One queued request. `state` moves queued → running → done, or queued → cancelled."""

    def __init__(self, op, args):
        self.op, self.args, self.reply = op, args, {}
        self.state = "queued"
        self.lock = threading.Lock()
        self.done = threading.Event()

    def start(self):
        with self.lock:
            if self.state != "queued":
                return False
            self.state = "running"
            return True

    def cancel(self):
        """True if the call had not started: it will never run."""
        with self.lock:
            if self.state == "queued":
                self.state = "cancelled"
                return True
            return False


class Server:
    def __init__(self, execute, session_dir, call_timeout=CALL_TIMEOUT, queue_size=64):
        self._execute = execute  # (op, args) -> JSON-able result; called on the main thread only
        self._call_timeout = call_timeout
        self._queue = queue.Queue(queue_size)
        self._pending = threading.BoundedSemaphore(MAX_PENDING)
        self._clients = threading.BoundedSemaphore(MAX_CLIENTS)
        self._stop = threading.Event()
        self.executed = 0
        self.key = secrets.token_bytes(32)
        self._sock = listen_loopback()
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
            if not self._pending.acquire(blocking=False):
                conn.close()
                continue
            threading.Thread(target=self._serve, args=(conn,), name="bmcp-client", daemon=True).start()

    def _serve(self, conn):
        with conn:
            try:
                wire.server_handshake(conn, self.key, time.monotonic() + HANDSHAKE_TIMEOUT)
            except (OSError, wire.ProtocolError):
                return  # unauthenticated: dropped, nothing ran
            finally:
                self._pending.release()
            if not self._clients.acquire(blocking=False):
                return
            try:
                conn.settimeout(None)
                while not self._stop.is_set():
                    wire.write_frame(conn, self._submit(wire.read_frame(conn)))
            except (OSError, wire.ProtocolError):
                pass  # oversized frame or closed connection
            finally:
                self._clients.release()

    def _submit(self, raw):
        try:
            req = json.loads(raw)
            rid, op, args = req["id"], req["op"], req.get("args", {})
            if not isinstance(op, str) or not isinstance(args, dict):
                raise TypeError("op must be a string and args an object")
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            return _reply(None, err="bad request: " + short_error(e))
        call = Call(op, args)
        try:
            self._queue.put(call, timeout=5)
        except queue.Full:
            return _reply(rid, err="Blender busy: too many queued calls")
        if call.done.wait(self._call_timeout):
            return _reply(rid, **call.reply)
        if call.cancel():
            return _reply(rid, err="timeout: cancelled before Blender ran it (modal dialog open?)")
        return _reply(rid, err="timeout: still running in Blender; its result is lost")

    # -- main thread ----------------------------------------------------------------------
    def _run(self, call):
        if not call.start():
            return  # cancelled while queued
        try:
            call.reply["ok"] = self._execute(call.op, call.args)
        except Exception as e:  # noqa: BLE001 — op boundary: any error goes back to the client, Blender keeps running
            call.reply["err"] = short_error(e)
        finally:
            self.executed += 1
            call.done.set()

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
