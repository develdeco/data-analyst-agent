"""Child process entry point for chart rendering (see `charts._Worker`).

Protocol: one JSON request per stdin line, {"spec", "version", "config", "max_bytes"};
one JSON reply per stdout line, {"svg"} or {"error", "reason"}. A renderer panic aborts
only this process; the parent restarts it.
"""

from __future__ import annotations

import json
import sys
from typing import Any

import vl_convert as vlc


def handle(req: dict[str, Any]) -> dict[str, str]:
    try:
        svg = vlc.vegalite_to_svg(
            req["spec"], vl_version=req["version"], config=req["config"], allowed_base_urls=[]
        )
    except Exception as exc:  # vl-convert raises ValueError with the JS error text
        return {"error": str(exc), "reason": "the chart renderer failed on this spec"}
    if len(svg) > int(req["max_bytes"]):
        return {"error": "svg too large", "reason": "the rendered chart is too large"}
    return {"svg": svg}


def main() -> int:
    out = sys.stdout.buffer
    for raw in sys.stdin.buffer:
        out.write(json.dumps(handle(json.loads(raw))).encode() + bytes([10]))
        out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
