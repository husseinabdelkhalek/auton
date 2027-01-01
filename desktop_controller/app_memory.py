from __future__ import annotations

import copy
import json
import os
import shutil
import threading
import winreg
from pathlib import Path
from typing import Any

from .config import BASE_DIR

MEMORY_PATH = BASE_DIR / "app_memory.json"

BUILTIN_PROFILES: dict[str, dict[str, Any]] = {
    "chrome": {
        "name": "Google Chrome",
        "aliases": ["chrome", "google chrome", "browser", "كروم", "جوجل كروم", "متصفح"],
        "exe_candidates": [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            str(Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe"),
            "chrome.exe",
        ],
        "uri_schemes": ["https://", "http://"],
        "cli_examples": [
            'chrome.exe "https://example.com"',
            'chrome.exe --new-tab "https://youtube.com"',
        ],
        "shortcuts": {
            "focus_url": "ctrl+l",
            "new_tab": "ctrl+t",
            "close_tab": "ctrl+w",
            "reopen_tab": "ctrl+shift+t",
            "find": "ctrl+f",
            "devtools": "ctrl+shift+i",
            "refresh": "f5",
        },
        "control_strategy": "Use browser_dom_action (CDP) or web_fetch_smart/youtube_deep_research first. To navigate directly, launch with URL arg or use ctrl+l + clipboard paste.",
    },
    "edge": {
        "name": "Microsoft Edge",
        "aliases": ["edge", "msedge", "microsoft edge", "ايدج", "إيدج"],
        "exe_candidates": [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            "msedge.exe",
        ],
        "uri_schemes": ["https://", "http://", "microsoft-edge:"],
        "cli_examples": ['msedge.exe "https://example.com"'],
        "shortcuts": {
            "focus_url": "ctrl+l",
            "new_tab": "ctrl+t",
            "close_tab": "ctrl+w",
            "find": "ctrl+f",
        },
        "control_strategy": "Use browser_dom_action(browser='edge') or launch_app('edge', [url]) directly instead of clicking browser tabs/URL bars.",
    },
    "firefox": {
        "name": "Mozilla Firefox",
        "aliases": ["firefox", "ff", "فايرفوكس"],
        "exe_candidates": [
            r"C:\Program Files\Mozilla Firefox\firefox.exe",
            r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
            "firefox.exe",
        ],
        "uri_schemes": ["https://", "http://"],
        "cli_examples": ['firefox.exe -new-tab "https://example.com"'],
        "shortcuts": {"focus_url": "ctrl+l", "new_tab": "ctrl+t", "find": "ctrl+f"},
        "control_strategy": "Launch directly with URL argument or focus URL bar via ctrl+l.",
    },
    "brave": {
        "name": "Brave Browser",
        "aliases": ["brave", "بريف"],
        "exe_candidates": [
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            str(Path.home() / r"AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe"),
            "brave.exe",
        ],
        "uri_schemes": ["https://", "http://"],
        "cli_examples": ['brave.exe "https://example.com"'],
        "shortcuts": {"focus_url": "ctrl+l", "new_tab": "ctrl+t", "find": "ctrl+f"},
        "control_strategy": "Launch with URL argument or use ctrl+l to navigate directly.",
    },
    "vscode": {
        "name": "Visual Studio Code",
        "aliases": ["vscode", "code", "vs code", "في اس كود", "كود"],
        "exe_candidates": [
            str(Path.home() / r"AppData\Local\Programs\Microsoft VS Code\Code.exe"),
            r"C:\Program Files\Microsoft VS Code\Code.exe",
            "code.cmd",
        ],
        "uri_schemes": ["vscode://"],
        "cli_examples": ['code "F:\\path\\to\\project"', 'code --goto "file.py:12"'],
        "shortcuts": {
            "command_palette": "ctrl+shift+p",
            "quick_open": "ctrl+p",
            "terminal": "ctrl+`",
            "find_in_files": "ctrl+shift+f",
        },
        "control_strategy": "Open files/folders directly via CLI (`code path` or `--goto file:line`). Use command palette `ctrl+shift+p` instead of menu clicks.",
    },
    "explorer": {
        "name": "Windows Explorer",
        "aliases": ["explorer", "files", "file explorer", "ملفات", "المستكشف", "فايلز"],
        "exe_candidates": ["explorer.exe"],
        "uri_schemes": [],
        "cli_examples": [
            'explorer.exe "F:\\Projects"',
            'explorer.exe /select,"C:\\path\\file.txt"',
        ],
        "shortcuts": {
            "address_bar": "ctrl+l",
            "new_folder": "ctrl+shift+n",
            "search": "ctrl+f",
            "properties": "alt+enter",
        },
        "control_strategy": "For file operations, prefer run_shell_command (PowerShell). To show a folder/file to user, launch `explorer.exe /select,path`.",
    },
    "powershell": {
        "name": "Windows PowerShell",
        "aliases": ["powershell", "ps", "باورشيل"],
        "exe_candidates": ["powershell.exe"],
        "uri_schemes": [],
        "cli_examples": ['powershell.exe -NoProfile -Command "..."'],
        "shortcuts": {"interrupt": "ctrl+c", "clear": "ctrl+l"},
        "control_strategy": "Prefer run_shell_command tool in the background rather than opening a visible terminal window unless user asks to see it.",
    },
    "wt": {
        "name": "Windows Terminal",
        "aliases": ["wt", "terminal", "windows terminal", "تيرمنال", "الطرفية"],
        "exe_candidates": [
            str(Path.home() / r"AppData\Local\Microsoft\WindowsApps\wt.exe"),
            "wt.exe",
        ],
        "uri_schemes": [],
        "cli_examples": ['wt.exe -d "F:\\Projects"'],
        "shortcuts": {"new_tab": "ctrl+shift+t", "split_pane": "alt+shift+plus", "find": "ctrl+shift+f"},
        "control_strategy": "Use run_shell_command for hidden fast execution; launch wt.exe only if user wants an interactive terminal.",
    },
    "notepad": {
        "name": "Notepad",
        "aliases": ["notepad", "مفكرة", "النوتباد"],
        "exe_candidates": ["notepad.exe"],
        "uri_schemes": [],
        "cli_examples": ['notepad.exe "C:\\path\\notes.txt"'],
        "shortcuts": {"save": "ctrl+s", "find": "ctrl+f", "select_all": "ctrl+a"},
        "control_strategy": "Write files via PowerShell/script first or pass file path directly; use clipboard_action('paste') for instant Unicode pasting.",
    },
    "calc": {
        "name": "Calculator",
        "aliases": ["calc", "calculator", "الحاسبة", "آلة حاسبة"],
        "exe_candidates": ["calc.exe"],
        "uri_schemes": ["calculator://"],
        "cli_examples": ["calc.exe"],
        "shortcuts": {"copy": "ctrl+c", "paste": "ctrl+v", "clear": "escape"},
        "control_strategy": "Compute math via Python/PowerShell instantly; open calc.exe or drive buttons via uia_action if user wants visual calculation.",
    },
    "settings": {
        "name": "Windows Settings",
        "aliases": ["settings", "windows settings", "الاعدادات", "الإعدادات"],
        "exe_candidates": ["ms-settings:"],
        "uri_schemes": [
            "ms-settings:",
            "ms-settings:display",
            "ms-settings:network-wifi",
            "ms-settings:bluetooth",
            "ms-settings:sound",
            "ms-settings:appsfeatures",
            "ms-settings:windowsupdate",
        ],
        "cli_examples": ["ms-settings:network-wifi", "ms-settings:display"],
        "shortcuts": {"search": "ctrl+f"},
        "control_strategy": "Launch deep `ms-settings:<page>` URI directly (e.g. `ms-settings:bluetooth`, `ms-settings:display`) and toggle switches via uia_action.",
    },
    "whatsapp": {
        "name": "WhatsApp Desktop",
        "aliases": ["whatsapp", "wa", "واتس", "واتساب"],
        "exe_candidates": [],
        "uri_schemes": ["whatsapp://"],
        "cli_examples": ['whatsapp://send?phone=201XXXXXXXXX&text=hello'],
        "shortcuts": {
            "search_chats": "ctrl+f",
            "new_chat": "ctrl+n",
            "next_chat": "ctrl+tab",
        },
        "control_strategy": "Use `whatsapp://send?phone=...` URI or `ctrl+f` to find chat -> uia_action/clipboard_action('paste') -> ALWAYS capture_screen to verify chat header before pressing Enter!",
    },
    "telegram": {
        "name": "Telegram Desktop",
        "aliases": ["telegram", "tg", "تليجرام", "تيليجرام"],
        "exe_candidates": [
            str(Path.home() / r"AppData\Roaming\Telegram Desktop\Telegram.exe"),
            "Telegram.exe",
        ],
        "uri_schemes": ["tg://"],
        "cli_examples": ['tg://resolve?domain=username'],
        "shortcuts": {"search": "ctrl+k", "find": "ctrl+f"},
        "control_strategy": "Use `ctrl+k` / `ctrl+f` to search contacts directly, paste text via clipboard_action, verify header before sending.",
    },
    "discord": {
        "name": "Discord",
        "aliases": ["discord", "ديسكورد"],
        "exe_candidates": [
            str(Path.home() / r"AppData\Local\Discord\Update.exe"),
        ],
        "uri_schemes": ["discord://"],
        "cli_examples": ["discord://"],
        "shortcuts": {"quick_switcher": "ctrl+k", "mute": "ctrl+shift+m", "search": "ctrl+f"},
        "control_strategy": "Use `ctrl+k` Quick Switcher to jump straight to any server, channel, or DM by name.",
    },
    "spotify": {
        "name": "Spotify",
        "aliases": ["spotify", "سبوتيفاي"],
        "exe_candidates": [
            str(Path.home() / r"AppData\Roaming\Spotify\Spotify.exe"),
        ],
        "uri_schemes": ["spotify:"],
        "cli_examples": ["spotify:search:query"],
        "shortcuts": {"search": "ctrl+k", "play_pause": "space", "next": "ctrl+right"},
        "control_strategy": "Use `spotify:search:<query>` URI or `ctrl+k` search inside Spotify + `uia_action` / `space` to play.",
    },
    "vlc": {
        "name": "VLC Media Player",
        "aliases": ["vlc", "في ال سي"],
        "exe_candidates": [
            r"C:\Program Files\VideoLAN\VLC\vlc.exe",
            r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe",
            "vlc.exe",
        ],
        "uri_schemes": [],
        "cli_examples": ['vlc.exe "C:\\video.mp4"'],
        "shortcuts": {"play_pause": "space", "fullscreen": "f", "mute": "m"},
        "control_strategy": "Pass media path or stream URL directly as CLI argument to vlc.exe.",
    },
    "excel": {
        "name": "Microsoft Excel",
        "aliases": ["excel", "اكسل", "إكسل"],
        "exe_candidates": [
            r"C:\Program Files\Microsoft Office\root\Office16\EXCEL.EXE",
            r"C:\Program Files (x86)\Microsoft Office\root\Office16\EXCEL.EXE",
            "EXCEL.EXE",
        ],
        "uri_schemes": [],
        "cli_examples": ['EXCEL.EXE "C:\\sheet.xlsx"'],
        "shortcuts": {"save": "ctrl+s", "find": "ctrl+f", "go_to": "ctrl+g"},
        "control_strategy": "Read/create Excel files faster via Python scripts if data manipulation is needed, then open in Excel.",
    },
    "winword": {
        "name": "Microsoft Word",
        "aliases": ["word", "winword", "وورد"],
        "exe_candidates": [
            r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE",
            r"C:\Program Files (x86)\Microsoft Office\root\Office16\WINWORD.EXE",
            "WINWORD.EXE",
        ],
        "uri_schemes": [],
        "cli_examples": ['WINWORD.EXE "C:\\doc.docx"'],
        "shortcuts": {"save": "ctrl+s", "find": "ctrl+f", "paste": "ctrl+v"},
        "control_strategy": "Launch directly with file path or paste formatted text quickly via clipboard_action.",
    },
    "taskmgr": {
        "name": "Task Manager",
        "aliases": ["taskmgr", "task manager", "مدير المهام"],
        "exe_candidates": ["taskmgr.exe"],
        "uri_schemes": [],
        "cli_examples": ["taskmgr.exe"],
        "shortcuts": {"search": "alt+f"},
        "control_strategy": "Prefer PowerShell `Get-Process` / `Stop-Process` via run_shell_command over clicking Task Manager UI.",
    },
}


class AppMemory:
    """Persistent knowledge base of installed Windows apps, shortcuts, CLI patterns, and learned notes."""

    def __init__(self, path: Path = MEMORY_PATH) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._apps: dict[str, dict[str, Any]] = {}
        self._accounts: list[dict[str, Any]] = []
        self._indexing = False
        self._load_or_seed()

    def _resolve_candidates(self, candidates: list[str]) -> str:
        for c in candidates:
            if c.endswith(":"):
                return c
            if Path(c).exists():
                return c
            found = shutil.which(c)
            if found:
                return found
        return ""

    def _load_or_seed(self) -> None:
        with self._lock:
            existing: dict[str, Any] = {}
            existing_accounts: list[dict[str, Any]] = []
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict) and isinstance(raw.get("apps"), dict):
                        existing = raw["apps"]
                    if isinstance(raw, dict) and isinstance(raw.get("accounts"), list):
                        existing_accounts = [a for a in raw["accounts"] if isinstance(a, dict)]
                except Exception:
                    existing = {}
                    existing_accounts = []

            merged: dict[str, dict[str, Any]] = {}
            # Seed builtins first while preserving any user/agent learned state
            for key, prof in BUILTIN_PROFILES.items():
                prev = existing.get(key, {})
                exe = prev.get("exe_path") or self._resolve_candidates(prof.get("exe_candidates", []))
                aliases = list(dict.fromkeys([*prof.get("aliases", []), *prev.get("aliases", [])]))
                shortcuts = {**prof.get("shortcuts", {}), **prev.get("shortcuts", {})}
                cli_examples = list(dict.fromkeys([*prof.get("cli_examples", []), *prev.get("cli_examples", [])]))
                merged[key] = {
                    "key": key,
                    "name": prev.get("name") or prof["name"],
                    "aliases": aliases,
                    "exe_path": exe,
                    "lnk_path": prev.get("lnk_path", ""),
                    "uri_schemes": list(dict.fromkeys([*prof.get("uri_schemes", []), *prev.get("uri_schemes", [])])),
                    "cli_examples": cli_examples,
                    "shortcuts": shortcuts,
                    "control_strategy": prev.get("control_strategy") or prof.get("control_strategy", ""),
                    "learned_notes": list(prev.get("learned_notes", [])),
                    "launch_count": int(prev.get("launch_count", 0)),
                    "source": prev.get("source", "builtin"),
                }

            # Keep previously discovered or learned custom apps
            for key, prev in existing.items():
                if key not in merged and isinstance(prev, dict):
                    merged[key] = prev

            self._apps = merged
            self._accounts = existing_accounts
            self._save_unlocked()

    def _save_unlocked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 3,
            "count": len(self._apps),
            "accounts_count": len(self._accounts),
            "apps": self._apps,
            "accounts": self._accounts,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def refresh_index_async(self) -> None:
        with self._lock:
            if self._indexing:
                return
            self._indexing = True
        threading.Thread(target=self.refresh_index_sync, name="AppMemoryIndexer", daemon=True).start()

    def refresh_index_sync(self) -> dict[str, Any]:
        discovered: dict[str, dict[str, Any]] = {}

        # 1. Scan Start Menu .lnk shortcuts & resolve target executables via COM
        start_dirs = [
            Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
            Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
        ]
        shell = None
        com_ready = False
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            com_ready = True
            shell = win32com.client.Dispatch("WScript.Shell")
        except Exception:
            shell = None

        try:
            for sdir in start_dirs:
                if not sdir.exists():
                    continue
                for lnk in sdir.rglob("*.lnk"):
                    stem = lnk.stem.strip()
                    low = stem.lower()
                    if not stem or any(bad in low for bad in ("uninstall", "readme", "help", "license", "إزالة")):
                        continue
                    target_path = ""
                    if shell is not None:
                        try:
                            sc = shell.CreateShortcut(str(lnk))
                            tp = str(sc.TargetPath or "").strip()
                            if tp and Path(tp).exists() and tp.lower().endswith((".exe", ".cmd", ".bat", ".msc")):
                                target_path = tp
                        except Exception:
                            pass
                    key = self._normalize_key(stem)
                    if not key:
                        continue
                    discovered[key] = {
                        "key": key,
                        "name": stem,
                        "aliases": [low],
                        "exe_path": target_path,
                        "lnk_path": str(lnk),
                        "source": "start_menu",
                    }
        finally:
            if com_ready:
                try:
                    import pythoncom

                    pythoncom.CoUninitialize()
                except Exception:
                    pass

        # 2. Scan Windows Registry App Paths (HKLM & HKCU)
        reg_subkey = r"Software\Microsoft\Windows\CurrentVersion\App Paths"
        for root_hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(root_hive, reg_subkey, 0, winreg.KEY_READ) as hkey:
                    idx = 0
                    while True:
                        try:
                            sub_name = winreg.EnumKey(hkey, idx)
                            idx += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(hkey, sub_name, 0, winreg.KEY_READ) as sk:
                                exe_val, _ = winreg.QueryValueEx(sk, "")
                                exe_clean = str(exe_val or "").strip().strip('"')
                                if exe_clean and Path(exe_clean).exists():
                                    stem = Path(sub_name).stem.lower()
                                    key = self._normalize_key(stem)
                                    if key not in discovered:
                                        discovered[key] = {
                                            "key": key,
                                            "name": Path(exe_clean).stem,
                                            "aliases": [stem, sub_name.lower()],
                                            "exe_path": exe_clean,
                                            "lnk_path": "",
                                            "source": "registry_app_paths",
                                        }
                                    elif not discovered[key].get("exe_path"):
                                        discovered[key]["exe_path"] = exe_clean
                        except Exception:
                            continue
            except OSError:
                continue

        with self._lock:
            try:
                for dkey, dval in discovered.items():
                    # Try matching existing entry by exe_path stem or alias
                    matched_key = self._match_existing_key_unlocked(dval["name"], dval.get("exe_path", ""))
                    if matched_key:
                        entry = self._apps[matched_key]
                        if not entry.get("exe_path") and dval.get("exe_path"):
                            entry["exe_path"] = dval["exe_path"]
                        if not entry.get("lnk_path") and dval.get("lnk_path"):
                            entry["lnk_path"] = dval["lnk_path"]
                        for al in dval.get("aliases", []):
                            if al and al not in entry.setdefault("aliases", []):
                                entry["aliases"].append(al)
                    else:
                        self._apps[dkey] = {
                            "key": dkey,
                            "name": dval["name"],
                            "aliases": list(dict.fromkeys([dkey, *dval.get("aliases", [])])),
                            "exe_path": dval.get("exe_path", ""),
                            "lnk_path": dval.get("lnk_path", ""),
                            "uri_schemes": [],
                            "cli_examples": [],
                            "shortcuts": {},
                            "control_strategy": "Use launch_app by name/exe, then inspect_ui or uia_action before falling back to mouse coordinates.",
                            "learned_notes": [],
                            "launch_count": 0,
                            "source": dval.get("source", "discovered"),
                        }
                self._save_unlocked()
            finally:
                self._indexing = False

        return self.summary_stats()

    @staticmethod
    def _normalize_key(raw: str) -> str:
        clean = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in raw.strip().lower())
        while "__" in clean:
            clean = clean.replace("__", "_")
        return clean.strip("_")[:60]

    def _match_existing_key_unlocked(self, name: str, exe_path: str) -> str | None:
        n_low = name.strip().lower()
        exe_stem = Path(exe_path).stem.lower() if exe_path else ""
        for k, entry in self._apps.items():
            if k == n_low or entry.get("name", "").lower() == n_low:
                return k
            aliases = [str(a).lower() for a in entry.get("aliases", [])]
            if n_low in aliases or (exe_stem and (exe_stem == k or exe_stem in aliases)):
                return k
            if exe_path and entry.get("exe_path", "").lower() == exe_path.lower():
                return k
        return None

    def find_app(self, query: str, limit: int = 5) -> dict[str, Any]:
        q = query.strip().lower()
        with self._lock:
            if not q:
                # Return most used + builtin apps
                ranked = sorted(
                    self._apps.values(),
                    key=lambda x: (x.get("launch_count", 0), 1 if x.get("source") == "builtin" else 0),
                    reverse=True,
                )[: max(1, limit)]
                return {
                    "ok": True,
                    "query": query,
                    "total_indexed": len(self._apps),
                    "matches": copy.deepcopy(ranked),
                }

            scored: list[tuple[int, dict[str, Any]]] = []
            for key, entry in self._apps.items():
                score = 0
                name_low = str(entry.get("name", "")).lower()
                aliases = [str(a).lower() for a in entry.get("aliases", [])]
                exe_low = str(entry.get("exe_path", "")).lower()
                notes_low = " ".join(str(n).lower() for n in entry.get("learned_notes", []))

                if q == key or q == name_low or q in aliases:
                    score += 100
                elif key.startswith(q) or name_low.startswith(q) or any(a.startswith(q) for a in aliases):
                    score += 75
                elif q in key or q in name_low or any(q in a for a in aliases):
                    score += 55
                elif q in exe_low or q in notes_low:
                    score += 30

                if score > 0:
                    if entry.get("exe_path") or entry.get("lnk_path") or entry.get("uri_schemes"):
                        score += 10
                    if entry.get("source") == "builtin":
                        score += 5
                    score += min(15, int(entry.get("launch_count", 0)))
                    scored.append((score, entry))

            scored.sort(key=lambda item: item[0], reverse=True)
            matches = [copy.deepcopy(item[1]) for item in scored[: max(1, limit)]]
            return {
                "ok": True,
                "query": query,
                "total_indexed": len(self._apps),
                "matches": matches,
            }

    def resolve_launch_target(self, target: str) -> str | None:
        raw = target.strip()
        if not raw:
            return None
        res = self.find_app(raw, limit=1)
        matches = res.get("matches", [])
        if not matches:
            return None
        top = matches[0]
        # Prefer exe_path if it exists on disk, else lnk_path if it exists
        exe = str(top.get("exe_path") or "").strip()
        if exe and (exe.endswith(":") or Path(exe).exists() or shutil.which(exe)):
            return exe
        lnk = str(top.get("lnk_path") or "").strip()
        if lnk and Path(lnk).exists():
            return lnk
        return None

    def increment_launch_count(self, target: str) -> None:
        q = target.strip().lower()
        stem = Path(q).stem
        with self._lock:
            matched = self._match_existing_key_unlocked(q, target) or self._match_existing_key_unlocked(stem, target)
            if matched:
                self._apps[matched]["launch_count"] = int(self._apps[matched].get("launch_count", 0)) + 1
                self._save_unlocked()

    def remember_app(
        self,
        app: str,
        notes: str = "",
        shortcuts: dict[str, str] | None = None,
        cli_example: str = "",
        exe_path: str = "",
        alias: str = "",
        control_strategy: str = "",
    ) -> dict[str, Any]:
        raw = app.strip()
        if not raw:
            return {"ok": False, "error": "App name cannot be empty."}

        with self._lock:
            key = self._match_existing_key_unlocked(raw, exe_path) or self._normalize_key(raw)
            entry = self._apps.get(key)
            if entry is None:
                entry = {
                    "key": key,
                    "name": raw,
                    "aliases": [raw.lower()],
                    "exe_path": exe_path.strip(),
                    "lnk_path": "",
                    "uri_schemes": [],
                    "cli_examples": [],
                    "shortcuts": {},
                    "control_strategy": control_strategy.strip(),
                    "learned_notes": [],
                    "launch_count": 0,
                    "source": "learned",
                }
                self._apps[key] = entry

            if exe_path.strip():
                entry["exe_path"] = exe_path.strip()
            if alias.strip() and alias.strip().lower() not in entry["aliases"]:
                entry["aliases"].append(alias.strip().lower())
            if raw.lower() not in entry["aliases"]:
                entry["aliases"].append(raw.lower())
            if notes.strip() and notes.strip() not in entry["learned_notes"]:
                entry["learned_notes"].append(notes.strip())
            if cli_example.strip() and cli_example.strip() not in entry["cli_examples"]:
                entry["cli_examples"].append(cli_example.strip())
            if shortcuts:
                entry.setdefault("shortcuts", {}).update(
                    {str(k).strip(): str(v).strip() for k, v in shortcuts.items() if str(k).strip() and str(v).strip()}
                )
            if control_strategy.strip():
                entry["control_strategy"] = control_strategy.strip()

            self._save_unlocked()
            return {"ok": True, "app": copy.deepcopy(entry)}

    def record_observed_windows(self, windows: list[dict[str, Any]]) -> None:
        changed = False
        with self._lock:
            for w in windows:
                proc = str(w.get("process") or "").strip()
                if not proc:
                    continue
                stem = Path(proc).stem.lower()
                if not stem or stem in ("explorer", "applicationframehost", "textinputhost", "shellexperiencehost"):
                    continue
                if self._match_existing_key_unlocked(stem, proc) is None:
                    key = self._normalize_key(stem)
                    self._apps[key] = {
                        "key": key,
                        "name": Path(proc).stem,
                        "aliases": [stem, proc.lower()],
                        "exe_path": proc,
                        "lnk_path": "",
                        "uri_schemes": [],
                        "cli_examples": [],
                        "shortcuts": {},
                        "control_strategy": "Observed running process; use focus_window or inspect_ui/uia_action.",
                        "learned_notes": [],
                        "launch_count": 0,
                        "source": "observed_window",
                    }
                    changed = True
            if changed:
                self._save_unlocked()

    def find_account(self, query: str = "", service: str = "", limit: int = 8) -> dict[str, Any]:
        """Look up saved project -> service -> account/email mappings (non-secret routing metadata only)."""
        q = query.strip().lower()
        srv = service.strip().lower()
        with self._lock:
            if not q and not srv:
                return {
                    "ok": True,
                    "count": len(self._accounts),
                    "accounts": copy.deepcopy(self._accounts[: max(1, limit)]),
                }
            scored: list[tuple[int, dict[str, Any]]] = []
            for item in self._accounts:
                score = 0
                proj = str(item.get("project", "")).lower()
                s = str(item.get("service", "")).lower()
                acc = str(item.get("account", "")).lower()
                url = str(item.get("url", "")).lower()
                notes = str(item.get("notes", "")).lower()
                if srv:
                    if srv == s:
                        score += 50
                    elif srv in s:
                        score += 30
                    else:
                        continue
                if q:
                    if q == proj or q == acc:
                        score += 80
                    elif q in proj or q in acc or q in url or q in s or q in notes:
                        score += 45
                    else:
                        continue
                scored.append((score, item))
            scored.sort(key=lambda x: x[0], reverse=True)
            matches = [copy.deepcopy(x[1]) for x in scored[: max(1, limit)]]
            return {"ok": True, "query": query, "service": service, "count": len(matches), "accounts": matches}

    def remember_account(
        self,
        project: str,
        service: str,
        account: str,
        url: str = "",
        notes: str = "",
    ) -> dict[str, Any]:
        """Persist which email/account/URL owns a project on a service so Pilot never guesses or spams tabs again."""
        proj_c = project.strip()
        srv_c = service.strip()
        acc_c = account.strip()
        if not (srv_c and acc_c):
            return {"ok": False, "error": "Both service and account are required."}

        with self._lock:
            for item in self._accounts:
                if (
                    item.get("project", "").lower() == proj_c.lower()
                    and item.get("service", "").lower() == srv_c.lower()
                ):
                    item["account"] = acc_c
                    if url.strip():
                        item["url"] = url.strip()
                    if notes.strip():
                        item["notes"] = notes.strip()
                    self._save_unlocked()
                    return {"ok": True, "updated": True, "entry": copy.deepcopy(item)}

            entry = {
                "project": proj_c,
                "service": srv_c,
                "account": acc_c,
                "url": url.strip(),
                "notes": notes.strip(),
            }
            self._accounts.append(entry)
            self._save_unlocked()
            return {"ok": True, "updated": False, "entry": copy.deepcopy(entry)}

    def summary_stats(self) -> dict[str, Any]:
        with self._lock:
            learned = sum(1 for a in self._apps.values() if a.get("learned_notes") or a.get("source") == "learned")
            with_exe = sum(1 for a in self._apps.values() if a.get("exe_path"))
            return {
                "total_apps": len(self._apps),
                "with_exe": with_exe,
                "learned_profiles": learned,
                "saved_accounts": len(self._accounts),
                "indexing": self._indexing,
            }
