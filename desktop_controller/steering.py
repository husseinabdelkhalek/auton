from __future__ import annotations

import copy
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable


class SteeringBroker:
    """Thread-safe bidirectional broker between the Top-Right Pilot HUD and active agents."""

    def __init__(
        self,
        on_state_change: Callable[[], None] | None = None,
        on_question: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.on_state_change = on_state_change
        self.on_question = on_question

        self._status: dict[str, Any] = {
            "state": "idle",  # idle | working | paused | asking | off
            "goal": "",
            "step": "جاهز للأوامر",
            "source": "",
        }
        self._timeline: deque[dict[str, Any]] = deque(maxlen=150)
        self._user_queue: list[dict[str, Any]] = []
        self._pending_question: dict[str, Any] | None = None
        self._paused = False
        self._interaction_mode = "autopilot"  # "autopilot" | "guide"
        self._seq = 0

    def _next_id(self) -> int:
        self._seq += 1
        return self._seq

    def _notify_state(self) -> None:
        if self.on_state_change:
            try:
                self.on_state_change()
            except Exception:
                pass

    def _notify_question(self, q_data: dict[str, Any]) -> None:
        if self.on_question:
            try:
                self.on_question(q_data)
            except Exception:
                pass

    def set_status(
        self,
        state: str,
        step: str = "",
        goal: str | None = None,
        source: str | None = None,
    ) -> None:
        with self._lock:
            self._status["state"] = state
            if step:
                self._status["step"] = step
            elif state == "idle":
                self._status["step"] = "جاهز للأوامر"
            if goal is not None:
                self._status["goal"] = goal
            if source is not None:
                self._status["source"] = source
        self._notify_state()

    def add_timeline(
        self,
        role: str,
        text: str,
        options: list[str] | None = None,
    ) -> dict[str, Any]:
        entry = {
            "id": 0,
            "ts": datetime.now().strftime("%H:%M:%S"),
            "role": role,
            "text": str(text).strip(),
            "options": list(options or []),
        }
        with self._lock:
            entry["id"] = self._next_id()
            self._timeline.append(entry)
        self._notify_state()
        return copy.deepcopy(entry)

    def clear_timeline(self) -> None:
        with self._lock:
            self._timeline.clear()
        self._notify_state()

    def push_user_message(self, text: str) -> dict[str, Any]:
        clean = str(text).strip()
        if not clean:
            return {"ok": False, "resolved_question": False, "text": ""}

        with self._lock:
            if self._pending_question is not None and not self._pending_question["event"].is_set():
                resolved = self.submit_answer(clean)
                return {"ok": resolved, "resolved_question": resolved, "text": clean}

            ts = datetime.now().strftime("%H:%M:%S")
            self._user_queue.append({"ts": ts, "text": clean})
            self._timeline.append(
                {
                    "id": self._next_id(),
                    "ts": ts,
                    "role": "user",
                    "text": clean,
                    "options": [],
                }
            )
        self._notify_state()
        return {"ok": True, "resolved_question": False, "text": clean}

    def drain_user_messages(self) -> list[str]:
        with self._lock:
            if not self._user_queue:
                return []
            msgs = [item["text"] for item in self._user_queue]
            self._user_queue.clear()
        self._notify_state()
        return msgs

    def peek_user_messages(self) -> list[str]:
        with self._lock:
            return [item["text"] for item in self._user_queue]

    def ask_user(
        self,
        question: str,
        options: list[str] | None = None,
        timeout_s: float = 180.0,
    ) -> dict[str, Any]:
        q_clean = str(question).strip()
        if not q_clean:
            return {"ok": False, "error": "Question text cannot be empty."}

        timeout_s = max(5.0, min(600.0, float(timeout_s)))
        opt_list = [str(o).strip() for o in (options or []) if str(o).strip()][:8]
        ev = threading.Event()

        with self._lock:
            # Cancel any stale question first so threads never stay orphaned
            if self._pending_question is not None and not self._pending_question["event"].is_set():
                self._pending_question["cancelled"] = True
                self._pending_question["cancel_reason"] = "Superseded by a newer question."
                self._pending_question["event"].set()

            prev_status = copy.deepcopy(self._status)
            q_id = self._next_id()
            q_entry: dict[str, Any] = {
                "id": q_id,
                "question": q_clean,
                "options": opt_list,
                "event": ev,
                "answer": None,
                "cancelled": False,
                "cancel_reason": "",
            }
            self._pending_question = q_entry
            self._status["state"] = "asking"
            self._status["step"] = q_clean[:120]
            self._timeline.append(
                {
                    "id": q_id,
                    "ts": datetime.now().strftime("%H:%M:%S"),
                    "role": "question",
                    "text": q_clean,
                    "options": opt_list,
                }
            )
            q_payload = {
                "id": q_id,
                "question": q_clean,
                "options": list(opt_list),
            }

        self._notify_question(q_payload)
        self._notify_state()

        deadline = time.monotonic() + timeout_s
        while not ev.is_set() and time.monotonic() < deadline:
            ev.wait(timeout=0.2)

        with self._lock:
            if self._pending_question is q_entry:
                self._pending_question = None

            if q_entry["answer"] is not None:
                if self._paused:
                    self._status["state"] = "paused"
                    self._status["step"] = "متوقف مؤقتاً (إيدك على الجهاز)"
                elif prev_status.get("state") == "working":
                    self._status["state"] = "working"
                    self._status["step"] = f"تم استلام الرد: {str(q_entry['answer'])[:60]}"
                else:
                    self._status["state"] = "idle"
                    self._status["step"] = "جاهز للأوامر"
                result = {"ok": True, "answer": q_entry["answer"], "question": q_clean}
            else:
                reason = q_entry["cancel_reason"] or f"Timed out after {int(timeout_s)}s waiting for user answer."
                self._timeline.append(
                    {
                        "id": self._next_id(),
                        "ts": datetime.now().strftime("%H:%M:%S"),
                        "role": "warn",
                        "text": reason,
                        "options": [],
                    }
                )
                self._status["state"] = "paused" if self._paused else "idle"
                self._status["step"] = "جاهز للأوامر" if not self._paused else "متوقف مؤقتاً"
                result = {"ok": False, "error": reason}

        self._notify_state()
        return result

    def submit_answer(self, answer: str) -> bool:
        ans = str(answer).strip()
        if not ans:
            return False
        with self._lock:
            q_entry = self._pending_question
            if q_entry is None or q_entry["event"].is_set():
                return False
            q_entry["answer"] = ans
            self._timeline.append(
                {
                    "id": self._next_id(),
                    "ts": datetime.now().strftime("%H:%M:%S"),
                    "role": "answer",
                    "text": ans,
                    "options": [],
                }
            )
            q_entry["event"].set()
        self._notify_state()
        return True

    def cancel_pending_question(self, reason: str = "Cancelled by user stop") -> None:
        with self._lock:
            q_entry = self._pending_question
            if q_entry is not None and not q_entry["event"].is_set():
                q_entry["cancelled"] = True
                q_entry["cancel_reason"] = reason
                q_entry["event"].set()
        self._notify_state()

    def set_paused(self, paused: bool, reason: str = "") -> None:
        with self._lock:
            self._paused = bool(paused)
            if self._paused:
                self._status["state"] = "paused"
                self._status["step"] = reason or "متوقف مؤقتاً (Takeover)"
            else:
                if self._pending_question is not None and not self._pending_question["event"].is_set():
                    self._status["state"] = "asking"
                else:
                    self._status["state"] = "idle"
                    self._status["step"] = reason or "تم الاستئناف"
        self._notify_state()

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def has_pending_question(self) -> bool:
        with self._lock:
            return self._pending_question is not None and not self._pending_question["event"].is_set()

    def get_interaction_mode(self) -> str:
        with self._lock:
            return self._interaction_mode

    def set_interaction_mode(self, mode: str) -> str:
        m = "guide" if str(mode).strip().lower() in ("guide", "guide_me", "sticky") else "autopilot"
        with self._lock:
            self._interaction_mode = m
            if self._status["state"] == "idle":
                self._status["step"] = "وضع الإرشاد الحي (Guide Me)" if m == "guide" else "جاهز للأوامر"
        self._notify_state()
        return m

    def toggle_interaction_mode(self) -> str:
        nxt = "guide" if self.get_interaction_mode() == "autopilot" else "autopilot"
        return self.set_interaction_mode(nxt)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            pq = None
            if self._pending_question is not None and not self._pending_question["event"].is_set():
                pq = {
                    "id": self._pending_question["id"],
                    "question": self._pending_question["question"],
                    "options": list(self._pending_question["options"]),
                }
            return {
                "status": copy.deepcopy(self._status),
                "paused": self._paused,
                "interaction_mode": self._interaction_mode,
                "timeline": list(self._timeline),
                "pending_question": pq,
                "queued_count": len(self._user_queue),
            }
