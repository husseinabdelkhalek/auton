from __future__ import annotations

import copy
import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import BASE_DIR
from .privacy import scrub_text

USER_MEMORY_PATH = BASE_DIR / "user_memory.json"

_TOKEN_RE = re.compile(r"[a-zA-Z0-9\u0600-\u06FF]+")
_STOP_WORDS = frozenset({
    "من", "في", "على", "الى", "إلى", "عن", "مع", "ده", "دي", "دا", "اللي", "الي",
    "عايز", "عاوز", "ممكن", "لو", "سمحت", "بليز", "يا", "طب", "بص", "لي", "ليا",
    "the", "a", "an", "to", "for", "of", "in", "on", "and", "or", "please", "can", "you", "me", "my",
})


def _normalize_arabic(text: str) -> str:
    s = text.lower().strip()
    s = s.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    s = s.replace("ى", "ي").replace("ة", "ه")
    return s


def _tokenize(text: str) -> set[str]:
    norm = _normalize_arabic(text)
    toks = _TOKEN_RE.findall(norm)
    return {t for t in toks if len(t) >= 2 and t not in _STOP_WORDS}


def _similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    union = len(a | b)
    return inter / max(1, union)


class UserMemory:
    """
    Persistent personal memory & recurring-habit learner for Antigravity Pilot.
    - Stores learned facts/preferences about the user's work, study, favorite apps, and style.
    - Automatically clusters repeated tasks into Habits (`count >= 2`) so Pilot remembers them,
      adapts to them, and surfaces them as 1-click quick chips in the Pilot Capsule.
    """

    def __init__(self, path: Path = USER_MEMORY_PATH) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {
            "version": 1,
            "facts": [],
            "habits": [],
            "recent_tasks": [],
        }
        self.load()

    def load(self) -> None:
        with self._lock:
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        self._data["facts"] = list(raw.get("facts") or [])
                        self._data["habits"] = list(raw.get("habits") or [])
                        self._data["recent_tasks"] = list(raw.get("recent_tasks") or [])[-60:]
                except Exception:
                    pass

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)

    def remember_fact(self, fact: str, category: str = "general", key: str = "") -> dict[str, Any]:
        clean_fact = scrub_text(str(fact or "").strip())
        if not clean_fact:
            return {"ok": False, "error": "fact cannot be empty"}
        cat = str(category or "general").strip().lower()[:32] or "general"
        k = str(key or "").strip().lower()[:48]
        now = datetime.now().strftime("%Y-%m-%d %H:%M")

        with self._lock:
            facts: list[dict[str, Any]] = self._data["facts"]
            new_toks = _tokenize(clean_fact)
            updated = False
            for item in facts:
                same_key = bool(k and item.get("key") == k and item.get("category") == cat)
                same_meaning = _similarity(_tokenize(str(item.get("fact", ""))), new_toks) >= 0.72
                if same_key or same_meaning:
                    item["fact"] = clean_fact
                    item["category"] = cat
                    if k:
                        item["key"] = k
                    item["updated_at"] = now
                    item["hits"] = int(item.get("hits", 1)) + 1
                    updated = True
                    break
            if not updated:
                facts.append(
                    {
                        "category": cat,
                        "key": k,
                        "fact": clean_fact,
                        "created_at": now,
                        "updated_at": now,
                        "hits": 1,
                    }
                )
            # Keep memory focused and compact (most recent / most reinforced 80 facts)
            if len(facts) > 80:
                facts.sort(key=lambda x: (int(x.get("hits", 1)), str(x.get("updated_at", ""))), reverse=True)
                self._data["facts"] = facts[:80]
            self.save()

        return {"ok": True, "updated": updated, "category": cat, "fact": clean_fact, "total_facts": len(self._data["facts"])}

    def record_task(self, prompt: str, tools_used: list[str] | None = None) -> dict[str, Any]:
        clean = scrub_text(str(prompt or "").strip())
        if len(clean) < 4:
            return {"ok": False}
        toks = _tokenize(clean)
        if not toks:
            return {"ok": False}

        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        tools = [str(t) for t in (tools_used or []) if t and t != "hud_update"][:8]

        with self._lock:
            self._data["recent_tasks"].append({"ts": now, "prompt": clean[:180], "tools": tools})
            self._data["recent_tasks"] = self._data["recent_tasks"][-60:]

            habits: list[dict[str, Any]] = self._data["habits"]
            best_idx = -1
            best_sim = 0.0
            for idx, h in enumerate(habits):
                h_toks = _tokenize(str(h.get("canonical_prompt", "")))
                sim = _similarity(toks, h_toks)
                if sim > best_sim:
                    best_sim = sim
                    best_idx = idx

            if best_idx >= 0 and best_sim >= 0.52:
                h = habits[best_idx]
                h["count"] = int(h.get("count", 1)) + 1
                h["last_used"] = now
                h["canonical_prompt"] = clean[:140]
                if tools:
                    prev_tools = list(h.get("tools") or [])
                    for t in tools:
                        if t not in prev_tools:
                            prev_tools.append(t)
                    h["tools"] = prev_tools[:8]
                matched = copy.deepcopy(h)
            else:
                short_label = clean[:22].strip() + ("…" if len(clean) > 22 else "")
                new_h = {
                    "label": short_label,
                    "canonical_prompt": clean[:140],
                    "count": 1,
                    "last_used": now,
                    "tools": tools,
                    "skill_id": "",
                }
                habits.append(new_h)
                if len(habits) > 50:
                    habits.sort(key=lambda x: (int(x.get("count", 1)), str(x.get("last_used", ""))), reverse=True)
                    self._data["habits"] = habits[:50]
                matched = copy.deepcopy(new_h)

            self.save()
        return {"ok": True, "habit": matched, "is_recurring": int(matched.get("count", 1)) >= 2}

    def get_top_habits(self, limit: int = 3, min_count: int = 2) -> list[dict[str, Any]]:
        with self._lock:
            recurring = [h for h in self._data["habits"] if int(h.get("count", 0)) >= min_count]
            recurring.sort(key=lambda x: (int(x.get("count", 0)), str(x.get("last_used", ""))), reverse=True)
            return copy.deepcopy(recurring[:limit])

    def query_memory(self, query: str = "") -> dict[str, Any]:
        q_toks = _tokenize(query) if query.strip() else set()
        with self._lock:
            facts = copy.deepcopy(self._data["facts"])
            habits = self.get_top_habits(limit=8, min_count=2)
            if q_toks:
                facts.sort(
                    key=lambda x: (_similarity(_tokenize(str(x.get("fact", ""))), q_toks), int(x.get("hits", 1))),
                    reverse=True,
                )
            else:
                facts.sort(key=lambda x: (int(x.get("hits", 1)), str(x.get("updated_at", ""))), reverse=True)
            return {
                "ok": True,
                "facts": facts[:15],
                "recurring_habits": habits,
                "total_facts": len(self._data["facts"]),
                "total_recurring_habits": len([h for h in self._data["habits"] if int(h.get("count", 0)) >= 2]),
            }

    def build_context_block(self, current_prompt: str = "", skills_summary: list[dict[str, Any]] | None = None) -> str:
        """Build a compact, low-token memory summary injected at the start of AI sessions."""
        mem = self.query_memory(current_prompt)
        lines: list[str] = []

        facts = mem.get("facts") or []
        if facts:
            lines.append("معلومات وتفضيلات محفوظة عن المستخدم وطبيعة شغله:")
            for f in facts[:8]:
                lines.append(f"- [{f.get('category', 'general')}] {f.get('fact', '')}")

        habits = mem.get("recurring_habits") or []
        if habits:
            lines.append("مهام متكررة يطلبها المستخدم كثيراً:")
            for h in habits[:5]:
                tools_str = f" (أدوات: {', '.join(h['tools'][:4])})" if h.get("tools") else ""
                lines.append(f"- ({h.get('count')}×) {h.get('canonical_prompt', '')}{tools_str}")

        if skills_summary:
            lines.append("مهارات Workflow محفوظة (0 توكنز — شغّلها بـ run_skill عند التطابق):")
            for s in skills_summary[:5]:
                lines.append(f"- `{s.get('id')}`: {s.get('name')} ({s.get('description', '')[:60]})")

        if not lines:
            return ""
        return "[ذاكرة المستخدم وعاداته المتعلّمة]\n" + "\n".join(lines) + "\n\n"

    def summary_stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "facts": len(self._data["facts"]),
                "recurring_habits": len([h for h in self._data["habits"] if int(h.get("count", 0)) >= 2]),
                "recent_tasks": len(self._data["recent_tasks"]),
            }
