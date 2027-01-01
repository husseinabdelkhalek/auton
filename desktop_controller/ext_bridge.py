from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading
import time
from typing import Any

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_ALLOWED_ORIGIN_PREFIXES = (
    "chrome-extension://",
    "edge-extension://",
    "moz-extension://",
)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("WebSocket closed")
        buf.extend(chunk)
    return bytes(buf)


def _ws_read_frame(sock: socket.socket) -> tuple[int, bytes]:
    """Read a single RFC 6455 WebSocket frame (supporting fragmented messages)."""
    full_payload = bytearray()
    first_opcode: int | None = None

    while True:
        b1, b2 = _recv_exact(sock, 2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F

        if length == 126:
            length = struct.unpack("!H", _recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _recv_exact(sock, 8))[0]

        if length > 8 * 1024 * 1024:
            raise ValueError("WebSocket frame exceeds 8MB limit")

        mask_key = _recv_exact(sock, 4) if masked else b""
        payload = _recv_exact(sock, length) if length else b""
        if masked and payload:
            payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

        if first_opcode is None:
            first_opcode = opcode
        full_payload.extend(payload)
        if fin or opcode >= 0x8:
            return first_opcode, bytes(full_payload)


def _ws_send_frame(sock: socket.socket, payload: bytes, opcode: int = 0x1) -> None:
    """Send an unmasked server-to-client RFC 6455 WebSocket frame."""
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    sock.sendall(bytes(header) + payload)


class ExtensionBridgeServer:
    """
    Pure-stdlib localhost WebSocket server for Antigravity Pilot's Manifest V3 browser extension.
    - Binds strictly to 127.0.0.1 (never exposed to LAN).
    - Rejects arbitrary web page Origins (only extension origins or local non-browser clients).
    - Provides synchronous thread-safe RPC (`call(action, params)`) for `DesktopBridge`.
    """

    def __init__(self, port: int = 47892, auth_token: str = "") -> None:
        self.port = int(port)
        self.auth_token = auth_token
        self._srv_sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._stop_event = threading.Event()

        self._lock = threading.Lock()
        self._client_sock: socket.socket | None = None
        self._client_info: dict[str, Any] = {}
        self._connected_at: float = 0.0
        self._last_ping_at: float = 0.0
        self._seq = 0
        self._pending: dict[int, tuple[threading.Event, dict[str, Any]]] = {}

    def start(self) -> int:
        self._stop_event.clear()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", self.port))
        srv.listen(4)
        srv.settimeout(0.6)
        self._srv_sock = srv
        self._accept_thread = threading.Thread(target=self._accept_loop, name="PilotExtBridgeWS", daemon=True)
        self._accept_thread.start()
        return self.port

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            if self._client_sock is not None:
                try:
                    self._client_sock.close()
                except Exception:
                    pass
                self._client_sock = None
            for ev, box in self._pending.values():
                box["res"] = {"ok": False, "error": "Extension bridge shutting down."}
                ev.set()
            self._pending.clear()
        if self._srv_sock is not None:
            try:
                self._srv_sock.close()
            except Exception:
                pass
            self._srv_sock = None

    def is_connected(self) -> bool:
        with self._lock:
            return self._client_sock is not None

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "connected": self._client_sock is not None,
                "port": self.port,
                "agent": self._client_info.get("agent", ""),
                "version": self._client_info.get("version", ""),
                "connected_at": self._connected_at,
                "last_ping_at": self._last_ping_at,
            }

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set() and self._srv_sock is not None:
            try:
                conn, _addr = self._srv_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(conn,), name="PilotExtClient", daemon=True).start()

    def _handshake(self, conn: socket.socket) -> tuple[bool, str]:
        conn.settimeout(3.0)
        raw = b""
        while b"\r\n\r\n" not in raw and len(raw) < 8192:
            chunk = conn.recv(2048)
            if not chunk:
                return False, "empty handshake"
            raw += chunk

        header_text = raw.split(b"\r\n\r\n", 1)[0].decode("latin-1", errors="replace")
        headers: dict[str, str] = {}
        for line in header_text.split("\r\n")[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        origin = headers.get("origin", "")
        if origin and not any(origin.startswith(p) for p in _ALLOWED_ORIGIN_PREFIXES):
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return False, f"disallowed origin: {origin}"

        ws_key = headers.get("sec-websocket-key", "")
        if not ws_key:
            conn.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            return False, "missing Sec-WebSocket-Key"

        accept = base64.b64encode(hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        )
        conn.sendall(resp.encode("ascii"))
        conn.settimeout(None)
        return True, origin

    def _handle_client(self, conn: socket.socket) -> None:
        try:
            ok, origin = self._handshake(conn)
            if not ok:
                conn.close()
                return

            with self._lock:
                old = self._client_sock
                self._client_sock = conn
                self._client_info = {"origin": origin}
                self._connected_at = time.time()
                self._last_ping_at = self._connected_at
            if old is not None and old is not conn:
                try:
                    old.close()
                except Exception:
                    pass

            while not self._stop_event.is_set():
                opcode, payload = _ws_read_frame(conn)
                if opcode == 0x8:  # Close
                    break
                if opcode == 0x9:  # Ping
                    with self._lock:
                        if self._client_sock is conn:
                            _ws_send_frame(conn, payload, opcode=0xA)
                    continue
                if opcode != 0x1:  # Text frame
                    continue

                try:
                    msg = json.loads(payload.decode("utf-8", errors="replace"))
                except Exception:
                    continue

                mtype = msg.get("type")
                if mtype == "hello":
                    tok = str(msg.get("token") or "")
                    if tok and self.auth_token and tok != self.auth_token:
                        break
                    with self._lock:
                        self._client_info.update({
                            "agent": str(msg.get("agent") or "extension"),
                            "version": str(msg.get("version") or ""),
                        })
                        if self._client_sock is conn:
                            _ws_send_frame(conn, json.dumps({"type": "welcome", "ok": True}).encode("utf-8"))
                    continue

                if mtype == "ping":
                    with self._lock:
                        self._last_ping_at = time.time()
                        if self._client_sock is conn:
                            _ws_send_frame(conn, json.dumps({"type": "pong", "ts": time.time()}).encode("utf-8"))
                    continue

                req_id = msg.get("id")
                if req_id is not None:
                    with self._lock:
                        entry = self._pending.pop(int(req_id), None)
                    if entry is not None:
                        ev, box = entry
                        box["res"] = msg.get("res") or {"ok": False, "error": "Empty extension response"}
                        ev.set()
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass
            with self._lock:
                if self._client_sock is conn:
                    self._client_sock = None
                    for ev, box in self._pending.values():
                        box["res"] = {"ok": False, "error": "Browser extension disconnected."}
                        ev.set()
                    self._pending.clear()

    def call(self, action: str, params: dict[str, Any] | None = None, timeout_s: float = 8.0) -> dict[str, Any]:
        ev = threading.Event()
        box: dict[str, Any] = {}
        with self._lock:
            sock = self._client_sock
            if sock is None:
                return {"ok": False, "error": "Browser extension is not connected."}
            self._seq += 1
            req_id = self._seq
            self._pending[req_id] = (ev, box)
            try:
                frame_bytes = json.dumps(
                    {"id": req_id, "action": action, "params": params or {}},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                _ws_send_frame(sock, frame_bytes, opcode=0x1)
            except Exception as exc:
                self._pending.pop(req_id, None)
                return {"ok": False, "error": f"Extension send failed: {exc}"}

        if not ev.wait(timeout=max(0.5, float(timeout_s))):
            with self._lock:
                self._pending.pop(req_id, None)
            return {"ok": False, "timeout": True, "error": f"Extension action '{action}' timed out after {timeout_s:.1f}s."}

        return box.get("res") or {"ok": False, "error": "No response from browser extension."}
