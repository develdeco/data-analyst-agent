"""Chart scoring: every chart of a run is re-checked independently of the flag the agent's
chart builder set: Vega-Lite v6 schema validity, encoded fields exist in the referenced
query, quantitative fields are numeric, temporal fields are date-like."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable

from analyst.charts.vegalite import _encoded_fields, check_encodings, validate_spec
from analyst.domain import ChartArtifact, QueryRecord
from analyst.evals.models import ChartScore

_DATE_LIKE = re.compile(r"^\d{4}(-\d{2}(-\d{2}([T ].*)?)?)?$")


def _is_date_like(v: object) -> bool:
    if isinstance(v, (dt.date, dt.datetime)):
        return True
    if isinstance(v, str):
        return bool(_DATE_LIKE.match(v.strip()))
    return False


def check_temporal(spec: dict, query: QueryRecord) -> list[str]:  # type: ignore[type-arg]
    names = [c.name for c in query.columns]
    errors: list[str] = []
    for channel, d in _encoded_fields(spec):
        if d.get("type") != "temporal" or d["field"] not in names:
            continue
        idx = names.index(d["field"])
        values = [row[idx] for row in query.rows if row[idx] is not None]
        if values and not all(_is_date_like(v) for v in values):
            errors.append(f"encoding.{channel}.field '{d['field']}' is temporal but not date-like")
    return errors


def chart_errors(chart: ChartArtifact, queries: Iterable[QueryRecord]) -> list[str]:
    query = next((q for q in queries if q.query_id == chart.query_id), None)
    errors = validate_spec(chart.spec)
    if query is None:
        return [*errors, f"chart references unknown query {chart.query_id}"]
    if query.status != "ok":
        errors.append(f"query {query.query_id} did not succeed")
    return [*errors, *check_encodings(chart.spec, query), *check_temporal(chart.spec, query)]


def score_charts(charts: list[ChartArtifact], queries: list[QueryRecord]) -> ChartScore:
    score = ChartScore(charts=len(charts))
    for chart in charts:
        errors = chart_errors(chart, queries)
        if errors:
            score.errors += [f"{chart.chart_id}: {e}" for e in errors]
        else:
            score.valid += 1
    return score
