from __future__ import annotations

import gzip
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from typing import Any, Callable

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Encoding": "gzip, deflate",
    "Accept-Language": "en-US,en;q=0.9,ar;q=0.8",
}

_API_LINK_KEYWORDS = (
    "api",
    "doc",
    "docs",
    "developer",
    "developers",
    "swagger",
    "openapi",
    "graphql",
    "reference",
    "sdk",
    "endpoint",
    "webhook",
)


class _SmartHTMLParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._skip_depth = 0
        self._in_title = False
        self._in_code = False
        self._in_pre = False
        self._in_heading = 0
        self._in_script = False
        self._cur_href: str | None = None
        self._cur_link_text: list[str] = []
        self._cur_code: list[str] = []
        self._cur_script: list[str] = []

        self.title = ""
        self.text_parts: list[str] = []
        self.code_blocks: list[str] = []
        self.links: list[dict[str, str]] = []
        self.scripts: list[str] = []
        self.inline_scripts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if t == "script":
            src = attr_map.get("src", "").strip()
            if src:
                self.scripts.append(urllib.parse.urljoin(self.base_url, src))
            else:
                self._in_script = True
                self._cur_script.clear()
            self._skip_depth += 1
            return
        if t in ("style", "svg", "noscript", "template"):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        if t == "title":
            self._in_title = True
        elif t in ("h1", "h2", "h3", "h4"):
            self._in_heading = int(t[1])
            self.text_parts.append("\n" + ("#" * self._in_heading) + " ")
        elif t in ("p", "div", "section", "article", "li", "tr", "br", "header", "footer"):
            self.text_parts.append("\n" if t != "li" else "\n- ")
        elif t == "pre":
            self._in_pre = True
            self._cur_code.clear()
        elif t == "code":
            self._in_code = True
            if not self._in_pre:
                self._cur_code.clear()
        elif t == "a":
            href = attr_map.get("href", "").strip()
            if href and not href.startswith(("javascript:", "mailto:", "tel:", "#")):
                self._cur_href = urllib.parse.urljoin(self.base_url, href)
                self._cur_link_text.clear()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "svg", "noscript", "template"):
            if t == "script" and self._in_script:
                self._in_script = False
                sc = "".join(self._cur_script).strip()
                if sc:
                    self.inline_scripts.append(sc[:25000])
                self._cur_script.clear()
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return

        if t == "title":
            self._in_title = False
        elif t in ("h1", "h2", "h3", "h4"):
            self._in_heading = 0
            self.text_parts.append("\n")
        elif t == "pre":
            self._in_pre = False
            code = "".join(self._cur_code).strip()
            if len(code) >= 8 and code not in self.code_blocks:
                self.code_blocks.append(code[:2000])
            self._cur_code.clear()
        elif t == "code":
            self._in_code = False
            if not self._in_pre:
                code = "".join(self._cur_code).strip()
                if len(code) >= 18 and ("\n" in code or "/" in code or "http" in code or "curl" in code.lower()):
                    if code not in self.code_blocks:
                        self.code_blocks.append(code[:1200])
                self._cur_code.clear()
        elif t == "a" and self._cur_href:
            label = re.sub(r"\s+", " ", "".join(self._cur_link_text)).strip()
            self.links.append({"text": label[:100], "url": self._cur_href})
            self._cur_href = None
            self._cur_link_text.clear()

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._cur_script.append(data)
            return
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title += data
            return
        if self._in_pre or self._in_code:
            self._cur_code.append(data)
        if self._cur_href is not None:
            self._cur_link_text.append(data)
        self.text_parts.append(data)


def _normalize_url(url: str) -> str:
    u = url.strip()
    if u and not u.startswith(("http://", "https://")):
        u = "https://" + u
    return u


def _http_fetch(url: str, timeout_s: float = 10.0, max_bytes: int = 1_500_000) -> dict[str, Any]:
    u = _normalize_url(url)
    req = urllib.request.Request(u, headers=_DEFAULT_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read(max_bytes)
            enc = (resp.headers.get("Content-Encoding") or "").lower()
            if "gzip" in enc:
                try:
                    raw = gzip.decompress(raw)
                except Exception:
                    pass
            ctype = (resp.headers.get("Content-Type") or "").lower()
            final_url = resp.geturl()
            status = int(getattr(resp, "status", 200))
            return {
                "ok": True,
                "status": status,
                "url": final_url,
                "content_type": ctype,
                "text": raw.decode("utf-8", errors="replace"),
            }
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": exc.code, "url": u, "error": f"HTTP {exc.code}: {exc.reason}"}
    except Exception as exc:
        return {"ok": False, "status": 0, "url": u, "error": str(exc)}


def _summarize_openapi(data: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(data, dict) or ("openapi" not in data and "swagger" not in data and "paths" not in data):
        return None
    paths = data.get("paths") or {}
    endpoints: list[dict[str, str]] = []
    for path, methods in list(paths.items())[:45]:
        if not isinstance(methods, dict):
            continue
        for method, meta in methods.items():
            if method.lower() in ("get", "post", "put", "patch", "delete"):
                summary = ""
                if isinstance(meta, dict):
                    summary = str(meta.get("summary") or meta.get("description") or "")[:120]
                endpoints.append({"method": method.upper(), "path": str(path), "summary": summary})
    servers = [str(s.get("url") or "") for s in (data.get("servers") or []) if isinstance(s, dict)]
    sec = list((data.get("components", {}) or {}).get("securitySchemes", {}).keys())
    return {
        "spec_version": str(data.get("openapi") or data.get("swagger") or ""),
        "title": str((data.get("info") or {}).get("title") or ""),
        "servers": servers,
        "security_schemes": sec,
        "total_paths": len(paths),
        "endpoints": endpoints[:45],
    }


def web_fetch_smart(
    url: str,
    extract_links: bool = True,
    extract_code: bool = True,
    max_chars: int = 8000,
) -> dict[str, Any]:
    """Fetch a web page or JSON endpoint cleanly without opening a browser."""
    res = _http_fetch(url, timeout_s=12.0)
    if not res.get("ok"):
        return res

    ctype = res["content_type"]
    raw_text = res["text"]
    final_url = res["url"]

    if "json" in ctype or raw_text.lstrip().startswith(("{", "[")):
        try:
            parsed = json.loads(raw_text)
            openapi_summary = _summarize_openapi(parsed) if isinstance(parsed, dict) else None
            pretty = json.dumps(parsed, indent=2, ensure_ascii=False)
            out: dict[str, Any] = {
                "ok": True,
                "url": final_url,
                "type": "json",
                "status": res["status"],
                "content": pretty[:max_chars],
            }
            if openapi_summary:
                out["openapi"] = openapi_summary
            return out
        except Exception:
            pass

    parser = _SmartHTMLParser(final_url)
    try:
        parser.feed(raw_text)
    except Exception:
        pass

    clean_text = html.unescape("".join(parser.text_parts))
    clean_text = re.sub(r"[ \t]+", " ", clean_text)
    clean_text = re.sub(r"\n{3,}", "\n\n", clean_text).strip()

    seen_urls: set[str] = set()
    api_links: list[dict[str, str]] = []
    other_links: list[dict[str, str]] = []
    for lk in parser.links:
        u = lk["url"]
        if u in seen_urls:
            continue
        seen_urls.add(u)
        combo = (u + " " + lk["text"]).lower()
        if any(k in combo for k in _API_LINK_KEYWORDS):
            api_links.append(lk)
        else:
            other_links.append(lk)

    result: dict[str, Any] = {
        "ok": True,
        "url": final_url,
        "type": "html",
        "status": res["status"],
        "title": parser.title.strip(),
        "content": clean_text[:max_chars],
        "scripts": list(dict.fromkeys(parser.scripts))[:25],
        "inline_scripts": parser.inline_scripts[:10],
    }
    if extract_code:
        result["code_blocks"] = parser.code_blocks[:15]
    if extract_links:
        result["api_docs_links"] = api_links[:25]
        result["links"] = other_links[:25]
    return result


def discover_site_api(
    url: str,
    goal: str = "",
    max_probes: int = 12,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """
    Deeply inspect a website to discover its official APIs, OpenAPI/Swagger specs,
    developer docs pages, subdomains (api.*, docs.*), and frontend JS bundle endpoints.
    """
    target = _normalize_url(url)
    parsed_u = urllib.parse.urlparse(target)
    origin = f"{parsed_u.scheme}://{parsed_u.netloc}"
    host = parsed_u.hostname or ""
    host_parts = host.split(".")
    root_domain = ".".join(host_parts[-2:]) if len(host_parts) >= 2 else host

    if on_progress:
        on_progress(f"فحص الموقع واكتشاف الـ APIs: {parsed_u.netloc}")

    home = web_fetch_smart(target, extract_links=True, extract_code=True, max_chars=8000)
    if not home.get("ok"):
        return home

    # Build deduplicated candidate URLs to probe in parallel
    probe_urls: list[str] = []

    def _add_probe(u: str) -> None:
        if u and u not in probe_urls and u != home.get("url"):
            probe_urls.append(u)

    for lk in home.get("api_docs_links", []):
        _add_probe(lk["url"])

    for suffix in (
        "/openapi.json",
        "/swagger.json",
        "/spec.json",
        "/api/v3/openapi.json",
        "/api/swagger.json",
        "/swagger/v1/swagger.json",
        "/api-docs",
        "/v1/openapi.json",
        "/docs",
        "/developers",
        "/developer",
        "/api",
        "/graphql",
        "/.well-known/openapi.json",
        "/robots.txt",
    ):
        _add_probe(origin + suffix)

    if root_domain:
        for sub in ("api", "docs", "developers"):
            sub_origin = f"https://{sub}.{root_domain}"
            if sub_origin != origin:
                _add_probe(sub_origin)
                if sub == "api":
                    _add_probe(sub_origin + "/openapi.json")

    probe_urls = probe_urls[: max(4, min(20, int(max_probes)))]

    if on_progress:
        on_progress(f"فحص {len(probe_urls)} مسار API و JS bundles...")

    discovered_specs: list[dict[str, Any]] = []
    discovered_docs: list[dict[str, Any]] = []
    robots_hints: list[str] = []
    seen_spec_urls: set[str] = set()

    def _probe_one(pu: str) -> tuple[str, dict[str, Any]]:
        return pu, _http_fetch(pu, timeout_s=5.0, max_bytes=800_000)

    def _ingest_probe_result(pu: str, res: dict[str, Any]) -> None:
        if not res.get("ok"):
            return
        txt = res.get("text", "")
        ct = res.get("content_type", "")
        if pu.endswith("/robots.txt"):
            for line in txt.splitlines():
                if any(k in line.lower() for k in ("api", "doc", "sitemap", "graphql")):
                    robots_hints.append(line.strip())
            return
        if "json" in ct or txt.lstrip().startswith("{"):
            try:
                j = json.loads(txt)
                oas = _summarize_openapi(j)
                if oas:
                    if res["url"] not in seen_spec_urls:
                        seen_spec_urls.add(res["url"])
                        discovered_specs.append({"url": res["url"], **oas})
                    return
                if isinstance(j, dict):
                    discovered_docs.append(
                        {
                            "url": res["url"],
                            "kind": "json_endpoint",
                            "keys": list(j.keys())[:20],
                            "sample": json.dumps(j, ensure_ascii=False)[:1500],
                        }
                    )
                    return
            except Exception:
                pass
        if "html" in ct or "<html" in txt[:500].lower():
            low_url = res["url"].lower()
            p = _SmartHTMLParser(res["url"])
            try:
                p.feed(txt)
            except Exception:
                pass
            cleaned = re.sub(r"\s+", " ", html.unescape("".join(p.text_parts))).strip()
            score = 0
            if any(k in low_url for k in _API_LINK_KEYWORDS):
                score += 3
            if p.code_blocks:
                score += 2
            if any(k in cleaned.lower() for k in ("endpoint", "authorization", "api key", "bearer", "curl", "graphql")):
                score += 3
            if score >= 2:
                discovered_docs.append(
                    {
                        "url": res["url"],
                        "kind": "docs_page",
                        "title": p.title.strip(),
                        "score": score,
                        "code_blocks": p.code_blocks[:5],
                        "excerpt": cleaned[:2400],
                    }
                )

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(_probe_one, pu) for pu in probe_urls]
        for fut in as_completed(futs):
            pu, res = fut.result()
            _ingest_probe_result(pu, res)

    # Inspect inline scripts AND prioritized external JS bundles for hidden/frontend API routes & OpenAPI URLs
    js_endpoints: set[str] = set()
    js_urls: set[str] = set()
    auth_hints: set[str] = set()
    spec_followups: list[str] = []

    def _scan_js_text(js_txt: str) -> None:
        for m in re.finditer(
            r"https?://[a-zA-Z0-9._-]+(?::\d+)?/(?:api|v\d+|graphql|openapi|swagger|spec)[^\s\"'`,;<>)]{1,140}",
            js_txt,
        ):
            u = m.group(0)
            js_urls.add(u)
            if any(s in u.lower() for s in ("openapi.json", "swagger.json", "spec.json")):
                if host in u or not spec_followups:
                    spec_followups.append(u)
        for m in re.finditer(r"[\"'](/(?:api|v\d+|graphql|rest)/[a-zA-Z0-9_./{}:-]{1,100})[\"']", js_txt):
            p = m.group(1)
            js_endpoints.add(p)
            if any(s in p.lower() for s in ("openapi.json", "swagger.json", "spec.json")):
                spec_followups.append(urllib.parse.urljoin(origin, p))
        for m in re.finditer(r"[\"'](/[a-zA-Z0-9_./-]*?(?:openapi|swagger|spec)\.json)[\"']", js_txt):
            p = m.group(1)
            js_endpoints.add(p)
            spec_followups.append(urllib.parse.urljoin(origin, p))
        for m in re.finditer(r"\b(Authorization|X-API-Key|x-api-key|Bearer|Api-Key|x-auth-token)\b", js_txt):
            auth_hints.add(m.group(1))

    for sc in home.get("inline_scripts", []):
        _scan_js_text(sc)

    # Prioritize app/config/initializer scripts over giant vendor bundles
    scripts = sorted(
        home.get("scripts", []),
        key=lambda s: (0 if any(k in s.lower() for k in ("init", "config", "app", "main", "api", "index")) else 1, len(s)),
    )[:5]
    if scripts:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for res in pool.map(lambda su: _http_fetch(su, timeout_s=5.0, max_bytes=1_200_000), scripts):
                if res.get("ok"):
                    _scan_js_text(res.get("text", ""))

    # Automatically fetch and parse any OpenAPI/Swagger specs discovered inside JS/inline scripts!
    extra_specs = [u for u in dict.fromkeys(spec_followups) if u not in seen_spec_urls and u not in probe_urls][:4]
    if extra_specs:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for pu, res in pool.map(_probe_one, extra_specs):
                _ingest_probe_result(pu, res)

    discovered_docs.sort(key=lambda d: d.get("score", 0), reverse=True)

    out: dict[str, Any] = {
        "ok": True,
        "target": target,
        "home_title": home.get("title", ""),
    }
    if goal:
        out["goal"] = goal
    if home.get("api_docs_links"):
        out["home_api_links"] = home["api_docs_links"][:10]
    if discovered_specs:
        out["openapi_specs"] = discovered_specs[:4]
    if discovered_docs:
        out["api_docs_pages"] = discovered_docs[:3]
    if js_urls:
        out["js_discovered_urls"] = sorted(js_urls)[:20]
    if js_endpoints:
        out["js_discovered_paths"] = sorted(js_endpoints)[:25]
    if auth_hints:
        out["auth_header_hints"] = sorted(auth_hints)
    if robots_hints:
        out["robots_hints"] = robots_hints[:10]
    if home.get("code_blocks"):
        out["home_code_blocks"] = home["code_blocks"][:4]
    return out
