from __future__ import annotations

import asyncio
import base64
import json
import os
import threading
import time
from collections import deque
from typing import Any, Callable

from .config import ConfigManager
from .privacy import scrub_data
from .steering import SteeringBroker

try:
    import numpy as np
    import sounddevice as sd
    import websockets
    VOICE_DEPS_AVAILABLE = True
except Exception:
    np = None  # type: ignore[assignment]
    sd = None  # type: ignore[assignment]
    websockets = None  # type: ignore[assignment]
    VOICE_DEPS_AVAILABLE = False

try:
    import speech_recognition as sr  # type: ignore[import-untyped]
    SR_AVAILABLE = True
except Exception:
    sr = None  # type: ignore[assignment]
    SR_AVAILABLE = False

_IN_RATE = 16000
_OUT_RATE = 24000
_IN_CHUNK = 400  # 25ms @ 16kHz

_LIVE_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "inspect_ui",
        "description": "Inspect visible UI elements of the foreground window.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "max_items": {"type": "integer"}}},
    },
    {
        "name": "uia_action",
        "description": "Invoke, click, focus, or type into a Windows UI element by name or automation_id.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string"},
                "name": {"type": "string"},
                "automation_id": {"type": "string"},
                "control_type": {"type": "string"},
                "text": {"type": "string"},
                "press_enter": {"type": "boolean"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "browser_dom_action",
        "description": "Control the user's open browser tabs (list_tabs, snapshot_dom, navigate, click, type, get_network_apis).",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string"},
                "url": {"type": "string"},
                "element_id": {"type": "integer"},
                "selector": {"type": "string"},
                "text": {"type": "string"},
                "press_enter": {"type": "boolean"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "launch_app",
        "description": "Launch a desktop application by name.",
        "parameters": {"type": "object", "properties": {"app": {"type": "string"}}, "required": ["app"]},
    },
    {
        "name": "annotate_screen",
        "description": "Highlight a target on screen in Sticky Guide Mode.",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "width": {"type": "integer"},
                "height": {"type": "integer"},
                "label": {"type": "string"},
                "sticky": {"type": "boolean"},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "run_skill",
        "description": "Replay a saved 0-token compiled Workflow Skill by skill_id.",
        "parameters": {
            "type": "object",
            "properties": {"skill_id": {"type": "string"}, "args": {"type": "object"}},
            "required": ["skill_id"],
        },
    },
    {
        "name": "youtube_deep_research",
        "description": "Search and deeply analyze YouTube videos (transcripts + comments).",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "max_videos": {"type": "integer"}}, "required": ["query"]},
    },
]

_LIVE_SYSTEM_PROMPT = (
    "You are Antigravity Pilot — a fast, concise, friendly bilingual (Egyptian Arabic & English) "
    "Windows desktop co-pilot. Keep spoken responses brief and natural. Execute desktop and browser "
    "tools asynchronously while talking, and obey user interruptions immediately."
)


class VoiceLiveSession:
    """
    Real-time bidirectional voice session powered by Gemini Live API over WebSocket.
    - 16kHz mono int16 mic input -> 24kHz mono int16 speaker output.
    - Non-blocking async tool calls (`asyncio.create_task`) while speaking.
    - <50ms playback flush on barge-in (`interrupted: true`) + speaker echo gate.
    - Emits normalized RMS levels for the Frosted Capsule Live Waveform.
    """

    def __init__(
        self,
        config: ConfigManager,
        steering: SteeringBroker,
        execute_tool_fn: Callable[[str, dict[str, Any]], dict[str, Any]],
        on_level: Callable[[float, bool], None] | None = None,
        on_state: Callable[[bool], None] | None = None,
        on_transcript: Callable[[str], None] | None = None,
    ) -> None:
        self.config = config
        self.steering = steering
        self.execute_tool_fn = execute_tool_fn
        self.on_level = on_level
        self.on_state = on_state
        self.on_transcript = on_transcript

        self._lock = threading.Lock()
        self._active = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        # Playback PCM buffer (24kHz int16 bytes)
        self._play_lock = threading.Lock()
        self._play_queue: deque[bytes] = deque()
        self._play_buf = bytearray()
        self._is_playing_audio = False

        # Speaker-mode VAD barge-in gate state
        self._speaker_voice_ms: float = 0.0

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def _resolve_key(self) -> str:
        key = str(self.config.get("agent", "api_key", default="")).strip()
        if not key:
            key = os.environ.get("GEMINI_API_KEY", "").strip()
        return key

    def start(self) -> tuple[bool, str]:
        if sd is None or np is None:
            msg = "مكتبات الصوت (sounddevice / numpy) غير مثبتة."
            self.steering.add_timeline("warn", msg)
            return False, msg

        api_key = self._resolve_key()
        use_gemini_live = bool(api_key and websockets is not None and str(self.config.get("agent", "provider", default="")).strip().lower() == "gemini" and str(self.config.get("agent", "active_backend", default="auto")).strip().lower() in ("api", "gemini"))

        if not use_gemini_live and not SR_AVAILABLE:
            if api_key and websockets is not None:
                use_gemini_live = True
            else:
                msg = "مكتبة التعرف على الصوت (SpeechRecognition) غير مثبتة."
                self.steering.add_timeline("warn", msg)
                return False, msg

        with self._lock:
            if self._active:
                return True, "already_running"
            self._active = True
            self._stop_event.clear()

        if use_gemini_live:
            self.steering.set_status("working", step="الصوت الحي متصل · اتكلم الآن", source="voice")
            target_fn = self._run_thread
            args = (api_key,)
        else:
            self.steering.set_status("working", step="باسمعك الآن · اتكلم وهنفّذ فوراً", source="voice")
            target_fn = self._run_free_voice_thread
            args = ()

        if self.on_state:
            self.on_state(True)

        self._thread = threading.Thread(
            target=target_fn,
            args=args,
            name="AutonVoice",
            daemon=True,
        )
        self._thread.start()
        return True, "started"

    def _run_free_voice_thread(self) -> None:
        """Free, zero-API-key voice-to-command using sounddevice + SpeechRecognition (Arabic & English)."""
        assert sd is not None and np is not None and sr is not None
        chunks: list[bytes] = []
        started_speaking = False
        silence_sec = 0.0
        elapsed_sec = 0.0
        max_record_sec = 18.0
        max_wait_speech_sec = 8.0
        silence_limit_sec = 1.45
        speech_threshold = 0.018

        def _cb(indata, frames, _time_info, _status) -> None:
            nonlocal started_speaking, silence_sec, elapsed_sec
            if self._stop_event.is_set():
                return
            arr = np.asarray(indata, dtype=np.int16).reshape(-1)
            rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)) / 32768.0) if arr.size else 0.0
            if self.on_level:
                self.on_level(min(1.0, rms * 10.0), rms > speech_threshold)

            dur = frames / float(_IN_RATE)
            elapsed_sec += dur
            chunks.append(arr.tobytes())

            if rms >= speech_threshold:
                started_speaking = True
                silence_sec = 0.0
            elif started_speaking:
                silence_sec += dur
                if silence_sec >= silence_limit_sec:
                    self._stop_event.set()
            elif elapsed_sec >= max_wait_speech_sec:
                self._stop_event.set()

            if elapsed_sec >= max_record_sec:
                self._stop_event.set()

        try:
            with sd.InputStream(
                samplerate=_IN_RATE,
                channels=1,
                dtype="int16",
                blocksize=800,
                callback=_cb,
            ):
                while not self._stop_event.is_set():
                    time.sleep(0.05)

            if self.on_level:
                self.on_level(0.0, False)

            pcm_bytes = b"".join(chunks)
            if not started_speaking or len(pcm_bytes) < _IN_RATE:  # < 0.5s
                self.steering.set_status("idle", step="لم يتم التقاط صوت — جرب تاني", source="")
                return

            self.steering.set_status("working", step="جاري تحويل الصوت لنص...", source="voice")
            recognizer = sr.Recognizer()
            audio_data = sr.AudioData(pcm_bytes, _IN_RATE, 2)

            transcript = ""
            try:
                transcript = str(recognizer.recognize_google(audio_data, language="ar-EG") or "").strip()
            except sr.UnknownValueError:
                try:
                    transcript = str(recognizer.recognize_google(audio_data, language="en-US") or "").strip()
                except Exception:
                    transcript = ""
            except Exception as exc:
                self.steering.add_timeline("warn", f"تعذر التعرف على الصوت (تأكد من الاتصال بالإنترنت): {exc}")
                return

            if not transcript:
                self.steering.add_timeline("warn", "لم أفهم الكلام بوضوح، جرب تتكلم تاني بصوت أوضح.")
                return

            if self.on_transcript:
                self.on_transcript(transcript)
            else:
                self.steering.add_timeline("user", transcript)
        except Exception as exc:
            self.steering.add_timeline("warn", f"خطأ في الميكروفون: {exc}")
        finally:
            self.stop()

    def stop(self) -> None:
        self._stop_event.set()
        self._clear_playback()
        with self._lock:
            was_active = self._active
            self._active = False
        if self.on_level:
            self.on_level(0.0, False)
        if was_active:
            if self.on_state:
                self.on_state(False)
            self.steering.set_status("idle", step="تم إيقاف الصوت الحي", source="")

    def toggle(self) -> bool:
        if self.is_active:
            self.stop()
            return False
        ok, _ = self.start()
        return ok

    def _clear_playback(self) -> None:
        """Flush queued TTS audio in <5ms for instantaneous barge-in."""
        with self._play_lock:
            self._play_queue.clear()
            self._play_buf.clear()
            self._is_playing_audio = False

    def _enqueue_playback(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        with self._play_lock:
            self._play_queue.append(pcm_bytes)
            self._is_playing_audio = True

    def _run_thread(self, api_key: str) -> None:
        try:
            asyncio.run(self._session_loop(api_key))
        except Exception as exc:
            self.steering.add_timeline("warn", f"انقطع الصوت الحي: {exc}")
        finally:
            self.stop()

    async def _session_loop(self, api_key: str) -> None:
        assert sd is not None and np is not None and websockets is not None
        model = str(
            self.config.get("voice", "model", default="gemini-2.5-flash-native-audio-preview-12-2025")
        ).strip()
        audio_mode = str(self.config.get("voice", "mode", default="headphones")).strip().lower()
        ws_url = (
            "wss://generativelanguage.googleapis.com/ws/"
            f"google.ai.generativelanguage.v1beta.BidiGenerateContent?key={api_key}"
        )

        loop = asyncio.get_running_loop()
        mic_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=40)

        def _mic_cb(indata, frames, _time_info, _status) -> None:
            if self._stop_event.is_set():
                return
            arr = indata[:, 0]
            rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2))) / 32768.0
            norm_lvl = min(1.0, rms * 8.5)

            # Speaker-mode echo suppression gate during active TTS playback
            playing = self._is_playing_audio
            send_pcm = True
            if audio_mode == "speaker" and playing:
                if norm_lvl >= 0.42:
                    self._speaker_voice_ms += (frames / _IN_RATE) * 1000.0
                    if self._speaker_voice_ms >= 260.0:
                        # Confirmed human barge-in over speaker!
                        self._clear_playback()
                        self.steering.push_user_message("[Voice Barge-In]")
                    else:
                        send_pcm = False
                else:
                    self._speaker_voice_ms = 0.0
                    send_pcm = False
            else:
                self._speaker_voice_ms = 0.0

            if self.on_level:
                self.on_level(norm_lvl, playing)

            if send_pcm:
                raw = arr.tobytes()
                try:
                    loop.call_soon_threadsafe(mic_q.put_nowait, raw)
                except Exception:
                    pass

        def _spk_cb(outdata, frames, _time_info, _status) -> None:
            need_bytes = frames * 2  # int16 mono
            with self._play_lock:
                while len(self._play_buf) < need_bytes and self._play_queue:
                    self._play_buf.extend(self._play_queue.popleft())
                if len(self._play_buf) >= need_bytes:
                    chunk = bytes(self._play_buf[:need_bytes])
                    del self._play_buf[:need_bytes]
                    self._is_playing_audio = True
                elif self._play_buf:
                    chunk = bytes(self._play_buf) + b"\x00" * (need_bytes - len(self._play_buf))
                    self._play_buf.clear()
                    self._is_playing_audio = False
                else:
                    chunk = b"\x00" * need_bytes
                    self._is_playing_audio = False
            outdata[:, 0] = np.frombuffer(chunk, dtype=np.int16)

        async with websockets.connect(ws_url, max_size=8 * 1024 * 1024, ping_interval=20) as ws:
            setup_msg = {
                "setup": {
                    "model": f"models/{model}",
                    "generationConfig": {"responseModalities": ["AUDIO"]},
                    "systemInstruction": {"parts": [{"text": _LIVE_SYSTEM_PROMPT}]},
                    "tools": [{"functionDeclarations": _LIVE_TOOL_DECLARATIONS}],
                }
            }
            await ws.send(json.dumps(setup_msg))

            in_stream = sd.InputStream(samplerate=_IN_RATE, channels=1, dtype="int16", blocksize=_IN_CHUNK, callback=_mic_cb)
            out_stream = sd.OutputStream(samplerate=_OUT_RATE, channels=1, dtype="int16", blocksize=480, callback=_spk_cb)

            with in_stream, out_stream:
                async def _send_mic() -> None:
                    while not self._stop_event.is_set():
                        try:
                            pcm = await asyncio.wait_for(mic_q.get(), timeout=0.2)
                        except asyncio.TimeoutError:
                            continue
                        b64 = base64.b64encode(pcm).decode("ascii")
                        await ws.send(
                            json.dumps({
                                "realtimeInput": {
                                    "mediaChunks": [{"mimeType": "audio/pcm;rate=16000", "data": b64}]
                                }
                            })
                        )

                async def _run_async_tool(call_id: str, fname: str, fargs: dict[str, Any]) -> None:
                    self.steering.set_status("working", step=f"صوت · تنفيذ {fname}...", source="voice")
                    res = await asyncio.to_thread(self.execute_tool_fn, fname, {**fargs, "_internal_agent": True})
                    if self.config.get("privacy", "enabled", default=True):
                        res = scrub_data(res)
                    try:
                        await ws.send(
                            json.dumps({
                                "toolResponse": {
                                    "functionResponses": [{"id": call_id, "name": fname, "response": {"result": res}}]
                                }
                            })
                        )
                    except Exception:
                        pass

                async def _recv_server() -> None:
                    async for raw in ws:
                        if self._stop_event.is_set():
                            break
                        try:
                            msg = json.loads(raw) if isinstance(raw, (str, bytes)) else {}
                        except Exception:
                            continue

                        sc = msg.get("serverContent") or {}
                        if sc.get("interrupted"):
                            self._clear_playback()
                            self.steering.set_status("working", step="مقاطعة صوتية · بستمع...", source="voice")
                            continue

                        mt = sc.get("modelTurn") or {}
                        for part in mt.get("parts") or []:
                            inline = part.get("inlineData") or {}
                            if inline.get("data") and "audio" in str(inline.get("mimeType", "")):
                                self._enqueue_playback(base64.b64decode(inline["data"]))
                            elif part.get("text"):
                                self.steering.add_timeline("agent", str(part["text"]))

                        tc = msg.get("toolCall") or {}
                        for fc in tc.get("functionCalls") or []:
                            asyncio.create_task(
                                _run_async_tool(str(fc.get("id", "")), str(fc.get("name", "")), fc.get("args") or {})
                            )

                send_task = asyncio.create_task(_send_mic())
                recv_task = asyncio.create_task(_recv_server())
                done, pending = await asyncio.wait({send_task, recv_task}, return_when=asyncio.FIRST_COMPLETED)
                for t in pending:
                    t.cancel()
