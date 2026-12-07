"""The semantic layer is verifiably correct: every template renders and parses, and every
table and column it mentions exists in the layer and in the analytics views."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError
from sqlglot.optimizer.qualify import qualify

from analyst.config import REPO_ROOT
from analyst.semantic import SemanticLayer, load_semantic_layer
from analyst.semantic.templates import SAMPLE_PARAMS, placeholders, render_template

VIEWS_SQL = REPO_ROOT / "src" / "analyst" / "warehouse" / "sql" / "030_views.sql"


@pytest.fixture(scope="module")
def layer() -> SemanticLayer:
    return load_semantic_layer(REPO_ROOT / "semantic" / "semantic_layer.yaml")


def view_columns() -> dict[str, list[str]]:
    """Columns exposed by each agent-facing view in 030_views.sql, by schema-qualified name."""
    out: dict[str, list[str]] = {}
    for statement in VIEWS_SQL.read_text(encoding="utf-8").split(";"):
        if "CREATE VIEW" not in statement:
            continue
        tree = sqlglot.parse_one(statement.strip(), dialect="postgres")
        assert isinstance(tree, exp.Create)
        table = tree.this
        assert isinstance(table, exp.Table)
        select = tree.expression
        assert isinstance(select, exp.Select)
        out[f"{table.db}.{table.name}".lower()] = [str(n) for n in select.named_selects]
    return out


def layer_schema(layer: SemanticLayer) -> dict[str, object]:
    schema: dict[str, dict[str, dict[str, str]]] = {}
    for t in layer.tables:
        db, name = t.name.split(".", 1)
        schema.setdefault(db, {})[name] = {c.name: c.type for c in t.columns}
    return {db: tables for db, tables in schema.items()}


def all_sql(layer: SemanticLayer) -> list[tuple[str, str]]:
    """(label, rendered SQL) for every metric template, series template and verified query."""
    out: list[tuple[str, str]] = []
    for m in layer.metrics:
        out.append((f"metric {m.name}", render_template(m.sql)))
        if m.series_sql:
            out.append((f"metric {m.name} series", render_template(m.series_sql)))
    for i, v in enumerate(layer.verified_queries):
        out.append((f"verified query {i}: {v.question}", v.sql))
    return out


def test_layer_tables_match_views_exactly(layer: SemanticLayer) -> None:
    views = view_columns()
    assert {t.name for t in layer.tables} == set(views)
    for t in layer.tables:
        assert [c.name for c in t.columns] == views[t.name], t.name


def test_table_and_column_names_are_unique(layer: SemanticLayer) -> None:
    names = [t.name for t in layer.tables]
    assert len(names) == len(set(names))
    for t in layer.tables:
        cols = [c.name for c in t.columns]
        assert len(cols) == len(set(cols)), t.name
        assert set(t.primary_key) <= set(cols), t.name


def test_metric_and_dimension_names_are_unique(layer: SemanticLayer) -> None:
    for names in ([m.name for m in layer.metrics], [d.name for d in layer.dimensions]):
        assert len(names) == len(set(names))


def test_every_placeholder_has_a_sample_value(layer: SemanticLayer) -> None:
    for m in layer.metrics:
        for sql in (m.sql, m.series_sql or ""):
            assert placeholders(sql) <= set(SAMPLE_PARAMS), m.name


def test_rendered_sql_has_no_placeholders_left(layer: SemanticLayer) -> None:
    for label, sql in all_sql(layer):
        assert not re.search(r"\{\w+\}", sql), label


def test_every_template_and_verified_query_parses(layer: SemanticLayer) -> None:
    for label, sql in all_sql(layer):
        trees = sqlglot.parse(sql, dialect="postgres")
        assert len(trees) == 1, label
        assert isinstance(trees[0], exp.Select), label
        assert not list(trees[0].find_all(exp.Command)), label


def test_every_table_and_column_in_sql_exists(layer: SemanticLayer) -> None:
    """sqlglot's qualifier resolves each column against the layer's tables and raises on
    unknown tables or columns."""
    schema = layer_schema(layer)
    for label, sql in all_sql(layer):
        tree = sqlglot.parse_one(sql, dialect="postgres")
        try:
            qualify(tree, schema=schema, dialect="postgres", validate_qualify_columns=True)
        except OptimizeError as exc:
            pytest.fail(f"{label}: {exc}")
        known = {t.name for t in layer.tables}
        ctes = {cte.alias for cte in tree.find_all(exp.CTE)}
        for table in tree.find_all(exp.Table):
            if not isinstance(table.this, exp.Identifier):
                continue  # table function such as generate_series
            if not table.db and table.name in ctes:
                continue
            assert table.db, f"{label}: unqualified table {table.sql()}"
            assert f"{table.db}.{table.name}" in known, f"{label}: {table.sql()}"


def test_metric_dimensions_are_known(layer: SemanticLayer) -> None:
    """A metric's breakdown is a named dimension or a column of a table the metric reads
    (directly or through a declared join)."""
    dim_names = {d.name for d in layer.dimensions}
    joined: dict[str, set[str]] = {}
    for j in layer.joins:
        left, right = j.left.rsplit(".", 1)[0], j.right.rsplit(".", 1)[0]
        joined.setdefault(left, set()).add(right)
        joined.setdefault(right, set()).add(left)
    for m in layer.metrics:
        tables = {
            f"{t.db}.{t.name}"
            for t in sqlglot.parse_one(m.sql, dialect="postgres").find_all(exp.Table)
        }
        reachable = tables.union(*(joined.get(t, set()) for t in tables))
        columns = {c.name for name in reachable if (t := layer.table(name)) for c in t.columns}
        for dim in m.dimensions:
            assert dim in dim_names or dim in columns, f"{m.name}: {dim}"


def test_dimension_expressions_reference_real_columns(layer: SemanticLayer) -> None:
    for d in layer.dimensions:
        expr = d.expr.replace("<date column>", "some_date")
        tree = sqlglot.parse_one(expr, dialect="postgres")
        for col in tree.find_all(exp.Column):
            if not col.table:
                continue
            table = layer.table(f"{col.db}.{col.table}" if col.db else col.table)
            assert table is not None, f"{d.name}: {col.sql()}"
            assert table.column(col.name) is not None, f"{d.name}: {col.sql()}"


def test_joins_reference_real_columns_with_matching_types(layer: SemanticLayer) -> None:
    for j in layer.joins:
        types = []
        for side in (j.left, j.right):
            table_name, column_name = side.rsplit(".", 1)
            table = layer.table(table_name)
            assert table is not None, side
            column = table.column(column_name)
            assert column is not None, side
            types.append(column.type)
        integer_like = {"integer", "smallint"}
        assert types[0] == types[1] or set(types) <= integer_like, (j.left, j.right)


def test_ambiguous_terms_point_at_known_metrics_or_columns(layer: SemanticLayer) -> None:
    for a in layer.ambiguous_terms:
        for cand in a.candidates:
            if layer.metric(cand):
                continue
            table_name, column_name = cand.rsplit(".", 1)
            table = layer.table(table_name)
            assert table is not None, (a.term, cand)
            assert table.column(column_name), (a.term, cand)
        if a.resolution == "default":
            assert a.default in a.candidates, a.term


def test_sensitive_columns_are_the_masked_contact_fields(layer: SemanticLayer) -> None:
    sensitive = {f"{t.name}.{c.name}" for t in layer.tables for c in t.columns if c.sensitive}
    assert sensitive == {
        "analytics.accounts.contact_name",
        "analytics.accounts.contact_email",
        "analytics.accounts.contact_phone",
        "analytics.users.full_name",
        "analytics.users.email",
    }


def test_table_details_exposes_what_the_tool_needs(layer: SemanticLayer) -> None:
    details = layer.table_details("accounts")
    assert details is not None
    assert details["name"] == "analytics.accounts"
    columns = details["columns"]
    assert isinstance(columns, list)
    by_name = {c["name"]: c for c in columns}
    assert by_name["contact_email"]["sensitive"] is True
    assert by_name["segment"]["type"] == "text"
    assert by_name["segment"]["description"]
    assert by_name["segment"]["synonyms"]
    joins = details["joins"]
    assert isinstance(joins, list)
    assert joins
    assert layer.table_details("analytics.nope") is None


def test_layer_file_is_utf8_and_dash_clean() -> None:
    path: Path = REPO_ROOT / "semantic" / "semantic_layer.yaml"
    assert chr(0x2014) not in path.read_text(encoding="utf-8")
