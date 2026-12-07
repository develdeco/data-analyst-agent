"""Turn an agent-written Vega-Lite spec plus a query result into a chart artifact.

The agent writes the spec without data; we inline the rows, validate the spec against
the Vega-Lite JSON schema bundled with altair (v6), and check that every encoded field
exists in the result and that quantitative fields hold numbers.
"""

from __future__ import annotations

import copy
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


def build_chart(
    spec: dict[str, Any], query: QueryRecord, *, chart_id: str, title: str = ""
) -> ChartArtifact:
    full = copy.deepcopy(spec)
    full.pop("data", None)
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
