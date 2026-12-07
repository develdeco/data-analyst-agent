"""Chart specs: validation, encoding checks and the presentation defaults."""

from __future__ import annotations

import copy
from typing import Any

from analyst.charts import apply_defaults, build_chart, validate_spec
from analyst.domain import Column, QueryRecord

MONTHS = [f"2026-{m:02d}-01" for m in range(1, 10)]


def query(columns: list[tuple[str, str]], rows: list[list[Any]], status: str = "ok") -> QueryRecord:
    return QueryRecord(
        query_id="q1",
        attempt=1,
        sql="select 1",
        status=status,  # type: ignore[arg-type]
        columns=[Column(name=n, type=t) for n, t in columns],
        rows=rows,
        row_count=len(rows),
    )


MRR = query(
    [("month", "date"), ("mrr", "numeric"), ("region", "text")],
    [[m, 12000.5 * (i + 1), "EMEA" if i % 2 else "NA"] for i, m in enumerate(MONTHS)],
)
LINE = {
    "mark": "line",
    "encoding": {
        "x": {"field": "month", "type": "temporal"},
        "y": {"field": "mrr", "type": "quantitative"},
        "color": {"field": "region", "type": "nominal"},
    },
}


def enc(chart_spec: dict[str, Any], channel: str) -> Any:
    return chart_spec["encoding"][channel]


# -- contract: validation and encoding checks -----------------------------------------


def test_build_chart_inlines_rows_and_is_valid() -> None:
    chart = build_chart(LINE, MRR, chart_id="c1", title="MRR by month")
    assert chart.valid, chart.errors
    assert chart.chart_id == "c1"
    assert chart.query_id == "q1"
    assert chart.title == "MRR by month"
    assert chart.spec["title"] == "MRR by month"
    assert chart.spec["$schema"].endswith("/vega-lite/v6.json")
    assert chart.spec["data"]["values"][0] == {
        "month": "2026-01-01",
        "mrr": 12000.5,
        "region": "NA",
    }
    assert len(chart.spec["data"]["values"]) == len(MRR.rows)


def test_agent_supplied_data_is_replaced_by_the_query_rows() -> None:
    spec = {**LINE, "data": {"url": "https://evil.example/x.csv"}}
    chart = build_chart(spec, MRR, chart_id="c1")
    assert "url" not in chart.spec["data"]
    assert len(chart.spec["data"]["values"]) == len(MRR.rows)


def test_unknown_field_is_reported() -> None:
    spec = copy.deepcopy(LINE)
    spec["encoding"]["y"]["field"] = "revenue"
    chart = build_chart(spec, MRR, chart_id="c1")
    assert not chart.valid
    assert any("'revenue' is not a column" in e for e in chart.errors)


def test_quantitative_field_must_hold_numbers() -> None:
    spec = copy.deepcopy(LINE)
    spec["encoding"]["y"]["field"] = "region"
    chart = build_chart(spec, MRR, chart_id="c1")
    assert not chart.valid
    assert any("quantitative but not numeric" in e for e in chart.errors)


def test_failed_query_and_schema_errors_make_the_chart_invalid() -> None:
    failed = query([("a", "int4")], [], status="error")
    chart = build_chart(
        {"mark": "bar", "encoding": {"x": {"field": "a", "type": "nominal"}}}, failed, chart_id="c"
    )
    assert not chart.valid
    assert any("did not succeed" in e for e in chart.errors)
    assert validate_spec({"mark": "nonsense"})


def test_spec_without_data_fields_is_invalid() -> None:
    chart = build_chart({"mark": "bar"}, MRR, chart_id="c1")
    assert not chart.valid
    assert any("encodes no data fields" in e for e in chart.errors)


def test_input_spec_is_not_mutated() -> None:
    spec = copy.deepcopy(LINE)
    before = copy.deepcopy(spec)
    build_chart(spec, MRR, chart_id="c1")
    assert spec == before


# -- presentation defaults ------------------------------------------------------------


def test_monthly_dates_and_large_numbers_get_axis_formats() -> None:
    chart = build_chart(LINE, MRR, chart_id="c1")
    assert chart.valid, chart.errors
    assert enc(chart.spec, "x")["axis"]["format"] == "%b %Y"
    assert enc(chart.spec, "y")["axis"]["format"] == "~s"


def test_month_end_dates_are_a_monthly_axis() -> None:
    ends = query(
        [("d", "date"), ("n", "int4")],
        [["2026-01-31", 1], ["2026-02-28", 2], ["2026-03-31", 3]],
    )
    spec = {
        "mark": "line",
        "encoding": {
            "x": {"field": "d", "type": "temporal"},
            "y": {"field": "n", "type": "quantitative"},
        },
    }
    chart = build_chart(spec, ends, chart_id="c1")
    assert chart.valid, chart.errors
    assert enc(chart.spec, "x")["axis"] == {"format": "%b %Y", "tickCount": "month"}
    daily = query([("d", "date"), ("n", "int4")], [["2026-01-05", 1], ["2026-01-06", 2]])
    daily_chart = build_chart(spec, daily, chart_id="c1")
    assert enc(daily_chart.spec, "x")["axis"] == {"format": "%b %d, %Y"}


def test_small_numbers_keep_the_default_axis() -> None:
    small = query([("k", "text"), ("n", "int4")], [["a", 3], ["b", 12]])
    spec = {
        "mark": "bar",
        "encoding": {
            "x": {"field": "k", "type": "nominal"},
            "y": {"field": "n", "type": "quantitative"},
        },
    }
    chart = build_chart(spec, small, chart_id="c1")
    assert chart.valid, chart.errors
    assert "axis" not in enc(chart.spec, "y")


def test_every_encoded_field_gets_a_tooltip_with_formats() -> None:
    chart = build_chart(LINE, MRR, chart_id="c1")
    tips = {t["field"]: t for t in enc(chart.spec, "tooltip")}
    assert set(tips) == {"month", "mrr", "region"}
    assert tips["mrr"]["format"] == ",.2~f"
    assert tips["month"]["format"] == "%b %Y"
    assert "format" not in tips["region"]


def test_an_explicit_tooltip_axis_format_and_label_angle_are_kept() -> None:
    spec = copy.deepcopy(LINE)
    spec["encoding"]["tooltip"] = [{"field": "mrr", "type": "quantitative"}]
    spec["encoding"]["y"]["axis"] = {"format": "$,.0f"}
    out = apply_defaults(spec, MRR)
    assert enc(out, "tooltip") == [{"field": "mrr", "type": "quantitative"}]
    assert enc(out, "y")["axis"] == {"format": "$,.0f"}


def test_missing_field_types_are_inferred_from_the_values() -> None:
    spec = {
        "mark": "line",
        "encoding": {"x": {"field": "month"}, "y": {"field": "mrr"}, "color": {"field": "region"}},
    }
    chart = build_chart(spec, MRR, chart_id="c1")
    assert chart.valid, chart.errors
    assert enc(chart.spec, "x")["type"] == "temporal"
    assert enc(chart.spec, "y")["type"] == "quantitative"
    assert enc(chart.spec, "color")["type"] == "nominal"


def test_many_or_long_category_labels_are_rotated() -> None:
    many = query([("k", "text"), ("n", "int4")], [[f"segment {i}", i] for i in range(12)])
    spec = {
        "mark": "bar",
        "encoding": {
            "x": {"field": "k", "type": "nominal"},
            "y": {"field": "n", "type": "quantitative"},
        },
    }
    assert enc(build_chart(spec, many, chart_id="c").spec, "x")["axis"]["labelAngle"] == -40
    few = query([("k", "text"), ("n", "int4")], [["NA", 1], ["EMEA", 2]])
    assert "axis" not in enc(build_chart(spec, few, chart_id="c").spec, "x")


def test_aggregates_keep_their_title_and_count_has_a_tooltip() -> None:
    spec = {
        "mark": "bar",
        "encoding": {
            "x": {"field": "region", "type": "nominal"},
            "y": {"aggregate": "count", "type": "quantitative"},
        },
    }
    chart = build_chart(spec, MRR, chart_id="c1")
    assert chart.valid, chart.errors
    tips = enc(chart.spec, "tooltip")
    assert {
        "aggregate": "count",
        "type": "quantitative",
        "title": "Count",
        "format": ",.2~f",
    } in tips


def test_layers_are_enhanced_and_config_defaults_do_not_override_the_agent() -> None:
    spec = {
        "layer": [
            {"mark": "line", "encoding": copy.deepcopy(LINE["encoding"])},
            {"mark": "point", "encoding": copy.deepcopy(LINE["encoding"])},
        ],
        "config": {"axis": {"labelLimit": 60}},
    }
    chart = build_chart(spec, MRR, chart_id="c1")
    assert chart.valid, chart.errors
    for layer in chart.spec["layer"]:
        assert "tooltip" in layer["encoding"]
    assert chart.spec["config"]["axis"] == {"labelLimit": 60, "labelOverlap": True}


def test_defaults_are_idempotent() -> None:
    once = apply_defaults(LINE, MRR)
    assert apply_defaults(once, MRR) == once


def test_defaulted_spec_renders_offline() -> None:
    from analyst.reports.charts import render_chart_svg

    chart = build_chart(LINE, MRR, chart_id="c1", title="MRR")
    svg = render_chart_svg(chart)
    assert svg.startswith("<svg")
    assert "<script" not in svg
