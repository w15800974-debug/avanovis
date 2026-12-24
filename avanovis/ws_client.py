"""Zero-dependency RFC 6455 WebSocket client (supports TLS, HTTP CONNECT proxy, fragmentation)."""

from __future__ import annotations

import base64
import hashlib
import os
import select
import socket
import ssl
import struct
import threading
import urllib.parse

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class WebSocketError(Exception):
    """Raised on WebSocket protocol or transport errors."""


class WebSocketClosed(WebSocketError):
    """Raised when the WebSocket connection is closed."""

    def __init__(self, code: int = 1000, reason: str = "") -> None:
        self.code = code
        self.reason = reason
        super().__init__(f"WebSocket closed ({code}): {reason}")


def _read_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise WebSocketClosed(1006, "اتصال توسط سرور قطع شد")
        buf.extend(chunk)
    return bytes(buf)


def _proxy_for_host(scheme: str, host: str) -> str | None:
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    if no_proxy:
        host_l = host.lower()
        for entry in no_proxy.split(","):
            entry = entry.strip().lower()
            if not entry:
                continue
            if entry == "*" or host_l == entry or host_l.endswith("." + entry.lstrip(".")):
                return None
    if scheme == "wss":
        return (
            os.environ.get("HTTPS_PROXY")
            or os.environ.get("https_proxy")
            or os.environ.get("ALL_PROXY")
            or os.environ.get("all_proxy")
        )
    return (
        os.environ.get("HTTP_PROXY")
        or os.environ.get("http_proxy")
        or os.environ.get("ALL_PROXY")
        or os.environ.get("all_proxy")
    )


def _open_tcp_or_proxy(scheme: str, host: str, port: int, timeout: float) -> socket.socket:
    proxy_url = _proxy_for_host(scheme, host)
    if proxy_url and proxy_url.lower().startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(proxy_url)
        p_host = parsed.hostname
        p_port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if p_host:
            sock = socket.create_connection((p_host, p_port), timeout=timeout)
            if parsed.scheme == "https":
                ctx = ssl.create_default_context()
                sock = ctx.wrap_socket(sock, server_hostname=p_host)
            connect_req = (
                f"CONNECT {host}:{port} HTTP/1.1\r\n"
                f"Host: {host}:{port}\r\n"
                f"Proxy-Connection: Keep-Alive\r\n"
            )
            if parsed.username is not None:
                user = urllib.parse.unquote(parsed.username)
                pw = urllib.parse.unquote(parsed.password or "")
                cred = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
                connect_req += f"Proxy-Authorization: Basic {cred}\r\n"
            connect_req += "\r\n"
            sock.sendall(connect_req.encode("ascii"))
            resp = bytearray()
            while b"\r\n\r\n" not in resp:
                chunk = sock.recv(4096)
                if not chunk:
                    sock.close()
                    raise WebSocketError("Proxy closed connection during CONNECT")
                resp.extend(chunk)
                if len(resp) > 65536:
                    sock.close()
                    raise WebSocketError("Proxy response headers too large")
            status_line = bytes(resp).split(b"\r\n", 1)[0].decode("latin1", "replace")
            if " 200" not in status_line:
                sock.close()
                raise WebSocketError(f"Proxy CONNECT failed: {status_line}")
            return sock
    return socket.create_connection((host, port), timeout=timeout)


class SimpleWebSocket:
    """Thread-safe synchronous RFC 6455 client."""

    def __init__(self, url: str, headers: dict[str, str] | None = None, timeout: float = 20.0) -> None:
        self.url = url
        self.headers = dict(headers or {})
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._closed = False
        self._buffer = bytearray()

    def connect(self) -> None:
        parsed = urllib.parse.urlparse(self.url)
        if parsed.scheme not in ("ws", "wss"):
            raise WebSocketError(f"Unsupported WebSocket scheme: {parsed.scheme}")
        host = parsed.hostname
        if not host:
            raise WebSocketError("Missing hostname in WebSocket URL")
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        raw_sock = _open_tcp_or_proxy(parsed.scheme, host, port, self.timeout)
        try:
            raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

        if parsed.scheme == "wss":
            ctx = ssl.create_default_context()
            sock: socket.socket = ctx.wrap_socket(raw_sock, server_hostname=host)
        else:
            sock = raw_sock

        sock.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_hdr = host if (parsed.scheme == "wss" and port == 443) or (parsed.scheme == "ws" and port == 80) else f"{host}:{port}"

        req_lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host_hdr}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        for h_k, h_v in self.headers.items():
            req_lines.append(f"{h_k}: {h_v}")
        req_lines.append("")
        req_lines.append("")
        sock.sendall("\r\n".join(req_lines).encode("latin1"))

        resp_buf = bytearray()
        while b"\r\n\r\n" not in resp_buf:
            chunk = sock.recv(4096)
            if not chunk:
                sock.close()
                raise WebSocketError("اتصال در حین handshake قطع شد")
            resp_buf.extend(chunk)
            if len(resp_buf) > 65536:
                sock.close()
                raise WebSocketError("پاسخ handshake بسیار بزرگ است")

        head, rest = bytes(resp_buf).split(b"\r\n\r\n", 1)
        self._buffer = bytearray(rest)
        lines = head.decode("latin1", "replace").split("\r\n")
        status_line = lines[0]
        parts = status_line.split(" ", 2)
        if len(parts) < 2 or parts[1] != "101":
            sock.close()
            raise WebSocketError(f"Handshake failed: {status_line}")

        resp_headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                resp_headers[k.strip().lower()] = v.strip()

        expected_accept = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        if resp_headers.get("sec-websocket-accept") != expected_accept:
            sock.close()
            raise WebSocketError("Invalid Sec-WebSocket-Accept header")

        # Keep socket read timeout responsive for shutdown loops
        sock.settimeout(None)
        self._sock = sock

    def set_timeout(self, timeout: float | None) -> None:
        if self._sock is not None:
            self._sock.settimeout(timeout)

    def wait_readable(self, timeout: float = 0.5) -> bool:
        """Return True if buffered bytes or socket data are ready to read without corrupting frame boundaries."""
        if self._buffer:
            return True
        sock = self._sock
        if sock is None:
            return False
        try:
            readable, _, _ = select.select([sock], [], [], timeout)
            return bool(readable)
        except (OSError, ValueError):
            return False

    def _read_bytes(self, n: int) -> bytes:
        if self._buffer:
            if len(self._buffer) >= n:
                out = bytes(self._buffer[:n])
                del self._buffer[:n]
                return out
            out_buf = bytearray(self._buffer)
            self._buffer.clear()
            rem = n - len(out_buf)
            sock = self._sock
            if sock is None:
                raise WebSocketClosed(1006, "Socket closed")
            out_buf.extend(_read_exact(sock, rem))
            return bytes(out_buf)
        sock = self._sock
        if sock is None:
            raise WebSocketClosed(1006, "Socket closed")
        return _read_exact(sock, n)

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._closed or self._sock is None:
            raise WebSocketClosed(1006, "Socket already closed")
        header = bytearray()
        header.append(0x80 | (opcode & 0x0F))
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytearray(length)
        # Fast mask using int XOR when payload is sizeable
        if length >= 8:
            full_len = (length // 4) * 4
            m4 = mask * (length // 4)
            masked[:full_len] = (
                int.from_bytes(payload[:full_len], "big")
                ^ int.from_bytes(m4, "big")
            ).to_bytes(full_len, "big")
            for i in range(full_len, length):
                masked[i] = payload[i] ^ mask[i & 3]
        else:
            for i in range(length):
                masked[i] = payload[i] ^ mask[i & 3]
        frame = bytes(header) + bytes(masked)
        with self._send_lock:
            if self._sock is None:
                raise WebSocketClosed(1006, "Socket already closed")
            self._sock.sendall(frame)

    def send_text(self, text: str) -> None:
        self._send_frame(OP_TEXT, text.encode("utf-8"))

    def send_binary(self, data: bytes) -> None:
        self._send_frame(OP_BINARY, data)

    def send_ping(self, data: bytes = b"") -> None:
        self._send_frame(OP_PING, data)

    def recv_message(self) -> tuple[int, bytes]:
        """Receive one complete WebSocket message (handling fragmentation and ping/pong).

        Returns (opcode, payload) where opcode is OP_TEXT or OP_BINARY.
        Raises WebSocketClosed on close frame or EOF.
        """
        frag_opcode: int | None = None
        frag_buf = bytearray()

        while True:
            b0, b1 = self._read_bytes(2)
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", self._read_bytes(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", self._read_bytes(8))
            mask_key = self._read_bytes(4) if masked else b""
            payload = self._read_bytes(length) if length else b""
            if masked and payload:
                payload = bytes(payload[i] ^ mask_key[i & 3] for i in range(len(payload)))

            if opcode == OP_CLOSE:
                code = 1005
                reason = ""
                if len(payload) >= 2:
                    (code,) = struct.unpack("!H", payload[:2])
                    reason = payload[2:].decode("utf-8", "replace")
                if not self._closed:
                    try:
                        self._send_frame(OP_CLOSE, payload[:2] if len(payload) >= 2 else b"")
                    except OSError:
                        pass
                    self._closed = True
                self.close_socket()
                raise WebSocketClosed(code, reason)

            if opcode == OP_PING:
                try:
                    self._send_frame(OP_PONG, payload[:125])
                except (OSError, WebSocketError):
                    pass
                continue

            if opcode == OP_PONG:
                continue

            if opcode in (OP_TEXT, OP_BINARY):
                if fin and frag_opcode is None:
                    return opcode, payload
                frag_opcode = opcode
                frag_buf.extend(payload)
            elif opcode == OP_CONT:
                if frag_opcode is None:
                    raise WebSocketError("Unexpected continuation frame")
                frag_buf.extend(payload)
                if fin:
                    out_op = frag_opcode
                    out_data = bytes(frag_buf)
                    frag_opcode = None
                    frag_buf.clear()
                    return out_op, out_data
            else:
                raise WebSocketError(f"Unknown WebSocket opcode: {opcode}")

    def close(self, code: int = 1000, reason: str = "") -> None:
        if not self._closed:
            self._closed = True
            try:
                payload = struct.pack("!H", code) + reason.encode("utf-8")[:123]
                self._send_frame(OP_CLOSE, payload)
            except (OSError, WebSocketError):
                pass
        self.close_socket()

    def close_socket(self) -> None:
        self._closed = True
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
