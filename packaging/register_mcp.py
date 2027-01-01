from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktop_controller.mcp_clients import connect_all_detected_clients, list_ai_clients


def main() -> int:
    res = connect_all_detected_clients()
    print(json.dumps({"result": res, "clients": list_ai_clients()}, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
