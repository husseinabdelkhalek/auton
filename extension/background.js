// Antigravity Pilot — Manifest V3 Localhost WebSocket Bridge
// Keeps MV3 Service Worker alive via 20s WebSocket heartbeat + 1-min chrome.alarms watchdog.

const DEFAULT_PORT = 47892;
const HEARTBEAT_MS = 20000;
const RECONNECT_MS = 3000;

let ws = null;
let isConnecting = false;
let heartbeatTimer = null;
let reconnectTimer = null;
let isConnected = false;
let lastError = "";
let currentPort = DEFAULT_PORT;

async function loadSettings() {
  try {
    const data = await chrome.storage.local.get(["pilotPort", "pilotToken"]);
    currentPort = Number(data.pilotPort) || DEFAULT_PORT;
    return {
      port: currentPort,
      token: String(data.pilotToken || ""),
    };
  } catch {
    return { port: DEFAULT_PORT, token: "" };
  }
}

function updateBadge() {
  try {
    chrome.action.setBadgeText({ text: isConnected ? "ON" : "" });
    chrome.action.setBadgeBackgroundColor({ color: isConnected ? "#32D74B" : "#6E6E73" });
  } catch {}
}

function stopHeartbeat() {
  if (heartbeatTimer) {
    clearInterval(heartbeatTimer);
    heartbeatTimer = null;
  }
}

function scheduleReconnect() {
  if (reconnectTimer) return;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connectBridge();
  }, RECONNECT_MS);
}

async function connectBridge() {
  if (isConnecting) return;
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }

  isConnecting = true;
  let port = DEFAULT_PORT;
  let token = "";
  let sock = null;
  try {
    const cfg = await loadSettings();
    port = cfg.port;
    token = cfg.token;
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    const url = `ws://127.0.0.1:${port}`;
    sock = new WebSocket(url);
    ws = sock;
  } catch (err) {
    lastError = String(err);
    isConnected = false;
    updateBadge();
    scheduleReconnect();
    return;
  } finally {
    isConnecting = false;
  }

  sock.onopen = () => {
    if (ws !== sock) {
      try { sock.close(); } catch {}
      return;
    }
    isConnected = true;
    lastError = "";
    updateBadge();
    try {
      sock.send(JSON.stringify({
        type: "hello",
        agent: "antigravity-pilot-mv3",
        version: "2.5.0",
        token,
      }));
    } catch {}

    stopHeartbeat();
    heartbeatTimer = setInterval(() => {
      if (ws === sock && sock.readyState === WebSocket.OPEN) {
        try {
          sock.send(JSON.stringify({ type: "ping", ts: Date.now() }));
        } catch {}
      }
    }, HEARTBEAT_MS);
  };

  sock.onmessage = async (event) => {
    if (ws !== sock) return;
    let msg;
    try {
      msg = JSON.parse(event.data);
    } catch {
      return;
    }
    if (msg.type === "pong" || msg.type === "welcome") return;
    if (!msg.id || !msg.action) return;

    let result;
    try {
      result = await handleCommand(msg.action, msg.params || {});
    } catch (err) {
      result = { ok: false, error: String(err && err.message ? err.message : err) };
    }

    if (sock.readyState === WebSocket.OPEN) {
      try {
        sock.send(JSON.stringify({ id: msg.id, res: result }));
      } catch {}
    }
  };

  sock.onerror = () => {
    if (ws !== sock) return;
    lastError = "Bridge unreachable on 127.0.0.1:" + port;
  };

  sock.onclose = () => {
    if (ws !== sock) return;
    isConnected = false;
    ws = null;
    stopHeartbeat();
    updateBadge();
    scheduleReconnect();
  };
}

// Keepalive watchdog via chrome.alarms (survives MV3 idle suspension)
chrome.alarms.create("pilot-bridge-watchdog", { periodInMinutes: 1 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "pilot-bridge-watchdog") {
    connectBridge();
  }
});

chrome.runtime.onStartup.addListener(() => connectBridge());
chrome.runtime.onInstalled.addListener(() => connectBridge());

// Popup status/control messages
chrome.runtime.onMessage.addListener((req, _sender, sendResponse) => {
  if (req && req.type === "get_status") {
    sendResponse({ connected: isConnected, port: currentPort, lastError });
    return true;
  }
  if (req && req.type === "reconnect") {
    if (ws) {
      try { ws.close(); } catch {}
      ws = null;
    }
    connectBridge().then(() => sendResponse({ ok: true }));
    return true;
  }
  return false;
});

async function resolveTargetTab(tabId) {
  if (tabId) {
    try {
      return await chrome.tabs.get(Number(tabId));
    } catch {}
  }
  const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (tabs && tabs.length) return tabs[0];
  const all = await chrome.tabs.query({ active: true });
  if (all && all.length) return all[0];
  throw new Error("No active browser tab found.");
}

async function handleCommand(action, p) {
  const act = String(action || "").toLowerCase();

  if (act === "list_tabs") {
    const tabs = await chrome.tabs.query({});
    const out = tabs
      .filter((t) => t.url && !t.url.startsWith("chrome-extension://"))
      .sort((a, b) => (b.active ? 1 : 0) - (a.active ? 1 : 0))
      .slice(0, 30)
      .map((t) => ({
        id: t.id,
        window_id: t.windowId,
        active: Boolean(t.active),
        title: String(t.title || "").slice(0, 120),
        url: String(t.url || ""),
      }));
    return { ok: true, via: "extension", count: out.length, tabs: out };
  }

  if (act === "navigate") {
    const url = String(p.url || "").trim();
    if (!url) return { ok: false, error: "navigate requires url" };
    if (p.new_tab) {
      const created = await chrome.tabs.create({ url, active: true });
      return { ok: true, via: "extension", tab_id: created.id, url };
    }
    const tab = await resolveTargetTab(p.tab_id);
    await chrome.tabs.update(tab.id, { url, active: true });
    return { ok: true, via: "extension", tab_id: tab.id, url };
  }

  if (act === "switch_tab") {
    const tab = await resolveTargetTab(p.tab_id);
    await chrome.tabs.update(tab.id, { active: true });
    if (tab.windowId) {
      try { await chrome.windows.update(tab.windowId, { focused: true }); } catch {}
    }
    return { ok: true, via: "extension", tab_id: tab.id, title: tab.title, url: tab.url };
  }

  const tab = await resolveTargetTab(p.tab_id);
  if (!tab.url || tab.url.startsWith("chrome://") || tab.url.startsWith("edge://") || tab.url.startsWith("brave://")) {
    return { ok: false, error: `Cannot inject into restricted browser page: ${tab.url}` };
  }

  if (act === "snapshot_dom" || act === "get_content") {
    const maxItems = Math.max(10, Math.min(180, Number(p.max_items || 80)));
    const includeText = act === "get_content" || Boolean(p.include_text);
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: injectedSnapshotDOM,
      args: [maxItems, includeText],
    });
    return { ok: true, via: "extension", tab_id: tab.id, ...result };
  }

  if (act === "click") {
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: injectedClick,
      args: [Number(p.element_id || 0), String(p.selector || ""), String(p.text || "")],
    });
    return { via: "extension", tab_id: tab.id, ...result };
  }

  if (act === "type") {
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: injectedType,
      args: [
        Number(p.element_id || 0),
        String(p.selector || ""),
        String(p.text || ""),
        Boolean(p.press_enter),
        Boolean(p.clear_first !== false),
      ],
    });
    return { via: "extension", tab_id: tab.id, ...result };
  }

  if (act === "get_network_apis") {
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: injectedNetworkApis,
    });
    return { ok: true, via: "extension", tab_id: tab.id, ...result };
  }

  if (act === "eval") {
    const code = String(p.js || "").trim();
    if (!code) return { ok: false, error: "eval requires js code" };
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      world: "MAIN",
      func: (src) => {
        try {
          const val = (0, eval)(src);
          return { ok: true, value: val === undefined ? null : JSON.parse(JSON.stringify(val)) };
        } catch (err) {
          return { ok: false, error: String(err) };
        }
      },
      args: [code],
    });
    return { via: "extension", tab_id: tab.id, ...result };
  }

  return { ok: false, error: `Unsupported extension action: ${action}` };
}

// ---- Injected DOM Functions (run directly in active tab, zero page reload needed) ----

function injectedSnapshotDOM(maxItems, includeText) {
  const vw = window.innerWidth || 1280;
  const vh = window.innerHeight || 720;
  const map = new Map();
  const lines = [];
  const items = [];
  let nextId = 1;

  const SENSITIVE_AUTOCOMPLETE = /password|cc-number|cc-csc|cc-exp|one-time-code/i;
  const INTERACTIVE_TAGS = new Set(["A", "BUTTON", "INPUT", "TEXTAREA", "SELECT", "SUMMARY", "OPTION"]);
  const INTERACTIVE_ROLES = new Set([
    "button", "link", "textbox", "searchbox", "combobox", "checkbox",
    "radio", "switch", "tab", "menuitem", "option", "slider",
  ]);

  function isVisible(el) {
    const st = window.getComputedStyle(el);
    if (!st || st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity) < 0.05) {
      return false;
    }
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    if (r.bottom < 0 || r.right < 0 || r.top > vh || r.left > vw) return false;
    return true;
  }

  function isSensitive(el) {
    const type = (el.getAttribute("type") || "").toLowerCase();
    const ac = el.getAttribute("autocomplete") || "";
    const name = `${el.getAttribute("name") || ""} ${el.getAttribute("aria-label") || ""} ${el.getAttribute("placeholder") || ""}`;
    if (type === "password" || SENSITIVE_AUTOCOMPLETE.test(ac)) return true;
    if (/password|cvv|cvc|passcode|كلمة المرور|كلمة السر/i.test(name)) return true;
    return false;
  }

  function describeEl(el) {
    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute("role") || "").toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    const kind = tag === "input" ? `input:${type || "text"}` : (role || tag);
    const label = (
      el.getAttribute("aria-label")
      || el.getAttribute("placeholder")
      || el.getAttribute("title")
      || el.innerText
      || el.textContent
      || ""
    ).replace(/\s+/g, " ").trim().slice(0, 64);

    let valStr = "";
    if (tag === "input" || tag === "textarea" || tag === "select") {
      if (isSensitive(el)) {
        valStr = ' val="[REDACTED:PASSWORD]"';
      } else {
        const v = String(el.value || "").replace(/\s+/g, " ").trim().slice(0, 48);
        valStr = ` val="${v.replace(/"/g, "'")}"`;
      }
    }
    const r = el.getBoundingClientRect();
    return {
      kind,
      label,
      valStr,
      rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
    };
  }

  function collectRoot(root) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    let node = walker.nextNode();
    while (node && items.length < maxItems) {
      const tag = node.tagName;
      const role = (node.getAttribute && (node.getAttribute("role") || "").toLowerCase()) || "";
      const clickable =
        INTERACTIVE_TAGS.has(tag)
        || INTERACTIVE_ROLES.has(role)
        || node.isContentEditable
        || (node.hasAttribute && (node.hasAttribute("onclick") || node.getAttribute("tabindex") === "0"));

      if (clickable && isVisible(node)) {
        const info = describeEl(node);
        if (info.label || info.kind.startsWith("input") || info.kind === "textarea" || info.kind === "select") {
          const id = nextId++;
          map.set(id, node);
          lines.push(`[${id}] ${info.kind} "${info.label.replace(/"/g, "'")}"${info.valStr}`);
          items.push({ id, kind: info.kind, label: info.label, rect: info.rect });
        }
      }

      // Traverse Open Shadow DOM
      if (node.shadowRoot) {
        collectRoot(node.shadowRoot);
      }
      // Traverse same-origin iframes
      if (tag === "IFRAME") {
        try {
          if (node.contentDocument && node.contentDocument.body) {
            collectRoot(node.contentDocument.body);
          }
        } catch {}
      }
      node = walker.nextNode();
    }
  }

  collectRoot(document.body || document.documentElement);
  window.__pilotElemMap = map;

  const header = `URL: ${location.href} | Title: ${document.title.slice(0, 80)} | Viewport: ${vw}x${vh}`;
  const compact_dom = `${header}\n${lines.join("\n")}`;
  const out = {
    url: location.href,
    title: document.title,
    viewport: [vw, vh],
    count: items.length,
    compact_dom,
  };
  if (includeText) {
    out.text = (document.body ? document.body.innerText : "").replace(/\n{3,}/g, "\n\n").slice(0, 10000);
  }
  return out;
}

function injectedClick(elementId, selector, textHint) {
  let el = null;
  if (elementId && window.__pilotElemMap instanceof Map) {
    el = window.__pilotElemMap.get(elementId) || null;
  }
  if (!el && selector) {
    el = document.querySelector(selector);
  }
  if (!el && textHint) {
    const q = textHint.toLowerCase();
    const candidates = document.querySelectorAll("a,button,[role=button],[role=link],input[type=submit]");
    for (const c of candidates) {
      if ((c.innerText || c.getAttribute("aria-label") || "").toLowerCase().includes(q)) {
        el = c;
        break;
      }
    }
  }
  if (!el) return { ok: false, error: `Element not found (id=${elementId}, selector=${selector}, text=${textHint})` };
  el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
  el.focus({ preventScroll: true });
  el.click();
  return { ok: true, clicked: (el.innerText || el.getAttribute("aria-label") || el.tagName).trim().slice(0, 60) };
}

function injectedType(elementId, selector, text, pressEnter, clearFirst) {
  let el = null;
  if (elementId && window.__pilotElemMap instanceof Map) {
    el = window.__pilotElemMap.get(elementId) || null;
  }
  if (!el && selector) {
    el = document.querySelector(selector);
  }
  if (!el) return { ok: false, error: `Input element not found (id=${elementId}, selector=${selector})` };

  el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
  el.focus({ preventScroll: true });

  if (el.isContentEditable) {
    if (clearFirst) el.textContent = "";
    document.execCommand("insertText", false, text);
  } else {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    const nextVal = clearFirst ? text : (String(el.value || "") + text);
    if (setter) setter.call(el, nextVal);
    else el.value = nextVal;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  if (pressEnter) {
    const opts = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
    el.dispatchEvent(new KeyboardEvent("keydown", opts));
    el.dispatchEvent(new KeyboardEvent("keypress", opts));
    el.dispatchEvent(new KeyboardEvent("keyup", opts));
    if (el.form) {
      try { el.form.requestSubmit(); } catch {}
    }
  }
  return { ok: true, typed_len: text.length, pressed_enter: pressEnter };
}

function injectedNetworkApis() {
  const entries = performance.getEntriesByType("resource") || [];
  const urls = [];
  const seen = new Set();
  for (const e of entries) {
    if (e.initiatorType === "fetch" || e.initiatorType === "xmlhttprequest" || /\/api\/|graphql|openapi|swagger|\.json(\?|$)/i.test(e.name)) {
      if (!seen.has(e.name)) {
        seen.add(e.name);
        urls.push({ url: e.name, type: e.initiatorType, duration_ms: Math.round(e.duration || 0) });
      }
    }
  }
  return { url: location.href, count: urls.length, apis: urls.slice(0, 60) };
}

// Start immediately when service worker wakes up
connectBridge();
