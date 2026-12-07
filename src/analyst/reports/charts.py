"""Charts inside exported documents.

The HTML export inlines each chart as an SVG rendered offline by vl-convert (Vega-Lite
v6), so the file works without network or JavaScript. Specs are written by a model and the
rows come from the warehouse, so the SVG is sanitised before it is embedded and a spec
that points at external data is never rendered. The Markdown export cannot embed images
portably; it carries each chart as a title plus the data table behind it
(see ADR 0045).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

import vl_convert as vlc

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


def _has_external_data(node: Any) -> bool:
    if isinstance(node, dict):
        return "url" in node or any(_has_external_data(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_external_data(v) for v in node)
    return False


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


def render_chart_svg(chart: ChartArtifact) -> str:
    """Sanitised inline SVG for a chart. Blocking (JS runtime): call from a thread."""
    if _has_external_data(chart.spec):
        raise ChartRenderError("the chart spec references external data")
    try:
        svg = vlc.vegalite_to_svg(
            chart.spec, vl_version=VEGA_LITE_VERSION, config=_CHART_CONFIG, allowed_base_urls=[]
        )
    except Exception as exc:  # vl-convert raises ValueError with the JS error text
        raise ChartRenderError(f"vl-convert failed: {str(exc)[:300]}") from exc
    return sanitize_svg(svg)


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
