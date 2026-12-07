"""The judge: prompt, structured verdict, judge-check statistics and trust."""

from __future__ import annotations

import datetime as dt

import pytest
from pydantic import BaseModel

from analyst.agent.llm import FakeChatModel
from analyst.evals.judge import (
    ALL_CRITERIA,
    JUDGE_PROMPT_VERSION,
    JudgeCheck,
    JudgeInput,
    JudgeVerdict,
    build_user_message,
    cohens_kappa,
    evaluate_trust,
    judge_input_from_case,
    judge_one,
    load_labeled,
    load_prompt,
    run_judge_check,
    summarize_check,
)
from analyst.evals.models import JudgeResult
from tests.unit.test_eval_support import case, query, run


def verdict(**over: bool) -> JudgeVerdict:
    base = {c: True for c in ALL_CRITERIA}
    return JudgeVerdict(rationale="because", **{**base, **over})


def test_labeled_set_has_fifteen_valid_cases_covering_every_criterion_both_ways() -> None:
    labeled = load_labeled()
    assert len(labeled) == 15
    seen: dict[str, set[bool]] = {}
    for c in labeled:
        for crit, label in c.labels.items():
            seen.setdefault(crit, set()).add(label)
    assert set(seen) == set(ALL_CRITERIA)
    for crit, values in seen.items():
        assert values == {True, False}, crit


def test_prompt_is_versioned_and_names_every_criterion() -> None:
    prompt = load_prompt()
    assert JUDGE_PROMPT_VERSION == "v1"
    for crit in ALL_CRITERIA:
        assert f"`{crit}`" in prompt


def test_user_message_carries_conversation_case_answer_and_queries() -> None:
    c = case(turns=["first", "the real question"], requires_assumption=True, notes="ref 42")
    r = run([query("q1", ["n"], [[7]], sql="SELECT 7")], markdown="Seven.")
    msg = build_user_message(judge_input_from_case(c, r, "answered"))
    for needle in ("the real question", "earlier user turn: first", "ref 42", "SELECT 7", "Seven."):
        assert needle in msg
    assert '"requires_assumption": true' in msg


def test_report_cases_add_the_report_criteria() -> None:
    plain = JudgeInput(turns=["q"])
    assert plain.applicable() == [
        "addresses_question",
        "states_assumptions",
        "handles_expected_behaviour",
        "no_unsupported_claims",
    ]
    rep = JudgeInput(turns=["q"], report={"min_sections": 3, "must_cover": ["a"]})  # type: ignore[arg-type]
    assert "covers_must_cover" in rep.applicable()


async def test_judge_scores_only_the_applicable_criteria() -> None:
    llm = FakeChatModel(parse_results=[verdict(no_unsupported_claims=False, well_structured=False)])
    res = await judge_one(llm, "judge-model", JudgeInput(turns=["q"]))
    assert res.criteria == {
        "addresses_question": True,
        "states_assumptions": True,
        "handles_expected_behaviour": True,
        "no_unsupported_claims": False,
    }
    assert res.passed is False
    call = llm.calls[0]
    assert call["kind"] == "parse"
    assert call["model"] == "judge-model"
    assert call["system"] == load_prompt()


async def test_a_declined_or_failing_judge_call_is_an_error_not_a_pass() -> None:
    declined = await judge_one(FakeChatModel(), "m", JudgeInput(turns=["q"]))
    assert declined.error
    assert declined.passed is None

    class Broken(FakeChatModel):
        async def parse(self, **kw):  # type: ignore[no-untyped-def,override]
            raise RuntimeError("network down")

    failed = await judge_one(Broken(), "m", JudgeInput(turns=["q"]))
    assert "network down" in (failed.error or "")


def test_cohens_kappa() -> None:
    assert cohens_kappa([(True, True), (False, False), (True, True), (False, False)]) == 1.0
    assert cohens_kappa([(True, False), (False, True)] * 2) == -1.0
    assert cohens_kappa([(True, True), (True, True)]) is None  # one label only: undefined
    k = cohens_kappa([(True, True), (True, True), (False, True), (False, False)])
    assert k == pytest.approx(0.5)


async def test_judge_check_with_a_perfect_judge_agrees_fully() -> None:
    labeled = load_labeled()
    scripted: list[BaseModel] = []
    for c in labeled:
        scripted.append(verdict(**{k: v for k, v in c.labels.items()}))
    check = await run_judge_check(
        FakeChatModel(parse_results=scripted), "j", labeled, concurrency=1
    )
    assert check.agreement == 1.0
    assert check.kappa == 1.0
    assert check.failed_cases == []
    assert all(c.agreement == 1.0 for c in check.per_criterion.values())


async def test_judge_check_with_a_contrarian_judge_reports_disagreement_per_criterion() -> None:
    labeled = load_labeled()
    scripted: list[BaseModel] = [
        verdict(**{k: not v for k, v in c.labels.items()}) for c in labeled
    ]
    check = await run_judge_check(
        FakeChatModel(parse_results=scripted), "j", labeled, concurrency=1
    )
    assert check.agreement == 0.0
    assert check.kappa is not None
    assert check.kappa < 0
    assert check.per_criterion["addresses_question"].disagreements


def _check(agreement: float | None, kappa: float | None, **over: object) -> JudgeCheck:
    base = {
        "checked_at": dt.datetime.now(dt.UTC),
        "judge_model": "j",
        "prompt_version": JUDGE_PROMPT_VERSION,
        "cases": 15,
        "pairs": 40,
        "agreement": agreement,
        "kappa": kappa,
        "per_criterion": {},
    }
    return JudgeCheck.model_validate({**base, **over})


def test_trust_needs_a_recent_check_above_both_thresholds() -> None:
    def trust(check: JudgeCheck | None, model: str = "j"):  # type: ignore[no-untyped-def]
        return evaluate_trust(check, judge_model=model, min_agreement=0.8, min_kappa=0.4)

    assert trust(_check(0.9, 0.7)).trusted
    assert "no judge-check" in trust(None).reason
    assert "agreement" in trust(_check(0.7, 0.7)).reason
    assert "kappa" in trust(_check(0.9, 0.2)).reason
    assert "kappa" in trust(_check(0.9, None)).reason
    assert "prompt" in trust(_check(0.9, 0.7, prompt_version="v0")).reason
    assert "j2" in trust(_check(0.9, 0.7), model="j2").reason


def test_summarize_check_skips_judge_errors() -> None:
    labeled = load_labeled()[:2]
    ok = JudgeResult(criteria={k: v for k, v in labeled[0].labels.items()})
    bad = JudgeResult(error="declined")
    check = summarize_check([(labeled[0], ok), (labeled[1], bad)], judge_model="j")
    assert check.failed_cases == [labeled[1].id]
    assert check.agreement == 1.0


def test_trust_refuses_a_check_with_failed_cases_or_thin_or_wrong_criteria() -> None:
    from analyst.evals.judge import CriterionAgreement

    def trust(check: JudgeCheck):  # type: ignore[no-untyped-def]
        return evaluate_trust(check, judge_model="j", min_agreement=0.8, min_kappa=0.4)

    def crit(n: int, agree: int) -> CriterionAgreement:
        return CriterionAgreement(n=n, agree=agree, agreement=agree / n)

    failed = _check(1.0, 1.0, failed_cases=["L01", "L02"], cases=15)
    assert not trust(failed).trusted
    assert "failed on 2/15" in trust(failed).reason
    thin = _check(0.9, 0.7, per_criterion={"addresses_question": crit(2, 2)})
    assert "fewer than 3 labels" in trust(thin).reason
    wrong = _check(0.9, 0.7, per_criterion={"addresses_question": crit(4, 1)})
    assert "addresses_question" in trust(wrong).reason
    fine = _check(0.9, 0.7, per_criterion={"addresses_question": crit(4, 4)})
    assert trust(fine).trusted


async def test_judge_retries_transport_errors_but_not_other_failures() -> None:
    import httpx

    class Flaky(FakeChatModel):
        fails: int = 0
        n: int = 0

        async def parse(self, **kw):  # type: ignore[no-untyped-def,override]
            self.n += 1
            if self.n <= self.fails:
                raise httpx.ConnectError("reset")
            return await super().parse(**kw)

    llm = Flaky(parse_results=[verdict()])
    llm.fails = 2
    res = await judge_one(llm, "m", JudgeInput(turns=["q"]), retry_backoff_s=0)
    assert res.error is None
    assert llm.n == 3

    dead = Flaky()
    dead.fails = 99
    res = await judge_one(dead, "m", JudgeInput(turns=["q"]), retry_backoff_s=0)
    assert "ConnectError" in (res.error or "")
    assert dead.n == 3  # first try plus two retries
