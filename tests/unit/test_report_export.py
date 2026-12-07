"""Report exports: Markdown, self-contained HTML, chart rendering and sanitising."""

from __future__ import annotations

import contextlib
import re
from typing import Any

import pytest

from analyst.domain import ChartArtifact, QueryRecord
from analyst.reports import ReportDocument, SectionDoc, render_html, render_markdown
from analyst.reports.charts import (
    ChartRenderError,
    chart_table,
    render_chart_svg,
    sanitize_svg,
)
from analyst.reports.export import demote_headings

SCHEMA = "https://vega.github.io/schema/vega-lite/v6.json"


def chart(
    chart_id: str = "s1_c1",
    *,
    title: str = "Accounts by region",
    values: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
) -> ChartArtifact:
    values = values or [{"region": "NA", "n": 10}, {"region": "EMEA", "n": 20}]
    spec: dict[str, Any] = {
        "$schema": SCHEMA,
        "title": title,
        "data": {"values": values},
        "mark": "bar",
        "encoding": {
            "x": {"field": "region", "type": "nominal"},
            "y": {"field": "n", "type": "quantitative"},
        },
        **(extra or {}),
    }
    return ChartArtifact(chart_id=chart_id, query_id="s1_q1", title=title, spec=spec)


def query(sql: str = "SELECT 1 AS n", purpose: str = "count") -> QueryRecord:
    return QueryRecord(
        query_id="s1_q1", attempt=1, purpose=purpose, sql=sql, status="ok", row_count=2
    )


def document(**over: Any) -> ReportDocument:
    base: dict[str, Any] = {
        "title": "Review",
        "brief": "Review the business",
        "summary_markdown": "- EMEA has 20 accounts.",
        "sections": [
            SectionDoc("Customers", "EMEA has 20 accounts.", "answered", ["s1_c1"], ["s1_q1"]),
            SectionDoc("Support", "_This section could not be completed._", "error"),
        ],
        "charts": [chart()],
        "queries": [query()],
        "role": "finance",
        "data_through": "2026-11-30",
        "notes": ["Sections not completed: Support (failed)."],
    }
    return ReportDocument(**{**base, **over})


# -- charts ------------------------------------------------------------------------------


def test_vega_lite_v6_chart_renders_offline_to_svg() -> None:
    svg = render_chart_svg(chart())
    assert svg.startswith("<svg")
    assert "Accounts by region" in svg
    assert "http://" not in svg.replace("http://www.w3.org/", "")


def test_chart_with_external_data_is_refused() -> None:
    bad = chart(extra={"data": {"url": "http://127.0.0.1:9/x.csv"}})
    with pytest.raises(ChartRenderError, match="external data"):
        render_chart_svg(bad)
    layered = chart(extra={"layer": [{"data": {"url": "file:///etc/passwd"}, "mark": "point"}]})
    with pytest.raises(ChartRenderError):
        render_chart_svg(layered)


def test_chart_table_uses_encoded_fields_and_limits_rows() -> None:
    values = [{"region": f"r{i}", "n": i, "secret": "x"} for i in range(30)]
    columns, rows, total = chart_table(chart(values=values))
    assert columns == ["region", "n"]
    assert total == 30
    assert len(rows) == 20


def test_sanitize_svg_drops_active_content() -> None:
    dirty = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        'onload="alert(1)" width="10" height="10">'
        "<script>alert(1)</script>"
        "<foreignObject><div>hi</div></foreignObject>"
        '<image xlink:href="http://evil/x.png"/>'
        '<a xlink:href="javascript:alert(1)"><rect width="5" height="5" onclick="x()" '
        'fill="url(#g)" style="background:url(http://evil/)"/></a>'
        "<text>&lt;img src=x onerror=alert(1)&gt;</text>"
        "</svg>"
    )
    clean = sanitize_svg(dirty)
    assert "<script" not in clean
    assert "foreignObject" not in clean
    assert "<image" not in clean
    assert "onload" not in clean
    assert "onclick" not in clean
    assert "javascript:" not in clean
    assert "http://evil" not in clean
    assert "<rect" in clean
    assert 'fill="url(#g)"' in clean
    assert "&lt;img src=x" in clean  # text stays text


def test_sanitize_svg_refuses_doctype_and_garbage() -> None:
    with pytest.raises(ChartRenderError):
        sanitize_svg('<!DOCTYPE svg [<!ENTITY a "b">]><svg xmlns="http://www.w3.org/2000/svg"/>')
    with pytest.raises(ChartRenderError):
        sanitize_svg("<svg")
    with pytest.raises(ChartRenderError):
        sanitize_svg("<html xmlns='http://www.w3.org/1999/xhtml'/>")


def test_hostile_chart_title_and_values_are_inert_in_the_svg() -> None:
    hostile = chart(
        title="<script>alert(1)</script>",
        values=[{"region": "<img src=x onerror=alert(2)>", "n": 3}],
    )
    svg = render_chart_svg(hostile)
    assert "<script" not in svg
    assert "<img" not in svg


# -- Markdown ------------------------------------------------------------------------------


def test_markdown_has_summary_sections_chart_table_and_sql_appendix() -> None:
    md = render_markdown(document())
    assert md.startswith("# Review\n")
    assert "> Review the business" in md
    assert md.index("## Executive summary") < md.index("## Customers") < md.index("## Support")
    assert "**Chart: Accounts by region** (data from `s1_q1`)" in md
    assert "| region | n |" in md
    assert "| EMEA | 20 |" in md
    assert "_Sections not completed: Support (failed)._" in md
    assert "## Appendix: queries" in md
    assert "### s1_q1 - count" in md
    assert "```sql\nSELECT 1 AS n\n```" in md


def test_markdown_demotes_model_headings_and_keeps_code_fences() -> None:
    src = "# Big\n## Mid\ntext\n```\n# not a heading\n```\n###### deep"
    out = demote_headings(src)
    assert out.splitlines()[0] == "### Big"
    assert "#### Mid" in out
    assert "```\n# not a heading\n```" in out
    assert "###### deep" in out  # capped at level 6


def test_markdown_neutralizes_raw_html_outside_code() -> None:
    body = "x <script>alert(1)</script> and `<b>` kept\n```\n<div>code</div>\n```"
    md = render_markdown(document(sections=[SectionDoc("A", body)], charts=[], queries=[]))
    assert "x &lt;script>alert(1)&lt;/script> and `<b>` kept" in md
    assert "```\n<div>code</div>\n```" in md


def test_markdown_escapes_cells_and_sql_fences() -> None:
    values = [{"region": "a|b\nc <i>x</i>", "n": 1}]
    sql = "SELECT '```' AS fence"
    md = render_markdown(document(charts=[chart(values=values)], queries=[query(sql=sql)]))
    assert "a\\|b c &lt;i>x&lt;/i>" in md or "a\\|b c &lt;i&gt;" in md or "&lt;i" in md
    assert "````sql\nSELECT '```' AS fence\n````" in md


# -- HTML ------------------------------------------------------------------------------------


def test_html_is_self_contained_and_complete() -> None:
    html = render_html(document())
    assert html.startswith("<!doctype html>")
    for title in ("Review", "Executive summary", "Customers", "Support"):
        assert title in html
    assert "<svg" in html
    assert 'role="img"' in html
    assert "SELECT 1 AS n" in html
    assert "@media print" in html
    assert "Content-Security-Policy" in html
    assert "default-src 'none'" in html
    # nothing is fetched: no external resource attributes anywhere
    assert not re.search(r'(?:src|href)="https?://', html)
    assert "<script" not in html
    assert "<link" not in html


def test_html_escapes_everything_model_written() -> None:
    evil = "<script>alert(1)</script><img src=x onerror=alert(2)>"
    doc = document(
        title=evil,
        brief=evil,
        summary_markdown=evil + "\n\n[x](javascript:alert(3)) ![i](http://evil/p.png)",
        sections=[
            SectionDoc(
                evil,
                evil + "\n\n| a |\n|---|\n| <b>x</b> |\n\n[ok](https://example.com/a)",
                "answered",
                ["s1_c1"],
                ["s1_q1"],
            )
        ],
        charts=[chart(title=evil, values=[{"region": evil, "n": 1}])],
        queries=[query(sql=f"SELECT '{evil}'", purpose=evil)],
        notes=[evil],
        role=evil,
    )
    html = render_html(doc)
    assert "<script" not in html.lower()
    assert "<img" not in html
    assert "onerror=alert" in html  # present only as escaped text
    assert "&lt;script&gt;" in html
    assert 'href="javascript' not in html
    assert 'src="http://evil' not in html
    assert 'href="https://example.com/a" rel="noopener noreferrer nofollow"' in html
    assert "<b>x</b>" not in html  # raw html in a table cell is escaped


def test_html_falls_back_to_the_data_table_when_a_chart_cannot_render() -> None:
    bad = chart(extra={"mark": {"type": "bar", "href": "javascript:alert(1)"}})
    broken = bad.model_copy(update={"spec": {**bad.spec, "data": {"url": "http://x/y.csv"}}})
    html = render_html(document(charts=[broken]))
    assert "could not be drawn" in html
    assert "<svg" not in html


def test_html_without_queries_or_charts_still_renders() -> None:
    html = render_html(document(sections=[SectionDoc("A", "text")], charts=[], queries=[]))
    assert "No queries were used." in html
    assert "<figure" not in html


def _spec_with(**extra: Any) -> ChartArtifact:
    return chart(extra=extra)


@pytest.mark.parametrize(
    "extra",
    [
        {
            "layer": [
                {"data": {"sequence": {"start": 0, "stop": 100000, "as": "n"}}, "mark": "point"}
            ]
        },
        {"layer": [{"data": {"values": [{"n": 1}]}, "mark": "point"}]},
        {"transform": [{"lookup": "n", "from": {"data": {"sphere": True}, "key": "n"}}]},
    ],
)
def test_nested_or_generated_data_is_never_rendered(extra: dict[str, Any]) -> None:
    with pytest.raises(ChartRenderError):
        render_chart_svg(_spec_with(**extra))


def test_a_column_named_url_still_renders() -> None:
    values = [{"region": "NA", "n": 1, "url": "x.example"}, {"region": "EMEA", "n": 2, "url": "y"}]
    assert render_chart_svg(chart(values=values)).startswith("<svg")


@pytest.mark.parametrize(
    "extra",
    [
        {"config": {"font": 'x"><b'}},
        {"config": {"font": "Ar<ial"}},
        {
            "encoding": {
                "x": {
                    "field": "region",
                    "type": "nominal",
                    "axis": {"labelFont": {"expr": "datum.label"}},
                },
                "y": {"field": "n", "type": "quantitative"},
            },
            "data": {"values": [{"region": "EMEA <Partner>", "n": 1}]},
        },
    ],
)
def test_font_values_cannot_crash_the_renderer(extra: dict[str, Any]) -> None:
    # vl-convert aborts the whole process on a '<' in a font; the render runs in a child
    # process, so this test surviving is the regression check.
    with contextlib.suppress(ChartRenderError):
        render_chart_svg(_spec_with(**extra))


def test_renderer_crash_falls_back_to_the_data_table(monkeypatch: pytest.MonkeyPatch) -> None:
    import analyst.reports.charts as charts_mod

    monkeypatch.setattr(charts_mod, "_RENDER_TIMEOUT_S", 0.001)
    html_doc = render_html(document(sections=[SectionDoc("S", "x", "answered", ["s1_c1"])]))
    assert "could not be drawn" in html_doc
    assert "<td>EMEA</td>" in html_doc
    assert "Traceback" not in html_doc
    assert "vl-convert failed" not in html_doc


def test_oversized_svg_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    import analyst.reports.charts as charts_mod

    monkeypatch.setattr(charts_mod, "_MAX_SVG_BYTES", 100)
    with pytest.raises(ChartRenderError, match="too large"):
        render_chart_svg(chart())


def test_href_channel_is_dropped_so_the_chart_still_draws() -> None:
    enc = {
        "x": {"field": "region", "type": "nominal"},
        "y": {"field": "n", "type": "quantitative"},
        "href": {"field": "region", "type": "nominal"},
    }
    assert render_chart_svg(chart(extra={"encoding": enc})).startswith("<svg")


def test_markdown_export_neutralizes_brief_html_and_js_links() -> None:
    doc = document(
        brief="<img src=x onerror=alert('brief')>",
        sections=[
            SectionDoc(
                title="S",
                markdown="[a](javascript:alert(1)) [b](JAVASCRIPT:alert(1)) "
                "[c](&#106;avascript:alert(1)) [ok](https://example.com)\n\n[r]: javascript:alert(2)",
                status="answered",
            )
        ],
    )
    md = render_markdown(doc)
    assert "<img" not in md
    assert "javascript:" not in md.lower()
    assert "avascript:" not in md.lower()
    assert "(https://example.com)" in md


def test_markdown_table_cells_escape_link_brackets() -> None:
    values = [{"region": "[x](javascript:alert(1))", "n": 1}]
    md = render_markdown(
        document(
            sections=[SectionDoc("S", "x", "answered", ["s1_c1"])],
            charts=[chart(values=values)],
        )
    )
    assert "\\[x\\](javascript" in md


def test_a_renderer_process_crash_is_contained_and_the_worker_recovers() -> None:
    from analyst.reports.charts import _render_in_child

    crashing = {**chart().spec, "config": {"font": "Ar<ial"}}  # panics vl-convert in-process
    with pytest.raises(ChartRenderError):
        _render_in_child(crashing)
    assert render_chart_svg(chart()).startswith("<svg")  # a fresh worker serves the next one
