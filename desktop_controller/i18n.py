"""Lightweight Arabic / English localization for Auton."""

from __future__ import annotations

from typing import Any

STRINGS: dict[str, dict[str, str]] = {
    # Tabs
    "tab_control": {"ar": "التحكم", "en": "Control"},
    "tab_assistant": {"ar": "المساعد", "en": "Assistant"},
    "tab_apps": {"ar": "التطبيقات", "en": "Apps"},
    "tab_activity": {"ar": "السجل", "en": "Activity"},
    # Control modes
    "mode_full": {"ar": "تحكم كامل", "en": "Full Control"},
    "mode_view": {"ar": "مشاهدة فقط", "en": "View Only"},
    "mode_off": {"ar": "إيقاف", "en": "Off"},
    # Status
    "ready": {"ar": "جاهز", "en": "Ready"},
    "connected_on": {"ar": "متصل · 127.0.0.1:{port}", "en": "Connected · 127.0.0.1:{port}"},
    "port_busy": {"ar": "المنفذ {port} مشغول", "en": "Port {port} busy"},
    "paused": {"ar": "متوقف مؤقتاً", "en": "Paused"},
    # Permissions
    "perm_screen": {"ar": "رؤية الشاشة والبحث الذكي", "en": "Screen View & Smart Research"},
    "perm_screen_sub": {"ar": "تحليل يوتيوب والمواقع وقراءة الشاشة", "en": "Analyze YouTube, web pages & screen"},
    "perm_mouse": {"ar": "الماوس وعناصر الواجهة", "en": "Mouse & UI Controls"},
    "perm_mouse_sub": {"ar": "التحكم التلقائي بالأزرار والنوافذ", "en": "Automate buttons and native windows"},
    "perm_keyboard": {"ar": "لوحة المفاتيح واللصق السريع", "en": "Keyboard & Instant Paste"},
    "perm_keyboard_sub": {"ar": "كتابة النصوص والاختصارات", "en": "Type text and keyboard shortcuts"},
    "perm_launch": {"ar": "فتح التطبيقات والروابط", "en": "Launch Apps & URLs"},
    "perm_launch_sub": {"ar": "تشغيل البرامج والمواقع المطلوبة", "en": "Open desktop apps and websites"},
    "perm_commands": {"ar": "أوامر النظام في الخلفية", "en": "Background Shell Commands"},
    "perm_commands_sub": {"ar": "تنفيذ أوامر PowerShell بدون نوافذ", "en": "Run silent PowerShell commands"},
    # Updates card
    "upd_title": {"ar": "التحديثات · الإصدار v{ver}", "en": "Updates · Version v{ver}"},
    "upd_auto_on": {"ar": "التحقق التلقائي مفعّل", "en": "Automatic update check enabled"},
    "upd_check_btn": {"ar": "  فحص التحديثات", "en": "  Check Updates"},
    "upd_now_btn": {"ar": "  تحديث الآن", "en": "  Update Now"},
    "upd_install_restart": {"ar": "تثبيت وإعادة تشغيل", "en": "Install & Restart"},
    "upd_auto_bg": {"ar": "تحديث تلقائي في الخلفية", "en": "Auto-update in background"},
    "upd_auto_bg_sub": {
        "ar": "تحميل التحديثات تلقائياً وتطبيقها بسلاسة عند الإغلاق أو بضغطة زر",
        "en": "Download updates silently and apply smoothly on exit or in 1 click",
    },
    "upd_telemetry": {"ar": "إحصائيات الاستخدام المجهولة", "en": "Anonymous Usage Stats"},
    "upd_telemetry_sub": {
        "ar": "إرسال رقم إصدار مجهول فقط لمعرفة عدد المستخدمين النشطين",
        "en": "Send anonymous version heartbeat to count active users",
    },
    # Language & bottom bar
    "lang_label": {"ar": "اللغة / Language", "en": "Language / اللغة"},
    "startup_label": {"ar": "التشغيل مع الويندوز", "en": "Start with Windows"},
    "emergency_stop": {"ar": "  إيقاف الطوارئ (F12)", "en": "  Emergency Stop (F12)"},
    # Assistant tab
    "ext_connected": {"ar": "إضافة المتصفح (متصلة)", "en": "Browser Extension (Connected)"},
    "ext_optional": {"ar": "إضافة المتصفح (اختيارية للتحكم السريع)", "en": "Browser Extension (Optional Fast Control)"},
    "ext_setup_btn": {"ar": "شرح وتثبيت الإضافة", "en": "Install Extension Guide"},
    "mcp_connect_all": {"ar": "توصيل الكل", "en": "Connect All"},
    "mcp_copy_json": {"ar": "نسخ JSON", "en": "Copy JSON"},
    "active_ai_prefix": {"ar": "المساعد النشط من الكبسولة", "en": "Active Capsule AI"},
    "switch_ai_btn": {"ar": "تغيير المساعد (AI) ▾", "en": "Switch AI ▾"},
    # Tray
    "tray_open": {"ar": "فتح الإعدادات", "en": "Open Settings"},
    "tray_hud": {"ar": "إظهار / طي الكبسولة (Ctrl+Alt+Space)", "en": "Toggle Capsule (Ctrl+Alt+Space)"},
    "tray_pause": {"ar": "إيقاف مؤقت / استئناف (Esc×2)", "en": "Pause / Resume (Esc×2)"},
    "tray_updates": {"ar": "التحقق من التحديثات", "en": "Check for Updates"},
    "tray_stop": {"ar": "إيقاف الطوارئ (F12)", "en": "Emergency Stop (F12)"},
    "tray_quit": {"ar": "إنهاء البرنامج", "en": "Quit Auton"},
    # HUD Capsule
    "hud_placeholder": {"ar": "اسأل Auton أو ابعت أمر...", "en": "Ask Auton or send a command..."},
    "hud_placeholder_steer": {"ar": "أضف توجيه...", "en": "Add mid-task steering..."},
    "hud_placeholder_img": {"ar": "اسأل Auton أو الصق صورة...", "en": "Ask Auton or paste an image..."},
    "hud_ready": {"ar": "Auton  ·  جاهز", "en": "Auton  ·  Ready"},
    "hud_done": {"ar": "خلصت ✓", "en": "Done ✓"},
    "hud_working": {"ar": "جاري العمل", "en": "Working"},
    "hud_mode_auto": {"ar": "تلقائي", "en": "Auto"},
    "hud_mode_guide": {"ar": "إرشاد", "en": "Guide"},
    "sender_you": {"ar": "أنت", "en": "You"},
    "sender_answer": {"ar": "إجابتك", "en": "Your Answer"},
    "sender_question": {"ar": "سؤال من Auton", "en": "Auton asks"},
    "sender_ai": {"ar": "Auton", "en": "Auton"},
}


def get_lang(config: Any) -> str:
    try:
        lang = str(config.get("ui", "language", default="ar") or "ar").strip().lower()
        return "en" if lang.startswith("en") else "ar"
    except Exception:
        return "ar"


def is_rtl(lang: str) -> bool:
    return lang != "en"


def t(key: str, lang: str = "ar", **kwargs: Any) -> str:
    entry = STRINGS.get(key)
    if not entry:
        return key
    raw = entry.get(lang, entry.get("ar", key))
    if kwargs:
        try:
            return raw.format(**kwargs)
        except Exception:
            return raw
    return raw
