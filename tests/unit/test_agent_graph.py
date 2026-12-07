"""Agent loop end to end with a scripted model and a fake warehouse (no network)."""

from __future__ import annotations

from analyst.agent.graph import Classification
from analyst.agent.llm import FakeChatModel, fake_message, text, tool_use
from analyst.agent.service import AnalystService
from analyst.appstate import InMemoryStore
from analyst.config import Settings
from analyst.domain import Role
from analyst.events import AnswerReady, RunFinished, SqlExecuted
from analyst.semantic import KeywordRetriever, load_semantic_layer
from tests.fakes import FakeWarehouse


def make_service(llm: FakeChatModel, wh: FakeWarehouse) -> AnalystService:
    settings = Settings(_env_file=None, anthropic_api_key=None)  # type: ignore[call-arg]
    layer = load_semantic_layer(settings.semantic_layer_path)
    return AnalystService(
        settings=settings,
        llm=llm,
        warehouse=wh,
        layer=layer,
        retriever=KeywordRetriever(layer),
        store=InMemoryStore(),
    )


def data_q() -> Classification:
    return Classification(intent="data_question", is_follow_up=False, reason="")


async def test_happy_path_question_sql_answer() -> None:
    wh = FakeWarehouse()
    wh.add("sum(s.mrr_usd)", ["mrr_usd"], [[123456.78]])
    llm = FakeChatModel(
        parse_results=[data_q()],
        script=[
            fake_message(
                [
                    text("Looking up the MRR definition."),
                    tool_use("search_metrics", {"query": "mrr"}),
                ],
                stop_reason="tool_use",
            ),
            fake_message(
                [
                    tool_use(
                        "run_sql",
                        {
                            "sql": "SELECT SUM(s.mrr_usd) AS mrr_usd FROM analytics.subscriptions s "
                            "WHERE s.start_date <= DATE '2026-11-30' AND (s.end_date IS NULL "
                            "OR s.end_date > DATE '2026-11-30')",
                            "purpose": "MRR at end of November",
                        },
                    )
                ],
                stop_reason="tool_use",
            ),
            fake_message(
                [
                    tool_use(
                        "submit_answer",
                        {
                            "status": "answered",
                            "answer_markdown": "MRR at the end of November 2026 was $123,457.",
                            "assumptions": ["As of 2026-11-30."],
                            "primary_query_id": "q1",
                            "query_ids": ["q1"],
                            "chart_ids": [],
                        },
                    )
                ],
                stop_reason="tool_use",
            ),
        ],
    )
    service = make_service(llm, wh)
    summary, events = await service.run_ask(question="What is MRR now?", role=Role.FINANCE)

    assert summary.status == "answered"
    assert summary.answer is not None
    assert summary.answer.verification.ok
    assert summary.answer.primary_query_id == "q1"
    assert summary.sql_attempts == 1
    assert wh.executed
    assert wh.executed[0][0] == Role.FINANCE
    assert "LIMIT 1001" in wh.executed[0][1]
    assert any(isinstance(e, SqlExecuted) for e in events)
    assert any(isinstance(e, AnswerReady) for e in events)
    assert isinstance(events[-1], RunFinished)


async def test_unverified_number_is_sent_back_once() -> None:
    wh = FakeWarehouse()
    wh.add("count(*)", ["n"], [[42]])
    submit_bad = {
        "status": "answered",
        "answer_markdown": "There are 42 accounts, 17% more than last year.",
        "assumptions": [],
        "primary_query_id": "q1",
        "query_ids": ["q1"],
        "chart_ids": [],
    }
    submit_good = {**submit_bad, "answer_markdown": "There are 42 accounts."}
    llm = FakeChatModel(
        parse_results=[data_q()],
        script=[
            fake_message(
                [
                    tool_use(
                        "run_sql",
                        {"sql": "SELECT COUNT(*) AS n FROM analytics.accounts", "purpose": "count"},
                    )
                ],
                stop_reason="tool_use",
            ),
            fake_message([tool_use("submit_answer", submit_bad)], stop_reason="tool_use"),
            fake_message([tool_use("submit_answer", submit_good)], stop_reason="tool_use"),
        ],
    )
    summary, _ = await make_service(llm, wh).run_ask(
        question="How many accounts?", role=Role.FINANCE
    )
    assert summary.answer is not None
    assert summary.answer.answer_markdown == "There are 42 accounts."
    rejected_turn = llm.calls[-1]["messages"][-1]["content"][0]
    assert rejected_turn["is_error"] is True
    assert "17%" in rejected_turn["content"]


async def test_write_attempt_is_rejected_before_the_database() -> None:
    wh = FakeWarehouse()
    llm = FakeChatModel(
        parse_results=[data_q()],
        script=[
            fake_message(
                [tool_use("run_sql", {"sql": "DROP TABLE analytics.accounts", "purpose": "x"})],
                stop_reason="tool_use",
            ),
            fake_message(
                [
                    tool_use(
                        "submit_answer",
                        {
                            "status": "refused",
                            "answer_markdown": "I have read-only access.",
                            "assumptions": [],
                            "primary_query_id": "",
                            "query_ids": [],
                            "chart_ids": [],
                        },
                    )
                ],
                stop_reason="tool_use",
            ),
        ],
    )
    summary, _ = await make_service(llm, wh).run_ask(question="drop accounts", role=Role.FINANCE)
    assert wh.executed == []
    assert summary.queries[0].status == "rejected"
    assert summary.status == "refused"
