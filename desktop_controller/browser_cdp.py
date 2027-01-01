from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

CREATE_NO_WINDOW = 0x08000000


def _find_browser_exe(browser: str = "chrome") -> str:
    b = browser.strip().lower()
    brave_paths = [
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
        str(Path.home() / r"AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe"),
        "brave.exe",
    ]
    chrome_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        str(Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe"),
        "chrome.exe",
    ]
    edge_paths = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "msedge.exe",
    ]

    if b == "edge":
        candidates = edge_paths + brave_paths + chrome_paths
    elif b == "brave":
        candidates = brave_paths + chrome_paths + edge_paths
    else:
        candidates = chrome_paths + brave_paths + edge_paths

    for c in candidates:
        if Path(c).exists():
            return c
        found = shutil.which(c)
        if found:
            return found
    raise FileNotFoundError(f"Browser executable not found for '{browser}'.")


def _http_json(url: str, method: str = "GET", timeout_s: float = 2.5) -> Any:
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _ensure_cdp_port(browser: str = "chrome", port: int = 9222, launch_if_needed: bool = True) -> dict[str, Any]:
    base = f"http://127.0.0.1:{port}"
    try:
        ver = _http_json(f"{base}/json/version", timeout_s=1.2)
        return {"ok": True, "version": ver, "launched": False}
    except Exception:
        if not launch_if_needed:
            return {"ok": False, "error": f"CDP port {port} is not listening."}

    exe = _find_browser_exe(browser)
    profile_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AntigravityPilot" / "BrowserProfile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(
        [
            exe,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
        ],
        close_fds=True,
        creationflags=CREATE_NO_WINDOW,
    )

    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        try:
            ver = _http_json(f"{base}/json/version", timeout_s=1.0)
            return {"ok": True, "version": ver, "launched": True}
        except Exception:
            time.sleep(0.25)
    return {"ok": False, "error": f"Launched {browser}, but CDP port {port} did not open within 6s."}


class _CDPWebSocket:
    """Minimal pure-stdlib RFC 6455 WebSocket client for localhost CDP control."""

    def __init__(self, ws_url: str, timeout_s: float = 12.0) -> None:
        parsed = urllib.parse.urlparse(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        self.sock = socket.create_connection((host, port), timeout=timeout_s)
        self.sock.settimeout(timeout_s)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(handshake.encode("ascii"))

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("CDP WebSocket handshake closed unexpectedly.")
            buf += chunk
        header = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        if "101" not in header.splitlines()[0]:
            raise ConnectionError(f"CDP WebSocket upgrade failed: {header.splitlines()[0]}")
        self._leftover = buf.split(b"\r\n\r\n", 1)[1]
        self._msg_id = 0

    def _recv_exact(self, n: int) -> bytes:
        out = bytearray()
        if self._leftover:
            take = min(n, len(self._leftover))
            out.extend(self._leftover[:take])
            self._leftover = self._leftover[take:]
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise ConnectionError("CDP WebSocket closed while reading frame.")
            out.extend(chunk)
        return bytes(out)

    def _send_frame(self, payload: bytes, opcode: int = 0x1) -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> str:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            data = self._recv_exact(length)
            if masked:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))

            if opcode == 0x8:  # Close
                raise ConnectionError("CDP WebSocket closed by browser.")
            if opcode == 0x9:  # Ping -> Pong
                self._send_frame(data, opcode=0xA)
                continue
            if opcode == 0xA:  # Pong
                continue
            fragments.append(data)
            if fin:
                return b"".join(fragments).decode("utf-8", errors="replace")

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._msg_id += 1
        req_id = self._msg_id
        self._send_frame(json.dumps({"id": req_id, "method": method, "params": params or {}}).encode("utf-8"))
        while True:
            msg = json.loads(self._recv_message())
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} error: {msg['error']}")
                return msg.get("result", {})

    def close(self) -> None:
        try:
            self._send_frame(b"", opcode=0x8)
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


def _get_page_targets(port: int) -> list[dict[str, Any]]:
    items = _http_json(f"http://127.0.0.1:{port}/json/list", timeout_s=2.0)
    return [t for t in items if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]


def _pick_target(port: int, url_hint: str = "") -> dict[str, Any]:
    pages = _get_page_targets(port)
    if not pages:
        created = _http_json(f"http://127.0.0.1:{port}/json/new?about:blank", method="PUT", timeout_s=3.0)
        return created
    if url_hint:
        low = url_hint.lower()
        for p in pages:
            if low in str(p.get("url", "")).lower():
                return p
    return pages[0]


def _eval(ws: _CDPWebSocket, expr: str) -> Any:
    res = ws.call(
        "Runtime.evaluate",
        {"expression": expr, "returnByValue": True, "awaitPromise": True},
    )
    if "exceptionDetails" in res:
        raise RuntimeError(str(res["exceptionDetails"]))
    return (res.get("result") or {}).get("value")


def browser_dom_action(
    action: str,
    url: str = "",
    selector: str = "",
    text: str = "",
    js: str = "",
    press_enter: bool = False,
    browser: str = "chrome",
    port: int = 9222,
    launch_if_needed: bool = True,
) -> dict[str, Any]:
    """
    Control a Chromium browser (Chrome/Edge) directly via Chrome DevTools Protocol (CDP):
    instant page navigation, DOM reading, selector/text clicking, React-compatible form filling,
    live SPA fetch/XHR API inspection, and JS execution without blind mouse clicking.
    """
    act = action.strip().lower()
    ready = _ensure_cdp_port(browser=browser, port=int(port), launch_if_needed=launch_if_needed)
    if not ready.get("ok"):
        return ready

    if act == "list_tabs":
        pages = _get_page_targets(int(port))
        return {
            "ok": True,
            "port": port,
            "tabs": [{"id": p.get("id"), "title": p.get("title"), "url": p.get("url")} for p in pages],
        }

    if act in ("open", "navigate"):
        target_url = url.strip()
        if not target_url:
            return {"ok": False, "error": "url is required for open/navigate."}
        if not target_url.startswith(("http://", "https://", "about:", "chrome://")):
            target_url = "https://" + target_url

        if act == "open":
            try:
                encoded = urllib.parse.quote(target_url, safe=":/?&=#%+~")
                created = _http_json(f"http://127.0.0.1:{port}/json/new?{encoded}", method="PUT", timeout_s=4.0)
                ws_url = created.get("webSocketDebuggerUrl")
            except Exception:
                ws_url = None
        else:
            ws_url = None

        if not ws_url:
            target = _pick_target(int(port))
            ws_url = target["webSocketDebuggerUrl"]
            ws = _CDPWebSocket(ws_url)
            try:
                ws.call("Page.enable")
                ws.call("Page.navigate", {"url": target_url})
                for _ in range(25):
                    if _eval(ws, "document.readyState") == "complete":
                        break
                    time.sleep(0.2)
                info = _eval(ws, "({title: document.title, url: location.href})")
            finally:
                ws.close()
            return {"ok": True, "action": act, **(info or {"url": target_url})}

        ws = _CDPWebSocket(ws_url)
        try:
            for _ in range(25):
                if _eval(ws, "document.readyState") == "complete":
                    break
                time.sleep(0.2)
            info = _eval(ws, "({title: document.title, url: location.href})")
        finally:
            ws.close()
        return {"ok": True, "action": act, "new_tab": True, **(info or {"url": target_url})}

    target = _pick_target(int(port), url_hint=url)
    ws = _CDPWebSocket(target["webSocketDebuggerUrl"])
    try:
        if act == "get_content":
            js_code = """
(() => {
  const interactive = [];
  const els = document.querySelectorAll('a, button, input, textarea, select, [role="button"]');
  for (let i = 0; i < els.length && interactive.length < 40; i++) {
    const el = els[i];
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const label = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.name || '').trim().slice(0, 70);
    if (!label && el.tagName !== 'INPUT') continue;
    let sel = el.tagName.toLowerCase();
    if (el.id) sel += '#' + CSS.escape(el.id);
    else if (el.getAttribute('name')) sel += `[name="${el.getAttribute('name')}"]`;
    interactive.push({tag: el.tagName.toLowerCase(), label, selector: sel, href: el.href || ''});
  }
  const codes = Array.from(document.querySelectorAll('pre, code')).map(c => c.innerText.trim()).filter(t => t.length > 15).slice(0, 8);
  const rawTxt = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n');
  return {
    title: document.title,
    url: location.href,
    text: rawTxt.slice(0, 7500),
    code_blocks: codes,
    interactive
  };
})()
"""
            data = _eval(ws, js_code)
            return {"ok": True, "action": act, **(data or {})}

        if act == "click":
            sel_json = json.dumps(selector)
            txt_json = json.dumps(text)
            js_code = f"""
(() => {{
  let el = null;
  const sel = {sel_json};
  const txt = {txt_json}.trim().toLowerCase();
  if (sel) el = document.querySelector(sel);
  if (!el && txt) {{
    const all = Array.from(document.querySelectorAll('a, button, [role="button"], input[type="submit"], li'));
    el = all.find(e => (e.innerText || e.getAttribute('aria-label') || '').trim().toLowerCase() === txt)
      || all.find(e => (e.innerText || e.getAttribute('aria-label') || '').trim().toLowerCase().includes(txt));
  }}
  if (!el) return {{ok: false, error: 'Element not found in DOM'}};
  el.scrollIntoView({{block: 'center'}});
  el.click();
  return {{ok: true, clicked: (el.innerText || el.tagName || '').trim().slice(0, 80), url: location.href}};
}})()
"""
            res = _eval(ws, js_code)
            return res if isinstance(res, dict) else {"ok": True, "result": res}

        if act == "fill":
            if not selector:
                return {"ok": False, "error": "selector is required for fill."}
            sel_json = json.dumps(selector)
            val_json = json.dumps(text)
            enter_js = "true" if press_enter else "false"
            js_code = f"""
(() => {{
  const el = document.querySelector({sel_json});
  if (!el) return {{ok: false, error: 'Input element not found'}};
  el.scrollIntoView({{block: 'center'}});
  el.focus();
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const desc = Object.getOwnPropertyDescriptor(proto, 'value');
  if (desc && desc.set) desc.set.call(el, {val_json});
  else el.value = {val_json};
  el.dispatchEvent(new Event('input', {{bubbles: true}}));
  el.dispatchEvent(new Event('change', {{bubbles: true}}));
  if ({enter_js}) {{
    el.dispatchEvent(new KeyboardEvent('keydown', {{key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true}}));
    if (el.form && typeof el.form.requestSubmit === 'function') el.form.requestSubmit();
  }}
  return {{ok: true, selector: {sel_json}, length: String({val_json}).length}};
}})()
"""
            res = _eval(ws, js_code)
            return res if isinstance(res, dict) else {"ok": True, "result": res}

        if act == "get_network_apis":
            js_code = """
(() => {
  const resources = performance.getEntriesByType('resource')
    .filter(r => ['fetch', 'xmlhttprequest'].includes(r.initiatorType) || /\\/(api|v\\d+|graphql|openapi|swagger)/i.test(r.name))
    .map(r => ({type: r.initiatorType, url: r.name}));
  const seen = new Set();
  const unique = [];
  for (const r of resources) {
    if (!seen.has(r.url)) { seen.add(r.url); unique.append ? unique.append(r) : unique.push(r); }
  }
  const apiLinks = Array.from(document.querySelectorAll('a[href]'))
    .map(a => a.href)
    .filter(h => /(api|doc|swagger|openapi|graphql|developer)/i.test(h))
    .slice(0, 25);
  return {title: document.title, url: location.href, network_calls: unique.slice(0, 50), api_links: apiLinks};
})()
"""
            data = _eval(ws, js_code)
            return {"ok": True, "action": act, **(data or {})}

        if act == "eval_js":
            if not js.strip():
                return {"ok": False, "error": "js expression is required for eval_js."}
            val = _eval(ws, js)
            return {"ok": True, "action": act, "value": val}

        return {"ok": False, "error": f"Unknown browser_dom_action: {action}"}
    finally:
        ws.close()
