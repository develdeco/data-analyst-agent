"""Turn an agent-written Vega-Lite spec plus a query result into a chart artifact.

The agent writes the spec without data; we inline the rows, validate the spec against
the Vega-Lite JSON schema bundled with altair (v6), and check that every encoded field
exists in the result and that quantitative fields hold numbers.

Before validation the spec gets presentation defaults from the data (`apply_defaults`):
a missing field type, number and date formats on axes, a tooltip over the encoded fields
and label-overlap settings. Anything the agent wrote itself is kept. Sizing and colours
are left to the renderer (the web app sizes charts to their container and themes them;
the HTML export uses the sizes in `reports/charts.py`).

Nothing remote survives: the rows are the only data (`data` is dropped at every level of
the spec, not only the top) and specs that name a url, an `href` channel or an image mark
are rejected, so neither the web app nor an export can be made to fetch a URL.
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


# -- no remote loading ----------------------------------------------------------------


def _strip_data(node: Any) -> None:
    """Drop `data` from every level (layers, concat, facet/repeat specs, lookups)."""
    if isinstance(node, dict):
        node.pop("data", None)
        for child in node.values():
            _strip_data(child)
    elif isinstance(node, list):
        for child in node:
            _strip_data(child)


def _remote_references(node: Any, path: str = "") -> list[str]:
    """Where the spec asks for something to be fetched: url keys, href channels, images."""
    found: list[str] = []
    if isinstance(node, dict):
        mark = node.get("mark")
        if mark == "image" or (isinstance(mark, dict) and mark.get("type") == "image"):
            found.append(f"{path or '(root)'}: image marks load remote files")
        for key, child in node.items():
            here = f"{path}/{key}" if path else str(key)
            if key in ("url", "href"):
                found.append(f"{here}: urls and links are not allowed in a chart spec")
            else:
                found += _remote_references(child, here)
    elif isinstance(node, list):
        for i, child in enumerate(node):
            found += _remote_references(child, f"{path}/{i}")
    return found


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


_AVERAGE_LIKE = ("mean", "average", "median", "min", "max", "q1", "q3")


def _tooltip_number_format(values: list[Any], aggregate: Any) -> str:
    """Two decimals, but ratios keep their significant digits (0.0034 is not 0)."""
    nums = [abs(v) for v in values if _is_number(v)]
    if not nums or (aggregate is not None and aggregate not in _AVERAGE_LIKE) or max(nums) >= 1000:
        return ",.2~f"
    nonzero = [n for n in nums if n]
    return ",.4~r" if nonzero and min(nonzero) < 1 else ",.4~f"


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


def _date_only(values: list[Any]) -> bool:
    dates = _dates(values)
    return bool(dates) and all(not (d.hour or d.minute or d.second) for d in dates)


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
        tip["format"] = _tooltip_number_format(values, tip.get("aggregate"))
    elif tip["type"] == "temporal" and "timeUnit" not in tip:
        if _date_only(values):
            # date-only strings are UTC midnights: read them back in UTC
            tip["timeUnit"] = "utcyearmonth" if _is_monthly(values) else "utcyearmonthdate"
        tip["format"] = _date_format(values)
    return tip


_SI_LABEL_EXPR = "datum.value === 0 ? '0' : replace(datum.label, 'G', 'B')"


def _utc_dates(d: dict[str, Any], axis: dict[str, Any], values: list[Any], *, has_range: bool) -> None:
    """Date-only strings are UTC midnights; draw them in UTC so a month is its own month.

    Monthly series (first or last day of the month) sit on their month's tick via a
    utcyearmonth time unit; other date series use a UTC scale and a date format."""
    scale = d.get("scale")
    if "timeUnit" in d or (isinstance(scale, dict) and "type" in scale):
        return
    if scale is not None and not isinstance(scale, dict):
        return
    if _is_monthly(values) and not has_range:
        d["timeUnit"] = "utcyearmonth"
        return
    d.setdefault("scale", {})["type"] = "utc"
    axis.setdefault("format", _date_format(values))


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
                    # d3 gives every tick the largest tick's prefix ("0M") and SI "G" for billions
                    axis.setdefault("labelExpr", _SI_LABEL_EXPR)
            elif kind == "temporal" and _date_only(values):
                _utc_dates(d, axis, values, has_range=f"{channel}2" in enc)
            elif kind in ("nominal", "ordinal") and channel == "x" and "labelAngle" not in axis:
                labels = {str(v) for v in values}
                longest = max((len(x) for x in labels), default=0)
                if len(labels) > _MANY_CATEGORIES or (len(labels) > 5 and longest > _LONG_LABEL):
                    axis["labelAngle"] = -40
                else:
                    axis["labelAngle"] = 0  # few short labels read flat, not at -90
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
    _strip_data(full)
    remote = _remote_references(full)
    full = apply_defaults(full, query)
    full["$schema"] = VEGA_LITE_SCHEMA_URL
    if title and "title" not in full:
        full["title"] = title
    names = [c.name for c in query.columns]
    full["data"] = {"values": [dict(zip(names, row, strict=True)) for row in query.rows]}
    errors: list[str] = list(remote)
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
