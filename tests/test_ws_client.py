"""Unit tests for the zero-dependency RFC 6455 WebSocket client."""

from __future__ import annotations

import base64
import hashlib
import socket
import struct
import threading
import unittest

from avanovis.ws_client import OP_BINARY, OP_CLOSE, OP_CONT, OP_PING, OP_PONG, OP_TEXT, SimpleWebSocket, WS_GUID, WebSocketClosed, WebSocketError


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise EOFError("Client closed early")
        buf.extend(chunk)
    return bytes(buf)


def _read_client_frame(conn: socket.socket) -> tuple[int, bytes]:
    b0, b1 = _recv_exact(conn, 2)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    if length == 126:
        (length,) = struct.unpack("!H", _recv_exact(conn, 2))
    elif length == 127:
        (length,) = struct.unpack("!Q", _recv_exact(conn, 8))
    mask = _recv_exact(conn, 4) if masked else b""
    payload = _recv_exact(conn, length) if length else b""
    if masked and payload:
        payload = bytes(payload[i] ^ mask[i & 3] for i in range(len(payload)))
    return opcode, payload


def _send_server_frame(conn: socket.socket, opcode: int, payload: bytes, fin: bool = True) -> None:
    head = bytearray()
    head.append((0x80 if fin else 0x00) | opcode)
    n = len(payload)
    if n < 126:
        head.append(n)
    elif n < 65536:
        head.append(126)
        head.extend(struct.pack("!H", n))
    else:
        head.append(127)
        head.extend(struct.pack("!Q", n))
    conn.sendall(bytes(head) + payload)


def _do_server_handshake(conn: socket.socket) -> str:
    data = bytearray()
    while b"\r\n\r\n" not in data:
        data.extend(conn.recv(4096))
    req = bytes(data).decode("latin1")
    key = ""
    for line in req.split("\r\n"):
        if line.lower().startswith("sec-websocket-key:"):
            key = line.split(":", 1)[1].strip()
    accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
    conn.sendall(
        (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        ).encode("latin1")
    )
    return req


class TestSimpleWebSocket(unittest.TestCase):
    def test_echo_fragmentation_ping_and_close(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        got: dict[str, object] = {}

        def _server() -> None:
            conn, _ = srv.accept()
            try:
                _do_server_handshake(conn)
                op, payload = _read_client_frame(conn)
                got["text"] = (op, payload.decode("utf-8"))
                # Send ping first; client must auto-reply pong
                _send_server_frame(conn, OP_PING, b"hi")
                p_op, p_data = _read_client_frame(conn)
                got["pong"] = (p_op, p_data)
                # Send fragmented UTF-8 Persian + English message
                part1 = "سلام ".encode("utf-8")
                part2 = "Docker و API!".encode("utf-8")
                _send_server_frame(conn, OP_TEXT, part1, fin=False)
                _send_server_frame(conn, OP_CONT, part2, fin=True)
                # Send close
                _send_server_frame(conn, OP_CLOSE, struct.pack("!H", 1000) + b"bye")
            finally:
                conn.close()
                srv.close()

        t = threading.Thread(target=_server, daemon=True)
        t.start()

        ws = SimpleWebSocket(f"ws://127.0.0.1:{port}/test")
        ws.connect()
        ws.send_text("تست پیام فارسی with English")
        op, data = ws.recv_message()
        self.assertEqual(op, OP_TEXT)
        self.assertEqual(data.decode("utf-8"), "سلام Docker و API!")
        with self.assertRaises(WebSocketClosed) as ctx:
            ws.recv_message()
        self.assertEqual(ctx.exception.code, 1000)
        t.join(timeout=2)
        self.assertEqual(got["text"], (OP_TEXT, "تست پیام فارسی with English"))
        self.assertEqual(got["pong"], (OP_PONG, b"hi"))

    def test_large_binary_frame_and_handshake_error(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        payload = bytes(range(256)) * 20  # 5120 bytes (> 126)

        def _server() -> None:
            conn, _ = srv.accept()
            try:
                _do_server_handshake(conn)
                op, data = _read_client_frame(conn)
                _send_server_frame(conn, op, data)
            finally:
                conn.close()
                srv.close()

        t = threading.Thread(target=_server, daemon=True)
        t.start()
        ws = SimpleWebSocket(f"ws://127.0.0.1:{port}/bin")
        ws.connect()
        ws.send_binary(payload)
        op, echoed = ws.recv_message()
        self.assertEqual(op, OP_BINARY)
        self.assertEqual(echoed, payload)
        ws.close()
        t.join(timeout=2)

        # Verify non-101 rejection
        srv2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv2.bind(("127.0.0.1", 0))
        srv2.listen(1)
        p2 = srv2.getsockname()[1]

        def _reject() -> None:
            conn, _ = srv2.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            conn.close()
            srv2.close()

        t2 = threading.Thread(target=_reject, daemon=True)
        t2.start()
        with self.assertRaises(WebSocketError):
            SimpleWebSocket(f"ws://127.0.0.1:{p2}/deny").connect()
        t2.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
