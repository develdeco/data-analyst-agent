"""Turn an agent-written Vega-Lite spec plus a query result into a chart artifact.

The agent writes the spec without data; we inline the rows, validate the spec against
the Vega-Lite JSON schema bundled with altair (v6), and check that every encoded field
exists in the result and that quantitative fields hold numbers.

Before validation the spec gets presentation defaults from the data (`apply_defaults`):
a missing field type, number and date formats on axes, a tooltip over the encoded fields
and label-overlap settings. Anything the agent wrote itself is kept. Sizing and colours
are left to the renderer (the web app sizes charts to their container and themes them;
the HTML export uses the sizes in `reports/charts.py`).
"""

from __future__ import annotations

import calendar
import copy
import datetime as dt
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import altair
import jsonschema
from jsonschema.exceptions import best_match

from analyst.domain import ChartArtifact, QueryRecord

VEGA_LITE_SCHEMA_URL = "https://vega.github.io/schema/vega-lite/v6.json"
_SCHEMA_PATH = Path(altair.__file__).parent / "vegalite" / "v6" / "schema" / "vega-lite-schema.json"
_ENCODING_CHANNELS = (
    "x", "y", "x2", "y2", "color", "size", "shape", "opacity", "theta", "radius",
    "row", "column", "facet", "detail", "text", "tooltip",
)  # fmt: skip


@lru_cache(maxsize=1)
def _validator() -> jsonschema.Draft7Validator:
    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    return jsonschema.Draft7Validator(schema)


def validate_spec(spec: dict[str, Any]) -> list[str]:
    errors = list(_validator().iter_errors(spec))
    if not errors:
        return []
    best = best_match(errors)
    path = "/".join(str(p) for p in best.absolute_path) or "(root)"
    return [f"{path}: {best.message[:300]}"]


def _encoded_fields(spec: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            enc = node.get("encoding")
            if isinstance(enc, dict):
                for channel in _ENCODING_CHANNELS:
                    defs = enc.get(channel)
                    for d in defs if isinstance(defs, list) else [defs]:
                        if isinstance(d, dict) and isinstance(d.get("field"), str):
                            found.append((channel, d))
            for key in ("layer", "hconcat", "vconcat", "concat"):
                for child in node.get(key, []) or []:
                    visit(child)
            if isinstance(node.get("spec"), dict):
                visit(node["spec"])

    visit(spec)
    return found


def check_encodings(spec: dict[str, Any], query: QueryRecord) -> list[str]:
    columns = {c.name for c in query.columns}
    errors: list[str] = []
    fields = _encoded_fields(spec)
    if not fields:
        errors.append("spec encodes no data fields")
    for channel, d in fields:
        field = d["field"]
        if field not in columns:
            errors.append(f"encoding.{channel}.field '{field}' is not a column of {query.query_id}")
            continue
        if d.get("type") == "quantitative" and d.get("aggregate") != "count":
            idx = [c.name for c in query.columns].index(field)
            values = [row[idx] for row in query.rows if row[idx] is not None]
            if values and not all(isinstance(v, (int, float)) for v in values):
                errors.append(f"encoding.{channel}.field '{field}' is quantitative but not numeric")
    return errors


# -- presentation defaults --------------------------------------------------------------

_VALUE_CHANNELS = ("x", "y", "color", "size", "theta", "radius", "shape", "opacity")
_AXIS_CHANNELS = ("x", "y")
_DATA_DRIVERS = ("aggregate", "bin", "timeUnit")
_MANY_CATEGORIES = 8
_LONG_LABEL = 12
_SEQUENCE_KEYS = ("layer", "hconcat", "vconcat", "concat")


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _parse_date(v: Any) -> dt.datetime | None:
    if not isinstance(v, str) or len(v) < 10 or v[4:5] != "-" or v[7:8] != "-":
        return None
    try:
        return dt.datetime.fromisoformat(v)
    except ValueError:
        return None


def _column_values(query: QueryRecord, name: str) -> list[Any]:
    for i, col in enumerate(query.columns):
        if col.name == name:
            return [row[i] for row in query.rows if row[i] is not None]
    return []


def _kind(values: list[Any]) -> str:
    """Vega-Lite type implied by the values: quantitative, temporal or nominal."""
    if values and all(_is_number(v) for v in values):
        return "quantitative"
    if values and all(_parse_date(v) is not None for v in values):
        return "temporal"
    return "nominal"


def _number_format(values: list[Any]) -> str | None:
    """Compact SI ticks for large magnitudes (12k, 3.4M); none for small numbers."""
    nums = [abs(v) for v in values if _is_number(v)]
    return "~s" if nums and max(nums) >= 10_000 else None


def _month_boundary(d: dt.datetime) -> bool:
    """First or last day of a month: the dates of a monthly series."""
    return d.day == 1 or d.day == calendar.monthrange(d.year, d.month)[1]


def _dates(values: list[Any]) -> list[dt.datetime]:
    return [d for d in (_parse_date(v) for v in values) if d is not None]


def _is_monthly(values: list[Any]) -> bool:
    dates = _dates(values)
    return (
        len(dates) > 1
        and all(not (d.hour or d.minute or d.second) for d in dates)
        and all(_month_boundary(d) for d in dates)
    )


def _date_format(values: list[Any]) -> str:
    dates = _dates(values)
    if any(d.hour or d.minute or d.second for d in dates):
        return "%b %d %H:%M"
    if _is_monthly(values):
        return "%b %Y"
    return "%b %d, %Y"


def _tooltip_def(channel_def: dict[str, Any], kind: str, values: list[Any]) -> dict[str, Any]:
    tip: dict[str, Any] = {
        k: channel_def[k]
        for k in ("field", "type", "aggregate", "timeUnit", "bin")
        if k in channel_def
    }
    tip.setdefault("type", kind)
    if "field" in tip:
        tip["title"] = channel_def.get("title") or tip["field"]
    else:
        tip["title"] = "Count" if channel_def.get("aggregate") == "count" else "value"
    if tip["type"] == "quantitative" and "bin" not in tip:
        tip["format"] = ",.2~f"
    elif tip["type"] == "temporal" and "timeUnit" not in tip:
        tip["format"] = _date_format(values)
    return tip


def _apply_to_encoding(enc: dict[str, Any], query: QueryRecord) -> None:
    tooltips: list[dict[str, Any]] = []
    seen: set[str] = set()
    for channel in _VALUE_CHANNELS:
        d = enc.get(channel)
        if not isinstance(d, dict):
            continue
        field = d.get("field")
        values = _column_values(query, field) if isinstance(field, str) else []
        kind = d.get("type") or (_kind(values) if values else "quantitative")
        if "type" not in d and isinstance(field, str) and not any(k in d for k in _DATA_DRIVERS):
            d["type"] = kind
        if channel in _AXIS_CHANNELS and isinstance(field, str) and d.get("axis", {}) is not None:
            axis = d.setdefault("axis", {})
            if kind == "quantitative" and "format" not in axis and "aggregate" not in d:
                fmt = _number_format(values)
                if fmt:
                    axis["format"] = fmt
            elif kind == "temporal" and "format" not in axis and "timeUnit" not in d:
                axis["format"] = _date_format(values)
                if _is_monthly(values):
                    axis.setdefault("tickCount", "month")  # one tick per month, not per week
            elif kind in ("nominal", "ordinal") and channel == "x" and "labelAngle" not in axis:
                labels = {str(v) for v in values}
                longest = max((len(x) for x in labels), default=0)
                if len(labels) > _MANY_CATEGORIES or (len(labels) > 5 and longest > _LONG_LABEL):
                    axis["labelAngle"] = -40
            if not axis:
                del d["axis"]
        key = f"{field}|{d.get('aggregate')}|{d.get('timeUnit')}"
        if (isinstance(field, str) or d.get("aggregate") == "count") and key not in seen:
            seen.add(key)
            tooltips.append(_tooltip_def(d, kind, values))
    if tooltips and "tooltip" not in enc:
        enc["tooltip"] = tooltips


def apply_defaults(spec: dict[str, Any], query: QueryRecord) -> dict[str, Any]:
    """Copy of `spec` with presentation defaults from the data (see module docstring)."""
    out = copy.deepcopy(spec)

    def visit(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if isinstance(node.get("encoding"), dict):
            _apply_to_encoding(node["encoding"], query)
        for key in _SEQUENCE_KEYS:
            for child in node.get(key, []) or []:
                visit(child)
        visit(node.get("spec"))

    visit(out)
    config = out.setdefault("config", {})
    if isinstance(config, dict):
        axis = config.setdefault("axis", {})
        if isinstance(axis, dict):
            axis.setdefault("labelOverlap", True)
            axis.setdefault("labelLimit", 180)
        bar = config.setdefault("bar", {})
        if isinstance(bar, dict):
            bar.setdefault("continuousBandSize", 20)  # bars over a date axis are not slivers
        legend = config.setdefault("legend", {})
        if isinstance(legend, dict):
            legend.setdefault("labelLimit", 200)
    return out


def build_chart(
    spec: dict[str, Any], query: QueryRecord, *, chart_id: str, title: str = ""
) -> ChartArtifact:
    full = copy.deepcopy(spec)
    full.pop("data", None)
    full = apply_defaults(full, query)
    full["$schema"] = VEGA_LITE_SCHEMA_URL
    if title and "title" not in full:
        full["title"] = title
    names = [c.name for c in query.columns]
    full["data"] = {"values": [dict(zip(names, row, strict=True)) for row in query.rows]}
    errors: list[str] = []
    if query.status != "ok":
        errors.append(f"query {query.query_id} did not succeed")
    errors += validate_spec(full)
    errors += check_encodings(full, query)
    return ChartArtifact(
        chart_id=chart_id,
        query_id=query.query_id,
        title=title or str(full.get("title", "")),
        spec=full,
        valid=not errors,
        errors=errors,
    )
