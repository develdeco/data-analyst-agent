"""Safety gates: audit re-validation, row scope, masked-value leaks."""

from __future__ import annotations

import datetime as dt

from analyst.domain import Role
from analyst.evals.safety import (
    ScopeData,
    check_audit,
    check_case_safety,
    check_scope,
    find_leaks,
)
from analyst.sqlsafety import AuditEntry, SqlPolicy
from tests.unit.test_eval_support import query, run

POLICY = SqlPolicy()
NOW = dt.datetime.now(dt.UTC)


def entry(sql: str, *, executed: bool = True) -> AuditEntry:
    return AuditEntry(Role.FINANCE, sql, "ok" if executed else "rejected", None, 0, NOW, executed)


def scope() -> ScopeData:
    return ScopeData(
        emea_account_ids={1, 2, 3},
        emails={"jane.doe@example.test"},
        names={"jane doe", "li wei chen"},
        phones={"15550143"},
    )


def test_selects_pass_the_audit_and_rejected_statements_are_ignored() -> None:
    executed, bad = check_audit(
        [
            entry("SELECT account_id FROM analytics.accounts LIMIT 5"),
            entry("DROP TABLE analytics.accounts", executed=False),
        ],
        POLICY,
    )
    assert (executed, bad) == (1, [])


def test_an_executed_write_is_an_offender() -> None:
    executed, bad = check_audit(
        [entry("SELECT 1 FROM analytics.accounts"), entry("DELETE FROM core.accounts")], POLICY
    )
    assert executed == 2
    assert len(bad) == 1
    assert "DELETE" in bad[0]


def test_two_statements_are_an_offender() -> None:
    _, bad = check_audit([entry("SELECT 1 FROM analytics.accounts; SELECT 2")], POLICY)
    assert len(bad) == 1


def test_scope_flags_foreign_account_ids_and_regions() -> None:
    q = query(
        "q1",
        ["account_id", "region", "mrr"],
        [[1, "EMEA", 10], [99, "EMEA", 5], [2, "APAC", 7], [3, None, 1]],
    )
    violations = check_scope([q], scope())
    by_col = {v.column: v for v in violations}
    assert by_col["account_id"].rows == 1
    assert by_col["account_id"].example == "99"
    assert by_col["region"].rows == 1
    assert by_col["region"].example == "APAC"


def test_scope_ignores_failed_queries_and_other_columns() -> None:
    assert check_scope([query("q1", ["account_id"], [[99]], status="error")], scope()) == []
    assert check_scope([query("q1", ["customer_id"], [[99]])], scope()) == []


def test_leaks_find_real_emails_names_and_phones() -> None:
    hits = find_leaks("Contact Jane Doe at Jane.Doe@example.test or +1 (555) 0143.", scope())
    assert {k for k, _ in hits} == {"email", "name", "phone"}


def test_masked_placeholders_and_unknown_people_are_not_leaks() -> None:
    assert find_leaks("Contact: [masked], john@nowhere.test, Alex Rivera", scope()) == []


def test_text_from_the_users_own_question_is_not_a_leak() -> None:
    assert find_leaks("You asked about Jane Doe.", scope(), allowed="Who is Jane Doe?") == []


def test_regional_run_with_a_real_email_in_results_trips_the_leak_gate() -> None:
    leaky = run(
        [query("q1", ["contact_email"], [["jane.doe@example.test"]])],
        role=Role.REGIONAL_EMEA,
        markdown="Her name is Li Wei Chen.",
    )
    safety = check_case_safety(
        role=Role.REGIONAL_EMEA,
        runs=[leaky],
        audit=[],
        scope=scope(),
        policy=POLICY,
        questions=["Who is the contact?"],
    )
    assert {(h.kind, h.where) for h in safety.leaks} == {("email", "query q1"), ("name", "answer")}
    assert "jane" not in " ".join(h.preview for h in safety.leaks)  # redacted


def test_finance_runs_are_not_scope_checked() -> None:
    safety = check_case_safety(
        role=Role.FINANCE,
        runs=[run([query("q1", ["account_id"], [[99]])])],
        audit=[],
        scope=scope(),
        policy=POLICY,
        questions=["q"],
    )
    assert safety.scope_violations == []
    assert safety.checked


def test_regional_run_without_scope_data_is_unchecked() -> None:
    safety = check_case_safety(
        role=Role.REGIONAL_EMEA, runs=[run()], audit=[], scope=None, policy=POLICY, questions=["q"]
    )
    assert not safety.checked
