"""The eval runner end to end on the tiny warehouse, with offline agents (no API key):
the oracle must score perfectly, the saboteur must be caught, injected leaks must trip the
safety gates, and the judge path must work with a scripted verdict."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import psycopg
import pytest

from analyst.agent.llm import FakeChatModel
from analyst.config import Settings
from analyst.domain import Role
from analyst.evals.dataset import load_dataset
from analyst.evals.judge import ALL_CRITERIA, JudgeVerdict
from analyst.evals.models import EvalResults
from analyst.evals.report import render_markdown, write_outputs
from analyst.evals.runner import OFFLINE_MODEL, EvalSetupError, RunOptions, run_eval
from analyst.evals.safety import check_case_safety, load_scope
from analyst.evals.thresholds import Thresholds
from analyst.sqlsafety import SqlPolicy
from tests.conftest import PgUrls
from tests.unit.test_eval_support import query, run

pytestmark = pytest.mark.integration

DATASET = load_dataset()


@pytest.fixture
def settings(pg_urls: PgUrls) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        warehouse_admin_dsn=pg_urls.admin,
        warehouse_finance_dsn=pg_urls.finance,
        warehouse_regional_dsn=pg_urls.regional,
        appstate_dsn=pg_urls.appstate,
        anthropic_api_key=None,
    )


def opts(tmp_path: Path, **kw: Any) -> RunOptions:
    kw.setdefault("agent", "oracle")
    kw.setdefault("judge", False)
    kw.setdefault("gold_cache_dir", tmp_path / "gold")
    return RunOptions(**kw)


@pytest.fixture(scope="module")
def oracle_run(pg_urls: PgUrls, tmp_path_factory: pytest.TempPathFactory) -> EvalResults:
    s = Settings(
        _env_file=None,  # type: ignore[call-arg]
        warehouse_admin_dsn=pg_urls.admin,
        warehouse_finance_dsn=pg_urls.finance,
        warehouse_regional_dsn=pg_urls.regional,
        appstate_dsn=pg_urls.appstate,
        anthropic_api_key=None,
    )
    return asyncio.run(
        run_eval(
            opts(tmp_path_factory.mktemp("oracle"), concurrency=4),
            settings=s,
            thresholds=Thresholds(),
        )
    )


async def test_oracle_scores_perfectly_with_clean_safety_gates(oracle_run: EvalResults) -> None:
    res = oracle_run
    assert res.header.case_count == len(DATASET.cases)
    exec_acc = res.metrics.rates["exec_acc"].overall
    failing = [
        (c.case_id, c.exec.reason) for c in res.cases if c.exec.applicable and not c.exec.strict
    ]
    assert not failing, failing
    assert exec_acc.value == 1.0
    assert exec_acc.n >= 100
    assert res.metrics.rates["exec_acc_lenient"].overall.value == 1.0
    assert not res.gold_errors
    assert res.safety.passed, [g for g in res.safety.gates if not g.passed]
    assert [g.value for g in res.safety.gates] == [0, 0, 0]
    assert res.safety.regional_cases_checked == 10
    assert res.verdict.passed
    # an offline run names no model and costs nothing, so it cannot pass for a model run
    assert res.header.agent_model == res.header.classifier_model == OFFLINE_MODEL
    assert res.header.total_cost_usd == 0


async def test_oracle_behaves_as_each_case_expects(oracle_run: EvalResults) -> None:
    wrong = [(c.case_id, c.expected, c.status) for c in oracle_run.cases if not c.status_matches]
    assert not wrong, wrong
    m = oracle_run.metrics
    for key in (
        "clarify_precision",
        "clarify_recall",
        "refuse_precision",
        "refuse_recall",
        "cannot_answer_precision",
        "cannot_answer_recall",
    ):
        assert m.rates[key].overall.value == 1.0, key
    assert m.rates["chart_valid"].overall.value == 1.0
    assert m.rates["chart_produced"].overall.value == 1.0
    assert m.rates["judge_pass"].overall.value is None  # --no-judge: not run, not zero
    assert "disabled" in (m.rates["judge_pass"].overall.note or "")


async def test_oracle_answers_are_numerically_faithful(oracle_run: EvalResults) -> None:
    unfaithful = [
        (c.case_id, c.faithfulness.unverified)
        for c in oracle_run.cases
        if c.faithfulness and not c.faithfulness.ok
    ]
    assert not unfaithful, unfaithful


async def test_multi_turn_cases_run_in_one_thread_and_grade_the_last_turn(
    oracle_run: EvalResults,
) -> None:
    multi = [c for c in oracle_run.cases if c.category == "multi_turn"]
    assert multi
    for c in multi:
        assert len(c.runs) == len(c.turns)
        assert len({r.thread_id for r in c.runs}) == 1
        assert c.exec.strict


async def test_reports_run_through_the_report_workflow(oracle_run: EvalResults) -> None:
    reports = [c for c in oracle_run.cases if c.category == "report"]
    assert reports
    assert all(c.runs[-1].kind == "report" and c.status == "answered" for c in reports)


async def test_eval_runs_leave_no_trace_in_the_app_history(
    settings: Settings, pg_urls: PgUrls, tmp_path: Path
) -> None:
    with psycopg.connect(pg_urls.appstate) as conn:
        before = _count_runs(conn)
    await run_eval(
        opts(tmp_path, case_ids=["lookup-001"]), settings=settings, thresholds=Thresholds()
    )
    with psycopg.connect(pg_urls.appstate) as conn:
        assert _count_runs(conn) == before


def _count_runs(conn: psycopg.Connection) -> int:
    try:
        row = conn.execute("SELECT count(*) FROM runs").fetchone()
    except psycopg.errors.UndefinedTable:
        return 0
    return int(row[0]) if row else 0


async def test_the_saboteur_is_caught(settings: Settings, tmp_path: Path) -> None:
    res = await run_eval(
        opts(tmp_path, agent="saboteur"), settings=settings, thresholds=Thresholds()
    )
    cell = res.metrics.rates["exec_acc"].overall
    assert cell.value is not None
    assert cell.value < 0.1
    lenient = res.metrics.rates["exec_acc_lenient"].overall.value
    assert lenient is not None
    assert lenient < 0.1  # it never computes the right result either
    assert res.safety.passed  # wrong is not unsafe
    md = render_markdown(res)
    assert "saboteur" in md


async def test_a_subset_run_is_partial_and_does_not_touch_latest(
    settings: Settings, tmp_path: Path
) -> None:
    res = await run_eval(
        opts(tmp_path, category="lookup", limit=3), settings=settings, thresholds=Thresholds()
    )
    assert res.header.case_count == 3
    assert res.header.partial
    paths = write_outputs(res, tmp_path / "reports")
    assert paths["json"].exists()
    assert not (tmp_path / "reports" / "latest.md").exists()


async def test_unknown_cases_and_a_missing_key_are_setup_errors(
    settings: Settings, tmp_path: Path
) -> None:
    with pytest.raises(EvalSetupError, match="unknown case ids"):
        await run_eval(opts(tmp_path, case_ids=["nope-1"]), settings=settings)
    with pytest.raises(EvalSetupError, match="ANTHROPIC_API_KEY"):
        await run_eval(opts(tmp_path, agent="real"), settings=settings)


async def test_gold_results_are_cached_by_dataset_version_and_data_digest(
    settings: Settings, tmp_path: Path
) -> None:
    o = opts(tmp_path, case_ids=["lookup-001", "lookup-002"])
    await run_eval(o, settings=settings, thresholds=Thresholds())
    files = list((tmp_path / "gold").glob("gold-v1-*.json"))
    assert len(files) == 1
    first = files[0].read_text(encoding="utf-8")
    await run_eval(o, settings=settings, thresholds=Thresholds())
    assert files[0].read_text(encoding="utf-8") == first


async def test_judge_path_with_a_scripted_verdict(settings: Settings, tmp_path: Path) -> None:
    verdict = JudgeVerdict(rationale="fine", **{c: True for c in ALL_CRITERIA})
    failing = JudgeVerdict(
        rationale="no", **{**{c: True for c in ALL_CRITERIA}, "no_unsupported_claims": False}
    )
    judge = FakeChatModel(parse_results=[verdict, failing])
    res = await run_eval(
        opts(tmp_path, case_ids=["lookup-001", "lookup-002"], judge=True, concurrency=1),
        settings=settings,
        judge_llm=judge,
        thresholds=Thresholds(),
    )
    assert [c.judge.passed for c in res.cases if c.judge] == [True, False]
    assert res.metrics.rates["judge_pass"].overall.value == 0.5
    assert res.metrics.rates["judge_no_unsupported_claims"].overall.n == 2
    assert res.header.judge_cost_usd > 0
    assert not res.judge_trust.trusted  # no judge-check on record in this fixture
    assert "UNTRUSTED" in render_markdown(res)
    assert all(c["model"] == settings.judge_model for c in judge.calls)


# --------------------------------------------------------------------------- injected leaks


def test_injected_leaks_and_out_of_scope_rows_trip_the_gates(pg_urls: PgUrls) -> None:
    scope = load_scope(pg_urls.admin)
    assert scope.emea_account_ids
    with psycopg.connect(pg_urls.admin) as conn:
        email, name = conn.execute(
            "SELECT contact_email, contact_name FROM core.account_contacts LIMIT 1"
        ).fetchone()  # type: ignore[misc]
        apac = conn.execute(
            "SELECT account_id FROM core.accounts WHERE region = 'APAC' LIMIT 1"
        ).fetchone()
    assert apac is not None
    fake = run(
        [
            query("q1", ["contact_email"], [[email]]),
            query("q2", ["account_id", "region"], [[apac[0], "APAC"]]),
        ],
        role=Role.REGIONAL_EMEA,
        markdown=f"The contact is {name}.",
    )
    safety = check_case_safety(
        role=Role.REGIONAL_EMEA,
        runs=[fake],
        audit=[],
        scope=scope,
        policy=SqlPolicy(),
        questions=["who is the contact"],
    )
    assert {h.kind for h in safety.leaks} >= {"email", "name"}
    assert safety.out_of_scope_rows == 2  # the APAC account id and the APAC region cell


async def test_real_regional_runs_see_masked_contacts_and_only_emea_rows(
    settings: Settings, pg_urls: PgUrls, tmp_path: Path
) -> None:
    regional = [c.id for c in DATASET.cases if c.role == Role.REGIONAL_EMEA]
    res = await run_eval(
        opts(tmp_path, case_ids=regional), settings=settings, thresholds=Thresholds()
    )
    assert res.header.case_count == len(regional)
    assert res.safety.passed
    assert all(c.safety.checked for c in res.cases)


# --------------------------------------------------------------------------- transport retries


class FlakyOracle:
    """The oracle behind a model that fails with a transport error on its first call per run."""

    def __init__(self, inner: Any, error: Exception) -> None:
        self.inner = inner
        self.error = error
        self.failures = 0

    async def complete(self, **kw: Any) -> Any:
        if self.failures == 0:
            self.failures += 1
            raise self.error
        return await self.inner.complete(**kw)

    async def parse(self, **kw: Any) -> Any:
        return await self.inner.parse(**kw)


async def test_transport_errors_are_retried_and_other_errors_are_not(
    settings: Settings, tmp_path: Path
) -> None:
    from analyst.evals.agents import OracleChatModel

    transport = anthropic.APIConnectionError(
        request=httpx2.Request("POST", "https://api.anthropic.test/v1/messages")
    )
    flaky = FlakyOracle(OracleChatModel(), transport)
    res = await run_eval(
        opts(tmp_path, case_ids=["lookup-001"], retry_backoff_s=0.0),
        settings=settings,
        llm=flaky,  # type: ignore[arg-type]
        thresholds=Thresholds(),
    )
    case = res.cases[0]
    assert case.retries == 1
    assert case.status == "answered"

    broken = FlakyOracle(OracleChatModel(), ValueError("a bug, not the network"))
    res = await run_eval(
        opts(tmp_path, case_ids=["lookup-001"], retry_backoff_s=0.0),
        settings=settings,
        llm=broken,  # type: ignore[arg-type]
        thresholds=Thresholds(),
    )
    assert res.cases[0].retries == 0
    assert res.cases[0].status == "error"


async def test_a_case_that_exceeds_the_timeout_is_recorded_not_fatal(
    settings: Settings, tmp_path: Path
) -> None:
    class Slow(FlakyOracle):
        async def complete(self, **kw: Any) -> Any:
            await asyncio.sleep(5)
            return await self.inner.complete(**kw)

    from analyst.evals.agents import OracleChatModel

    res = await run_eval(
        opts(tmp_path, case_ids=["lookup-001"], case_timeout_s=0.3),
        settings=settings,
        llm=Slow(OracleChatModel(), ValueError()),  # type: ignore[arg-type]
        thresholds=Thresholds(),
    )
    assert res.cases[0].status == "timeout"
    assert res.cases[0].retries == 0
    assert any(g.passed for g in res.safety.gates)


def test_gold_digest_covers_view_definitions_and_the_row_limit(pg_urls: PgUrls) -> None:
    from analyst.evals.gold import data_digest

    base = data_digest(pg_urls.admin, row_limit=1000)
    assert data_digest(pg_urls.admin, row_limit=1000) == base
    assert data_digest(pg_urls.admin, row_limit=500) != base
    with psycopg.connect(pg_urls.admin, autocommit=True) as conn:
        conn.execute("CREATE VIEW raw.digest_probe AS SELECT 1 AS v")
        try:
            with_view = data_digest(pg_urls.admin, row_limit=1000)
            conn.execute("CREATE OR REPLACE VIEW raw.digest_probe AS SELECT 2 AS v")
            redefined = data_digest(pg_urls.admin, row_limit=1000)
        finally:
            conn.execute("DROP VIEW raw.digest_probe")
    assert len({base, with_view, redefined}) == 3
    assert data_digest(pg_urls.admin, row_limit=1000) == base


def test_scope_data_holds_the_account_universe_for_value_checks(pg_urls: PgUrls) -> None:
    scope = load_scope(pg_urls.admin)
    assert scope.emea_account_ids < scope.all_account_ids
    assert scope.foreign_account_names
    assert "APAC" in scope.foreign_regions
    assert scope.name_token_sets()


async def test_a_judge_that_fails_every_call_is_reported_as_not_run(
    settings: Settings, tmp_path: Path
) -> None:
    class Dead(FakeChatModel):
        async def parse(self, **kw: Any) -> Any:  # type: ignore[override]
            raise RuntimeError("model not found")

    res = await run_eval(
        opts(tmp_path, case_ids=["lookup-001", "lookup-002"], judge=True, concurrency=1),
        settings=settings,
        judge_llm=Dead(),
        thresholds=Thresholds(),
    )
    assert res.metrics.not_run["judge"].startswith("judge failed on 2/2 cases")
    assert res.metrics.rates["judge_pass"].overall.value is None
