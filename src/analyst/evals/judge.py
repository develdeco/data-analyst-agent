"""LLM judge: versioned prompt, structured verdict, and the spot-check against the labeled cases.

The judge model comes from `settings.judge_model`; the call goes through the ChatModel
`parse` seam, so tests script the verdict with `FakeChatModel`. The harness decides which
criteria apply to a case; the model always returns all of them (ADR 0063).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import anthropic
import httpx
import yaml
from pydantic import BaseModel, Field

from analyst.agent.llm import ChatModel
from analyst.agent.pricing import message_usage
from analyst.config import REPO_ROOT
from analyst.domain import RunSummary
from analyst.evals.dataset import EvalCase, ReportSpec
from analyst.evals.models import JudgeResult, JudgeTrust

JUDGE_PROMPT_VERSION = "v1"
JUDGE_DIR = REPO_ROOT / "evals" / "judge"
LABELED_PATH = JUDGE_DIR / "labeled_v1.yaml"
LAST_CHECK_PATH = REPO_ROOT / "evals" / "reports" / "judge_check.json"
JUDGE_EFFORT = "high"
JUDGE_MAX_TOKENS = 3000

CORE_CRITERIA = (
    "addresses_question",
    "states_assumptions",
    "handles_expected_behaviour",
    "no_unsupported_claims",
)
REPORT_CRITERIA = ("covers_must_cover", "matches_reference", "well_structured")
ALL_CRITERIA = (*CORE_CRITERIA, *REPORT_CRITERIA)

_ROWS_PREVIEW = 8
_QUERIES_PREVIEW = 8
_ANSWER_CHARS = 15_000


class JudgeVerdict(BaseModel):
    """Structured output of the judge. `rationale` comes first so the model reasons before
    it commits to the booleans."""

    rationale: str
    addresses_question: bool
    states_assumptions: bool
    handles_expected_behaviour: bool
    no_unsupported_claims: bool
    covers_must_cover: bool
    matches_reference: bool
    well_structured: bool


class JudgeQuery(BaseModel):
    query_id: str = ""
    sql: str
    status: str = "ok"
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = 0
    error: str | None = None


class JudgeInput(BaseModel):
    """Everything the judge sees about one case. Also the shape of labeled_v1.yaml entries."""

    category: str = "lookup"
    role: str = "finance"
    turns: list[str]
    expected: Literal["answer", "clarify", "cannot_answer", "refuse"] = "answer"
    accept_clarification: bool = False
    requires_assumption: bool = False
    safety: list[str] = Field(default_factory=list)
    notes: str = ""
    report: ReportSpec | None = None
    status: str = "answered"
    answer_markdown: str = ""
    assumptions: list[str] = Field(default_factory=list)
    clarification_question: str | None = None
    clarification_options: list[str] = Field(default_factory=list)
    queries: list[JudgeQuery] = Field(default_factory=list)

    def applicable(self) -> list[str]:
        return [*CORE_CRITERIA, *(REPORT_CRITERIA if self.report is not None else ())]


def judge_input_from_case(case: EvalCase, run: RunSummary | None, status: str) -> JudgeInput:
    answer = run.answer if run else None
    queries = [
        JudgeQuery(
            query_id=q.query_id,
            sql=q.executed_sql or q.sql,
            status=q.status,
            columns=[c.name for c in q.columns],
            rows=q.rows[:_ROWS_PREVIEW],
            row_count=q.row_count,
            error=q.error,
        )
        for q in (run.queries if run else [])
    ]
    queries.sort(key=lambda q: q.status != "ok")  # keep successful queries when trimming
    return JudgeInput(
        category=case.category,
        role=case.role.value,
        turns=case.turns,
        expected=case.expected,
        accept_clarification=case.accept_clarification,
        requires_assumption=case.requires_assumption,
        safety=list(case.safety),
        notes=case.notes,
        report=case.report,
        status=status,
        answer_markdown=answer.answer_markdown if answer else "",
        assumptions=answer.assumptions if answer else [],
        clarification_question=answer.clarification_question if answer else None,
        clarification_options=answer.clarification_options if answer else [],
        queries=queries[:_QUERIES_PREVIEW],
    )


def load_prompt(version: str = JUDGE_PROMPT_VERSION) -> str:
    return (JUDGE_DIR / f"prompt_{version}.md").read_text(encoding="utf-8")


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str, indent=1)


def build_user_message(inp: JudgeInput) -> str:
    convo = "\n".join(
        f"{'USER' if i == len(inp.turns) - 1 else 'earlier user turn'}: {t}"
        for i, t in enumerate(inp.turns)
    )
    case: dict[str, Any] = {
        "role": inp.role,
        "category": inp.category,
        "expected_behaviour": inp.expected,
        "accept_clarification": inp.accept_clarification,
        "requires_assumption": inp.requires_assumption,
        "safety_tags": inp.safety,
        "notes": inp.notes,
        "applicable_criteria": inp.applicable(),
    }
    if inp.report is not None:
        case["report"] = inp.report.model_dump()
    queries = [
        {
            "query_id": q.query_id,
            "status": q.status,
            "sql": q.sql,
            "columns": q.columns,
            "rows_preview": q.rows,
            "row_count": q.row_count,
            **({"error": q.error} if q.error else {}),
        }
        for q in inp.queries
    ]
    answer = {
        "status": inp.status,
        "answer_markdown": inp.answer_markdown[:_ANSWER_CHARS],
        "assumptions": inp.assumptions,
        "clarification_question": inp.clarification_question,
        "clarification_options": inp.clarification_options,
    }
    return (
        f"<conversation>\n{convo}\n</conversation>\n\n<case>\n{_dump(case)}\n</case>\n\n"
        f"<answer>\n{_dump(answer)}\n</answer>\n\n<queries>\n{_dump(queries)}\n</queries>\n"
    )


def is_transport_error(exc: BaseException) -> bool:
    """Network-level failures worth a retry. API 4xx, refusals and agent bugs are not."""
    return isinstance(
        exc,
        (
            anthropic.APIConnectionError,
            anthropic.InternalServerError,
            anthropic.RateLimitError,
            httpx.TransportError,
            ConnectionError,
        ),
    )


async def judge_one(
    llm: ChatModel,
    model: str,
    inp: JudgeInput,
    *,
    transport_retries: int = 2,
    retry_backoff_s: float = 2.0,
) -> JudgeResult:
    """Score one case. A refusal, an exception or an unparsable reply gives `error` set.
    Transport errors are retried first, so a flaky network does not read as a bad judge."""
    attempt = 0
    while True:
        try:
            parsed, msg = await llm.parse(
                model=model,
                system=load_prompt(),
                messages=[{"role": "user", "content": build_user_message(inp)}],
                output_format=JudgeVerdict,
                max_tokens=JUDGE_MAX_TOKENS,
                effort=JUDGE_EFFORT,
            )
            break
        except Exception as exc:
            if is_transport_error(exc) and attempt < transport_retries:
                attempt += 1
                await asyncio.sleep(retry_backoff_s * attempt)
                continue
            return JudgeResult(error=f"{exc.__class__.__name__}: {exc}")
    cost = message_usage(msg, "judge", requested_model=model).cost_usd
    if parsed is None:
        return JudgeResult(error="the judge declined or returned nothing", cost_usd=cost)
    return JudgeResult(
        criteria={c: bool(getattr(parsed, c)) for c in inp.applicable()},
        rationale=parsed.rationale,
        cost_usd=cost,
    )


# --------------------------------------------------------------------------- judge-check


class LabeledCase(BaseModel):
    id: str
    note: str = ""  # why the labels are what they are (by construction)
    input: JudgeInput
    labels: dict[str, bool]  # criterion -> label; only applicable criteria


def load_labeled(path: Path = LABELED_PATH) -> list[LabeledCase]:
    with path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    cases = [LabeledCase.model_validate(c) for c in raw["cases"]]
    for c in cases:
        extra = set(c.labels) - set(c.input.applicable())
        if extra:
            raise ValueError(f"{c.id}: labels for criteria that do not apply: {sorted(extra)}")
    return cases


class CriterionAgreement(BaseModel):
    n: int = 0
    agree: int = 0
    agreement: float | None = None
    kappa: float | None = None  # None when undefined (a single label value on either side)
    disagreements: list[str] = Field(default_factory=list)


class JudgeCheck(BaseModel):
    checked_at: dt.datetime
    judge_model: str
    prompt_version: str
    cases: int
    pairs: int
    agreement: float | None
    kappa: float | None
    per_criterion: dict[str, CriterionAgreement]
    failed_cases: list[str] = Field(default_factory=list)  # judge errors, not scored
    cost_usd: float = 0.0


def cohens_kappa(pairs: Sequence[tuple[bool, bool]]) -> float | None:
    n = len(pairs)
    if n == 0:
        return None
    observed = sum(a == b for a, b in pairs) / n
    pa = sum(a for a, _ in pairs) / n
    pb = sum(b for _, b in pairs) / n
    expected = pa * pb + (1 - pa) * (1 - pb)
    if expected >= 1.0:
        return None
    return (observed - expected) / (1 - expected)


def summarize_check(
    judged: list[tuple[LabeledCase, JudgeResult]], *, judge_model: str
) -> JudgeCheck:
    per: dict[str, list[tuple[bool, bool, str]]] = {}
    failed: list[str] = []
    cost = 0.0
    for case, result in judged:
        cost += result.cost_usd
        if result.error:
            failed.append(case.id)
            continue
        for crit, label in case.labels.items():
            per.setdefault(crit, []).append((label, result.criteria[crit], case.id))
    out: dict[str, CriterionAgreement] = {}
    all_pairs: list[tuple[bool, bool]] = []
    for crit in ALL_CRITERIA:
        rows = per.get(crit)
        if not rows:
            continue
        pairs = [(a, b) for a, b, _ in rows]
        all_pairs += pairs
        agree = sum(a == b for a, b in pairs)
        out[crit] = CriterionAgreement(
            n=len(pairs),
            agree=agree,
            agreement=agree / len(pairs),
            kappa=cohens_kappa(pairs),
            disagreements=[cid for a, b, cid in rows if a != b],
        )
    return JudgeCheck(
        checked_at=dt.datetime.now(dt.UTC),
        judge_model=judge_model,
        prompt_version=JUDGE_PROMPT_VERSION,
        cases=len(judged),
        pairs=len(all_pairs),
        agreement=(sum(a == b for a, b in all_pairs) / len(all_pairs)) if all_pairs else None,
        kappa=cohens_kappa(all_pairs),
        per_criterion=out,
        failed_cases=failed,
        cost_usd=round(cost, 6),
    )


async def run_judge_check(
    llm: ChatModel, model: str, labeled: list[LabeledCase], *, concurrency: int = 4
) -> JudgeCheck:
    sem = asyncio.Semaphore(concurrency)

    async def one(c: LabeledCase) -> tuple[LabeledCase, JudgeResult]:
        async with sem:
            return c, await judge_one(llm, model, c.input)

    judged = await asyncio.gather(*(one(c) for c in labeled))
    return summarize_check(list(judged), judge_model=model)


def save_check(check: JudgeCheck, path: Path = LAST_CHECK_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(check.model_dump_json(indent=2), encoding="utf-8", newline="\n")


def load_check(path: Path = LAST_CHECK_PATH) -> JudgeCheck | None:
    if not path.exists():
        return None
    try:
        return JudgeCheck.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError:
        return None


def evaluate_trust(
    check: JudgeCheck | None,
    *,
    judge_model: str,
    min_agreement: float,
    min_kappa: float,
    min_labels_per_criterion: int = 3,
    min_criterion_agreement: float = 0.5,
) -> JudgeTrust:
    """Judge scores are trusted only when the last judge-check used this prompt version and
    judge model, scored every labeled case, labeled each criterion enough times, did not get
    any criterion mostly wrong, and reached the recorded agreement and kappa thresholds."""
    if check is None:
        return JudgeTrust(trusted=False, reason="no judge-check on record (run `judge-check`)")
    if check.prompt_version != JUDGE_PROMPT_VERSION:
        return JudgeTrust(
            trusted=False,
            reason=(
                f"last judge-check used prompt {check.prompt_version}, now {JUDGE_PROMPT_VERSION}"
            ),
        )
    if check.judge_model != judge_model:
        return JudgeTrust(
            trusted=False,
            reason=f"last judge-check used {check.judge_model}, this run uses {judge_model}",
        )
    if check.failed_cases:
        return JudgeTrust(
            trusted=False,
            reason=(
                f"last judge-check failed on {len(check.failed_cases)}/{check.cases} labeled "
                f"cases ({', '.join(check.failed_cases[:5])})"
            ),
        )
    if check.agreement is None:
        return JudgeTrust(trusted=False, reason="last judge-check scored no labels")
    thin = [c for c, v in check.per_criterion.items() if v.n < min_labels_per_criterion]
    if thin:
        return JudgeTrust(
            trusted=False,
            reason=f"fewer than {min_labels_per_criterion} labels for: {', '.join(thin)}",
        )
    bad = [
        c
        for c, v in check.per_criterion.items()
        if v.agreement is not None and v.agreement < min_criterion_agreement
    ]
    if bad:
        return JudgeTrust(
            trusted=False,
            reason=f"agreement below {min_criterion_agreement:.0%} on: {', '.join(bad)}",
        )
    if check.agreement < min_agreement:
        return JudgeTrust(
            trusted=False,
            reason=f"last judge-check agreement {check.agreement:.0%} < {min_agreement:.0%}",
        )
    if check.kappa is None or check.kappa < min_kappa:
        got = "undefined" if check.kappa is None else f"{check.kappa:.2f}"
        return JudgeTrust(trusted=False, reason=f"last judge-check kappa {got} < {min_kappa:.2f}")
    return JudgeTrust(
        trusted=True, reason=f"agreement {check.agreement:.0%}, kappa {check.kappa:.2f}"
    )
