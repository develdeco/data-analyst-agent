"""Charts inside exported documents.

The HTML export inlines each chart as an SVG rendered offline by vl-convert (Vega-Lite
v6), so the file works without network or JavaScript. Specs are written by a model and the
rows come from the warehouse, so the SVG is sanitised before it is embedded and a spec
that points at external data is never rendered. The Markdown export cannot embed images
portably; it carries each chart as a title plus the data table behind it
(see ADR 0045).
"""

from __future__ import annotations

import atexit
import json
import logging
import re
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from typing import Any

from analyst.domain import ChartArtifact

VEGA_LITE_VERSION = "v6.4"
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

_ALLOWED_TAGS = frozenset(
    {
        "svg", "g", "path", "rect", "text", "tspan", "line", "circle", "ellipse", "polygon",
        "polyline", "defs", "clipPath", "linearGradient", "radialGradient", "stop", "title",
        "desc",
    }
)  # fmt: skip
_UNWRAP_TAGS = frozenset({"a"})  # hyperlink marks: keep the drawing, drop the link
_UNSAFE_VALUE = re.compile(r"javascript:|data:text|@import|expression\(|url\(\s*(?!['\"]?#)", re.I)
_MAX_TABLE_ROWS = 20
_RENDER_TIMEOUT_S = 60
_MAX_SVG_BYTES = 2_000_000
_GENERATORS = frozenset({"sequence", "sphere", "graticule"})
_log = logging.getLogger(__name__)
NEWLINE = bytes([10])  # request/reply framing of the renderer child: one JSON per line
# Defaults for specs that do not size themselves; a spec's own config still wins.
_CHART_CONFIG = {
    "view": {
        "continuousWidth": 560,
        "continuousHeight": 300,
        "discreteWidth": {"step": 80},
        "discreteHeight": {"step": 28},
    }
}


class ChartRenderError(Exception):
    """The chart cannot be drawn offline; the export falls back to its data table."""


def _unsafe_spec(node: Any, *, top: bool = True) -> str:
    """Why a spec must not be rendered, or "". The data of a chart is the query result
    placed at the top level by `build_chart`: external urls, data generators and any
    nested data source (layers, lookups) would draw values that came from no query."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "url":
                return "the chart spec references external data"
            if key in _GENERATORS and isinstance(value, dict | bool):
                return "the chart spec generates its own data"
            if key == "data" and not top and isinstance(value, dict):
                return "the chart spec carries a nested data source"
            if key == "data" and top and isinstance(value, dict):
                reason = _unsafe_spec({k: v for k, v in value.items() if k != "values"}, top=False)
            else:
                reason = _unsafe_spec(value, top=False)
            if reason:
                return reason
    elif isinstance(node, list):
        for item in node:
            reason = _unsafe_spec(item, top=False)
            if reason:
                return reason
    return ""


def _strip_risky(node: Any) -> Any:
    """Copy of the spec without font properties (a '<' in one panics vl-convert's text
    parser, possibly via an expression over warehouse values) and href channels, which
    vl-convert cannot render."""
    if isinstance(node, dict):
        return {
            k: _strip_risky(v)
            for k, v in node.items()
            if not k.lower().endswith("font") and k != "href"
        }
    if isinstance(node, list):
        return [_strip_risky(v) for v in node]
    return node


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _clean(el: ET.Element) -> list[ET.Element]:
    """The element sanitised, or its children when it is only a wrapper, or nothing."""
    name = _local(el.tag)
    kids: list[ET.Element] = []
    for child in list(el):
        kids.extend(_clean(child))
    if name in _UNWRAP_TAGS:
        return kids
    if name not in _ALLOWED_TAGS:
        return []
    for attr in list(el.attrib):
        local = _local(attr)
        value = el.attrib[attr]
        if (
            local.lower().startswith("on")
            or local == "href"
            or (_UNSAFE_VALUE.search(value) is not None)
        ):
            del el.attrib[attr]
    el[:] = kids
    return [el]


def sanitize_svg(svg: str) -> str:
    """Keep drawing elements only; drop scripts, links, images, event handlers, remote urls."""
    head = svg[:2000].lower()
    if "<!doctype" in head or "<!entity" in svg.lower():
        raise ChartRenderError("unexpected DOCTYPE in rendered chart")
    try:
        root = ET.fromstring(svg)  # noqa: S314
    except ET.ParseError as exc:
        raise ChartRenderError(f"rendered chart is not valid SVG: {exc}") from exc
    cleaned = _clean(root)
    if len(cleaned) != 1 or _local(cleaned[0].tag) != "svg":
        raise ChartRenderError("rendered chart has no svg root")
    return ET.tostring(cleaned[0], encoding="unicode")


class _Worker:
    """One long-lived renderer child process (vl-convert's runtime takes seconds to start),
    restarted whenever it dies or times out. A Rust panic, hang or memory blow-up in the
    renderer kills only the child, never the API worker. Requests are serialised."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None

    def _spawn(self) -> subprocess.Popen[bytes]:
        proc = subprocess.Popen(
            [sys.executable, "-m", "analyst.reports._render_child"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self._proc = proc
        return proc

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.kill()
        if proc is not None:
            proc.wait()

    def render(self, request: dict[str, Any]) -> str:
        payload = json.dumps({**request, "max_bytes": _MAX_SVG_BYTES}, default=str)
        line = payload.encode() + NEWLINE
        with self._lock:
            proc = self._proc if self._proc and self._proc.poll() is None else self._spawn()
            assert proc.stdin is not None
            assert proc.stdout is not None
            timer = threading.Timer(_RENDER_TIMEOUT_S, proc.kill)
            timer.start()
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
                reply = proc.stdout.readline()
            except OSError:
                reply = b""
            finally:
                timer.cancel()
            if not reply:
                timed_out = proc.poll() is not None and not timer.finished.is_set()
                self.stop()
                _log.warning("chart renderer died or timed out (timeout=%s)", timed_out)
                raise ChartRenderError("the chart renderer failed on this spec")
        data = json.loads(reply)
        if "error" in data:
            _log.warning("chart render error: %s", str(data["error"])[:500])
            raise ChartRenderError(data.get("reason", "the chart renderer failed on this spec"))
        return str(data["svg"])


_worker = _Worker()
atexit.register(_worker.stop)


def _render_in_child(spec: dict[str, Any]) -> str:
    return _worker.render({"spec": spec, "version": VEGA_LITE_VERSION, "config": _CHART_CONFIG})


def render_chart_svg(chart: ChartArtifact) -> str:
    """Sanitised inline SVG for a chart. Blocking: call from a thread."""
    reason = _unsafe_spec(chart.spec)
    if reason:
        raise ChartRenderError(reason)
    return sanitize_svg(_render_in_child(_strip_risky(chart.spec)))


# -- data behind a chart ----------------


def _encoded_fields(node: Any, out: list[str]) -> None:
    if isinstance(node, dict):
        enc = node.get("encoding")
        if isinstance(enc, dict):
            for d in enc.values():
                for item in d if isinstance(d, list) else [d]:
                    field = item.get("field") if isinstance(item, dict) else None
                    if isinstance(field, str) and field not in out:
                        out.append(field)
        for value in node.values():
            _encoded_fields(value, out)
    elif isinstance(node, list):
        for value in node:
            _encoded_fields(value, out)


def chart_table(chart: ChartArtifact) -> tuple[list[str], list[list[Any]], int]:
    """(columns, rows, total_rows) of the data a chart plots: encoded fields only, first
    rows only."""
    data = chart.spec.get("data")
    values: list[dict[str, Any]] = (
        [v for v in data.get("values", []) if isinstance(v, dict)] if isinstance(data, dict) else []
    )
    if not values:
        return [], [], 0
    wanted: list[str] = []
    _encoded_fields(chart.spec, wanted)
    columns = [c for c in wanted if c in values[0]] or list(values[0])
    rows = [[v.get(c) for c in columns] for v in values[:_MAX_TABLE_ROWS]]
    return columns, rows, len(values)
