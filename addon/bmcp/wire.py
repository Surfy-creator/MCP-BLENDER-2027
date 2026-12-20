# SPDX-License-Identifier: GPL-3.0-or-later
"""Framing and mutual HMAC handshake. Mirror of src/proto.rs (see its doc for the exchange)."""

import hashlib
import hmac
import secrets
import struct

MAX_FRAME = 16 << 20
MAGIC = b"bmcp1"
NONCE_LEN = 32
TAG_LEN = 32


class ProtocolError(Exception):
    pass


def recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(n - len(buf), 1 << 20))
        if not chunk:
            raise ProtocolError("connection closed")
        buf += chunk
    return bytes(buf)


def read_frame(sock, max_len=MAX_FRAME):
    (n,) = struct.unpack(">I", recv_exact(sock, 4))
    if n > max_len:
        raise ProtocolError("frame too large")
    return recv_exact(sock, n)


def write_frame(sock, data):
    if len(data) > MAX_FRAME:
        raise ProtocolError("frame too large")
    sock.sendall(struct.pack(">I", len(data)) + data)


def proof(key, role, first, second):
    return hmac.new(key, b"bmcp1/" + role + first + second, hashlib.sha256).digest()


def server_handshake(sock, key):
    """Raises ProtocolError unless the peer proves it holds `key`; then proves it back."""
    ns = secrets.token_bytes(NONCE_LEN)
    write_frame(sock, MAGIC + ns)
    msg = read_frame(sock, NONCE_LEN + TAG_LEN)
    nc, tag = msg[:NONCE_LEN], msg[NONCE_LEN:]
    if len(msg) != NONCE_LEN + TAG_LEN or not hmac.compare_digest(tag, proof(key, b"client", ns, nc)):
        raise ProtocolError("authentication failed")
    write_frame(sock, proof(key, b"server", nc, ns))
