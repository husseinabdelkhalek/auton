from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

CREATE_NO_WINDOW = 0x08000000

_SPONSOR_RE = re.compile(
    r"(sponsored\s+by|this\s+video\s+is\s+sponsored|paid\s+promotion|use\s+(?:my|code)\s+\w+|affiliate\s+link|"
    r"sent\s+(?:this|me)\s+for\s+review|برعاية|إعلان\s+مميز|كود\s+خصم|رابط\s+أفلييت|تم\s+إرسال\s+المنتج)",
    re.IGNORECASE,
)


def _find_ytdlp() -> str:
    found = shutil.which("yt-dlp")
    if found:
        return found
    for cand in (
        r"C:\python\Scripts\yt-dlp.exe",
        str(Path.home() / r"AppData\Local\Programs\Python\Python311\Scripts\yt-dlp.exe"),
    ):
        if Path(cand).exists():
            return cand
    raise FileNotFoundError("yt-dlp executable was not found on PATH or C:\\python\\Scripts\\yt-dlp.exe.")


def _run_ytdlp_json(args: list[str], timeout_s: float = 20.0) -> list[dict[str, Any]]:
    exe = _find_ytdlp()
    cmd = [exe, "--no-warnings", "--ignore-errors", "--socket-timeout", "10", *args]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
        creationflags=CREATE_NO_WINDOW,
    )
    items: list[dict[str, Any]] = []
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            items.append(json.loads(line))
        except Exception:
            continue
    return items


def _fmt_ts(sec: float) -> str:
    s = max(0, int(sec))
    h, rem = divmod(s, 3600)
    m, ss = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{ss:02d}"
    return f"{m}:{ss:02d}"


def _parse_vtt_ts(ts_str: str) -> float:
    parts = ts_str.replace(",", ".").strip().split(":")
    try:
        if len(parts) == 3:
            return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
        if len(parts) == 2:
            return float(parts[0]) * 60 + float(parts[1])
    except Exception:
        pass
    return 0.0


def _parse_caption_payload(raw_text: str, ext: str) -> list[tuple[float, str]]:
    raw = (raw_text or "").strip()
    if not raw:
        return []

    segments: list[tuple[float, str]] = []
    last_line = ""

    def _add(sec: float, line: str) -> None:
        nonlocal last_line
        clean = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", line))).strip()
        if not clean or clean in ("[Music]", "[Applause]", "[موسيقى]"):
            return
        if clean == last_line:
            return
        # Avoid incremental duplicate overlap lines common in auto-VTT
        if last_line and clean.startswith(last_line) and len(clean) > len(last_line):
            segments[-1] = (segments[-1][0], clean)
            last_line = clean
            return
        segments.append((sec, clean))
        last_line = clean

    if ext == "json3" or raw.startswith("{"):
        try:
            data = json.loads(raw)
            for ev in data.get("events", []):
                segs = ev.get("segs")
                if not segs:
                    continue
                txt = "".join(str(s.get("utf8", "")) for s in segs)
                sec = float(ev.get("tStartMs", 0)) / 1000.0
                _add(sec, txt)
            return segments
        except Exception:
            pass

    if ext == "srv3" or "<text " in raw or "<p " in raw:
        for m in re.finditer(r'<(?:text|p)\b[^>]*(?:start|t)="([\d.]+)"[^>]*>(.*?)</(?:text|p)>', raw, re.DOTALL):
            sec = float(m.group(1))
            if sec > 36000 and 't="' in m.group(0):
                sec = sec / 1000.0
            _add(sec, m.group(2))
        if segments:
            return segments

    # VTT / SRT line parser
    ts_re = re.compile(r"^((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s*-->")
    cur_sec = 0.0
    buf: list[str] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("WEBVTT") or s.startswith("Kind:") or s.startswith("Language:") or s.isdigit():
            if buf:
                _add(cur_sec, " ".join(buf))
                buf.clear()
            continue
        m = ts_re.match(s)
        if m:
            if buf:
                _add(cur_sec, " ".join(buf))
                buf.clear()
            cur_sec = _parse_vtt_ts(m.group(1))
        else:
            buf.append(s)
    if buf:
        _add(cur_sec, " ".join(buf))
    return segments


def _extract_best_transcript(info: dict[str, Any], languages: list[str]) -> dict[str, Any]:
    manual = info.get("subtitles") or {}
    auto_caps = info.get("automatic_captions") or {}
    orig_lang = str(info.get("language") or "").strip()
    orig_base = orig_lang.split("-")[0].lower() if orig_lang else ""

    def _ordered_candidates(pool: dict[str, Any], prefer_orig: bool) -> list[tuple[str, dict[str, Any]]]:
        if not pool:
            return []
        ordered_keys: list[str] = []

        def _add_key(k: str) -> None:
            if k in pool and k != "live_chat" and k not in ordered_keys:
                ordered_keys.append(k)

        if prefer_orig and orig_lang:
            # Prefer original spoken language tracks (e.g. 'en-orig', 'ar-orig', 'en-US') to avoid 429 on tlang= auto-translate
            if orig_base:
                _add_key(f"{orig_base}-orig")
            _add_key(orig_lang)
            if orig_base:
                for k in pool:
                    if k.lower().startswith(orig_base):
                        _add_key(k)

        for lang in languages:
            _add_key(lang)
            if "-" not in lang:
                _add_key(f"{lang}-orig")
        for lang in languages:
            base = lang.split("-")[0].lower()
            for k in pool:
                if k.lower().startswith(base):
                    _add_key(k)
        for k in pool:
            _add_key(k)

        ext_priority = ("json3", "vtt", "srv3", "ttml")
        tracks_out: list[tuple[str, dict[str, Any]]] = []
        for k in ordered_keys:
            tracks = pool.get(k) or []
            picked = None
            for ext in ext_priority:
                for t in tracks:
                    if t.get("ext") == ext and t.get("url"):
                        picked = t
                        break
                if picked:
                    break
            if not picked:
                for t in tracks:
                    if t.get("url"):
                        picked = t
                        break
            if picked:
                tracks_out.append((k, picked))

        # Put non-auto-translated URLs (without '&tlang=') first so we don't hit YouTube 429 rate-limits
        if prefer_orig:
            tracks_out.sort(key=lambda item: 1 if "tlang=" in str(item[1].get("url", "")) else 0)
        return tracks_out

    candidates: list[tuple[bool, str, dict[str, Any]]] = []
    for k, tr in _ordered_candidates(manual, prefer_orig=False):
        candidates.append((True, k, tr))
    for k, tr in _ordered_candidates(auto_caps, prefer_orig=True):
        candidates.append((False, k, tr))

    if not candidates:
        return {"available": False, "language": "", "is_manual": False, "segments": [], "full_text": ""}

    last_err = ""
    last_lang = ""
    for is_manual, lang_code, track in candidates[:4]:
        url = str(track["url"])
        ext = str(track.get("ext") or "vtt")
        last_lang = lang_code
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                raw_text = resp.read().decode("utf-8", errors="replace")
            segments = _parse_caption_payload(raw_text, ext)
            if segments:
                full_text = " ".join(seg[1] for seg in segments)
                return {
                    "available": True,
                    "language": lang_code,
                    "is_manual": is_manual,
                    "segments": segments,
                    "full_text": full_text,
                }
        except Exception as exc:
            last_err = str(exc)
            continue

    return {
        "available": False,
        "language": last_lang,
        "is_manual": False,
        "segments": [],
        "full_text": "",
        "error": last_err or "No captions could be downloaded.",
    }


def _build_smart_transcript_preview(segments: list[tuple[float, str]], max_chars: int = 4200) -> str:
    if not segments:
        return ""
    lines = [f"[{_fmt_ts(sec)}] {txt}" for sec, txt in segments]
    joined = "\n".join(lines)
    if len(joined) <= max_chars:
        return joined

    # Cover Beginning (40%), Middle (30%), and Conclusion/Verdict (30%) so we never miss the final recommendation
    n = len(lines)
    b_end = max(1, int(n * 0.35))
    m_start = int(n * 0.45)
    m_end = max(m_start + 1, int(n * 0.65))
    e_start = max(m_end, int(n * 0.78))

    def _take_slice(slice_lines: list[str], budget: int) -> str:
        out: list[str] = []
        used = 0
        for ln in slice_lines:
            if used + len(ln) + 1 > budget:
                break
            out.append(ln)
            used += len(ln) + 1
        return "\n".join(out)

    b_txt = _take_slice(lines[:b_end], int(max_chars * 0.38))
    m_txt = _take_slice(lines[m_start:m_end], int(max_chars * 0.30))
    e_txt = _take_slice(lines[e_start:], int(max_chars * 0.30))
    return (
        f"--- INTRO ---\n{b_txt}\n\n"
        f"--- MIDDLE ---\n{m_txt}\n\n"
        f"--- CONCLUSION / VERDICT ---\n{e_txt}"
    ).strip()


def _find_keyword_hits(
    segments: list[tuple[float, str]],
    video_url: str,
    keywords: list[str],
    max_hits: int = 6,
) -> list[dict[str, Any]]:
    if not segments or not keywords:
        return []
    clean_kw = [k.strip().lower() for k in keywords if len(k.strip()) >= 2]
    if not clean_kw:
        return []
    hits: list[dict[str, Any]] = []
    base = video_url.split("&t=")[0]
    sep = "&" if "?" in base else "?"
    for sec, txt in segments:
        low = txt.lower()
        matched = [k for k in clean_kw if k in low]
        if matched:
            hits.append(
                {
                    "timestamp": _fmt_ts(sec),
                    "seconds": int(sec),
                    "matched": matched,
                    "jump_url": f"{base}{sep}t={int(sec)}s",
                    "text": txt[:240],
                }
            )
            if len(hits) >= max_hits:
                break
    return hits


def _normalize_video_url(url_or_id: str) -> str:
    raw = url_or_id.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", raw):
        return f"https://www.youtube.com/watch?v={raw}"
    return raw


def _inspect_single_video(
    url: str,
    languages: list[str],
    include_comments: bool = True,
    max_comments: int = 20,
    preview_chars: int = 4200,
    keywords: list[str] | None = None,
) -> dict[str, Any]:
    url = _normalize_video_url(url)
    info: dict[str, Any] | None = None

    if include_comments and max_comments > 0:
        try:
            res = _run_ytdlp_json(
                [
                    "--dump-single-json",
                    "--skip-download",
                    "--get-comments",
                    "--extractor-args",
                    f"youtube:comment_sort=top;max_comments={max_comments},15,2,0",
                    url,
                ],
                timeout_s=22.0,
            )
            if res:
                info = res[0]
        except Exception:
            info = None

    if info is None:
        try:
            res = _run_ytdlp_json(["--dump-single-json", "--skip-download", url], timeout_s=14.0)
            if res:
                info = res[0]
        except Exception as exc:
            return {"ok": False, "url": url, "error": str(exc)}

    if not info:
        return {"ok": False, "url": url, "error": "No metadata returned by yt-dlp."}

    transcript = _extract_best_transcript(info, languages)
    segments: list[tuple[float, str]] = transcript.get("segments", [])
    full_text = str(transcript.get("full_text", ""))

    raw_comments = info.get("comments") or []
    top_comments: list[dict[str, Any]] = []
    for c in raw_comments[:max_comments]:
        txt = str(c.get("text") or "").strip()
        if not txt:
            continue
        top_comments.append(
            {
                "author": str(c.get("author") or ""),
                "likes": int(c.get("like_count") or 0),
                "is_pinned": bool(c.get("is_pinned", False)),
                "text": txt[:400],
            }
        )

    views = int(info.get("view_count") or 0)
    likes = int(info.get("like_count") or 0)
    like_ratio = round((likes / views) * 100.0, 2) if views > 0 and likes > 0 else 0.0
    desc = str(info.get("description") or "")
    sponsor_hits = list(dict.fromkeys(m.group(0) for m in _SPONSOR_RE.finditer(desc + "\n" + full_text[:3000])))

    chapters = [
        {"time": _fmt_ts(float(ch.get("start_time") or 0)), "title": str(ch.get("title") or "")}
        for ch in (info.get("chapters") or [])[:20]
    ]

    watch_url = str(info.get("webpage_url") or url)
    kw_hits = _find_keyword_hits(segments, watch_url, keywords or [])

    out: dict[str, Any] = {
        "ok": True,
        "id": str(info.get("id") or ""),
        "title": str(info.get("title") or ""),
        "url": watch_url,
        "channel": str(info.get("channel") or info.get("uploader") or ""),
        "upload_date": str(info.get("upload_date") or ""),
        "duration": _fmt_ts(float(info.get("duration") or 0)),
        "views": views,
        "likes": likes,
        "like_ratio_pct": like_ratio,
        "comment_count": int(info.get("comment_count") or len(raw_comments)),
        "description_snippet": desc[:350],
        "transcript": {
            "available": bool(transcript.get("available")),
            "language": transcript.get("language", ""),
            "char_count": len(full_text),
            "preview": _build_smart_transcript_preview(segments, max_chars=preview_chars),
        },
        "top_comments": top_comments,
    }
    if chapters:
        out["chapters"] = chapters[:12]
    if sponsor_hits:
        out["sponsor_signals"] = sponsor_hits
    if kw_hits:
        out["transcript"]["keyword_hits"] = kw_hits
    return out


def youtube_deep_research(
    query: str,
    max_videos: int = 4,
    languages: list[str] | None = None,
    include_comments: bool = True,
    max_comments: int = 10,
    must_cover: list[str] | None = None,
    exclude_shorts: bool = True,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """
    Search YouTube AND deeply inspect each top video in parallel:
    fetches video transcript (captions), top audience comments, views/likes ratio,
    chapters, sponsor disclosures, and keyword timestamps so the AI chooses
    a genuinely verified video rather than blindly stopping on a search page.
    """
    q = query.strip()
    if not q:
        return {"ok": False, "error": "Search query cannot be empty."}

    max_videos = max(1, min(8, int(max_videos)))
    max_comments = max(0, min(40, int(max_comments)))
    langs = languages or ["ar", "en", "en-US", "en-orig"]

    if on_progress:
        on_progress(f"بحث عميق في يوتيوب: {q[:36]}")

    pool = min(15, max_videos * 3)
    try:
        search_entries = _run_ytdlp_json(
            ["--dump-json", "--flat-playlist", f"ytsearch{pool}:{q}"],
            timeout_s=18.0,
        )
    except Exception as exc:
        return {"ok": False, "error": f"YouTube search failed: {exc}"}

    want_shorts = any(w in q.lower() for w in ("short", "shorts", "شورت"))
    candidates: list[str] = []
    for entry in search_entries:
        vid_id = str(entry.get("id") or "").strip()
        vid_url = str(entry.get("url") or "").strip()
        if not vid_url and vid_id:
            vid_url = f"https://www.youtube.com/watch?v={vid_id}"
        elif vid_url and not vid_url.startswith("http"):
            vid_url = f"https://www.youtube.com/watch?v={vid_url}"
        if not vid_url:
            continue

        dur = entry.get("duration")
        if exclude_shorts and not want_shorts:
            if "/shorts/" in vid_url or (dur is not None and float(dur) < 75):
                continue
        if vid_url not in candidates:
            candidates.append(vid_url)
        if len(candidates) >= max_videos:
            break

    if not candidates:
        return {"ok": False, "error": f"No matching YouTube videos found for '{q}'."}

    keywords = list(must_cover or [])
    if not keywords:
        keywords = [w for w in re.split(r"\s+", q) if len(w) >= 3][:5]

    if on_progress:
        on_progress(f"تحليل {len(candidates)} فيديوهات (النص والتعليقات)...")

    ordered_results: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(5, len(candidates))) as pool_exec:
        fut_map = {
            pool_exec.submit(
                _inspect_single_video,
                u,
                langs,
                include_comments,
                max_comments,
                2400,
                keywords,
            ): u
            for u in candidates
        }
        for fut in as_completed(fut_map):
            u = fut_map[fut]
            try:
                ordered_results[u] = fut.result()
            except Exception as exc:
                ordered_results[u] = {"ok": False, "url": u, "error": str(exc)}

    videos = [ordered_results[u] for u in candidates if u in ordered_results]
    success_count = sum(1 for v in videos if v.get("ok"))

    return {
        "ok": success_count > 0,
        "query": q,
        "inspected_count": len(videos),
        "successful_count": success_count,
        "videos": videos,
        "analysis_guidance": (
            "Compare transcript content, conclusion/verdict, audience sentiment in top_comments, "
            "like_ratio_pct, and sponsor_signals across ALL videos before picking the best one for the user."
        ),
    }


def youtube_inspect_video(
    url_or_id: str,
    languages: list[str] | None = None,
    max_comments: int = 35,
    transcript_max_chars: int = 14000,
    transcript_query: str = "",
) -> dict[str, Any]:
    """Deeply inspect a specific YouTube video: full transcript, top comments, chapters, and keyword timestamps."""
    langs = languages or ["ar", "en", "en-US", "en-orig"]
    kws = [w for w in re.split(r"\s+", transcript_query.strip()) if len(w) >= 2] if transcript_query.strip() else None
    return _inspect_single_video(
        url=url_or_id,
        languages=langs,
        include_comments=max_comments > 0,
        max_comments=max(0, min(60, int(max_comments))),
        preview_chars=max(2000, min(25000, int(transcript_max_chars))),
        keywords=kws,
    )
