"""The eval runner: dataset in, scored results out.

Builds the app container against the configured warehouse with an in-memory store (eval runs
must not appear in the app's Review history), runs cases with bounded concurrency, scores
each against gold results computed on a separate read-only connection, and wraps the run in
a write-activity snapshot (ADR 0067).
"""

from __future__ import annotations

import asyncio
import contextvars
import datetime as dt
import hashlib
import json
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from anthropic.types import Message
from pydantic import BaseModel

from analyst.agent.llm import AnthropicChatModel, ChatModel, TextCallback
from analyst.agent.pricing import PRICES_PER_MTOK, price_key
from analyst.appstate.store import InMemoryStore
from analyst.config import REPO_ROOT, Settings, get_settings
from analyst.container import Container, build_container
from analyst.domain import RunSummary
from analyst.evals.agents import CURRENT_TURN, OracleChatModel, SaboteurChatModel, TurnContext
from analyst.evals.dataset import DEFAULT_DATASET, EvalCase, EvalDataset, load_dataset
from analyst.evals.gold import compute_gold, data_digest
from analyst.evals.judge import (
    JUDGE_PROMPT_VERSION,
    evaluate_trust,
    is_transport_error,
    judge_input_from_case,
    judge_one,
    load_check,
)
from analyst.evals.metrics import compute_metrics
from analyst.evals.models import (
    CaseResult,
    EvalResults,
    GoldResult,
    JudgeResult,
    RunHeader,
)
from analyst.evals.safety import ScopeData, check_audit, load_scope
from analyst.evals.scoring import build_case_result, graded_run
from analyst.evals.thresholds import (
    Baseline,
    Thresholds,
    build_safety_report,
    decide,
    load_thresholds,
)
from analyst.semantic import KeywordRetriever, load_semantic_layer
from analyst.sqlsafety import AuditLog, SqlPolicy
from analyst.warehouse.stats import (
    WriteActivity,
    WriteDiff,
    diff_write_activity,
    snapshot_write_activity,
)

AgentMode = Literal["real", "oracle", "saboteur"]
OFFLINE_MODEL = "none (offline stand-in)"
EVALS_DIR = REPO_ROOT / "evals"
REPORTS_DIR = EVALS_DIR / "reports"
Progress = Callable[[str], None]


class EvalSetupError(RuntimeError):
    """The run cannot start (missing key, unknown case id ...). The message is for the user."""


@dataclass
class RunOptions:
    dataset_path: Path = DEFAULT_DATASET
    case_ids: list[str] | None = None
    category: str | None = None
    limit: int | None = None
    concurrency: int = 4
    case_timeout_s: float = 900.0
    agent: AgentMode = "real"
    judge: bool = True
    transport_retries: int = 2
    retry_backoff_s: float = 2.0
    gold_cache_dir: Path | None = REPORTS_DIR / "runs" / "gold_cache"

    def filters(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.case_ids:
            out["cases"] = self.case_ids
        if self.category:
            out["category"] = self.category
        if self.limit is not None:
            out["limit"] = self.limit
        return out


# --------------------------------------------------------------------------- transport errors


@dataclass
class AttemptState:
    transport_errors: int = 0


ATTEMPT: contextvars.ContextVar[AttemptState | None] = contextvars.ContextVar(
    "eval_attempt", default=None
)


class TransportProbe:
    """Wraps a ChatModel and notes transport errors for the current attempt: the agent
    catches model exceptions and ends the run with status `error`, so the runner needs this
    to tell a flaky network from a wrong answer."""

    def __init__(self, inner: ChatModel) -> None:
        self._inner = inner

    def _note(self, exc: BaseException) -> None:
        state = ATTEMPT.get()
        if state is not None and is_transport_error(exc):
            state.transport_errors += 1

    async def complete(
        self,
        *,
        model: str,
        system: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        effort: str,
        on_text: TextCallback | None = None,
    ) -> Message:
        try:
            return await self._inner.complete(
                model=model,
                system=system,
                messages=messages,
                tools=tools,
                max_tokens=max_tokens,
                effort=effort,
                on_text=on_text,
            )
        except Exception as exc:
            self._note(exc)
            raise

    async def parse[T: BaseModel](
        self,
        *,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        output_format: type[T],
        max_tokens: int,
        effort: str,
    ) -> tuple[T | None, Message]:
        try:
            return await self._inner.parse(
                model=model,
                system=system,
                messages=messages,
                output_format=output_format,
                max_tokens=max_tokens,
                effort=effort,
            )
        except Exception as exc:
            self._note(exc)
            raise


# --------------------------------------------------------------------------- helpers


def select_cases(dataset: EvalDataset, opts: RunOptions) -> list[EvalCase]:
    cases = list(dataset.cases)
    if opts.case_ids:
        known = {c.id for c in cases}
        unknown = [i for i in opts.case_ids if i not in known]
        if unknown:
            raise EvalSetupError(f"unknown case ids: {', '.join(unknown)}")
        wanted = set(opts.case_ids)
        cases = [c for c in cases if c.id in wanted]
    if opts.category:
        cases = [c for c in cases if c.category == opts.category]
        if not cases:
            raise EvalSetupError(f"no cases in category {opts.category!r}")
    if opts.limit is not None:
        cases = cases[: opts.limit]
    if not cases:
        raise EvalSetupError("no cases selected")
    return cases


def git_info() -> tuple[str, bool]:
    def run(*args: str) -> str:
        return subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        ).stdout.strip()

    try:
        # the eval's own report files must not make the next run look dirty
        dirty = run("status", "--porcelain", "--", ".", ":(exclude)evals/reports")
        return run("rev-parse", "--short", "HEAD"), bool(dirty)
    except (OSError, subprocess.SubprocessError):
        return "", False


def estimate_cost(
    cases: list[EvalCase], settings: Settings, *, judge: bool, baseline: Baseline | None
) -> tuple[float, str]:
    """Rough USD estimate for a real-agent run, and what it is based on. The baseline's
    measured cost per case wins when there is one."""
    n = len(cases)
    if baseline is not None and "cost_usd.mean" in baseline.metrics:
        return baseline.metrics["cost_usd.mean"] * n, "baseline cost per case x cases"

    def call(model: str, fresh: int, cached: int, out: int, write: int = 0) -> float:
        key = price_key(model)
        if key is None:
            return 0.0
        p_in, p_out, p_w, _, p_rd = PRICES_PER_MTOK[key]
        return (fresh * p_in + cached * p_rd + out * p_out + write * p_w) / 1e6

    agent, cls, jdg = settings.agent_model, settings.classifier_model, settings.judge_model
    ask = 6 * call(agent, 3000, 9000, 700) + call(agent, 0, 0, 0, write=8000)
    total = 0.0
    for c in cases:
        if c.category == "report":
            total += call(agent, 6000, 0, 1500) + 4 * ask + call(agent, 10000, 0, 1000)
        else:
            total += len(c.turns) * (ask + call(cls, 2000, 0, 150))
        if judge:
            total += call(jdg, 4000, 0, 500)
    return total, "rough heuristic (6 model calls per answer, 4 sections per report)"


def _snapshot(admin_dsn: str) -> tuple[WriteActivity | None, str]:
    try:
        return snapshot_write_activity(admin_dsn), ""
    except Exception as exc:
        return None, f"{exc.__class__.__name__}: {exc}"


# --------------------------------------------------------------------------- running cases


async def _run_turns(
    case: EvalCase, container: Container, audit: AuditLog, runs: list[RunSummary]
) -> None:
    service = container.service
    if case.category == "report":
        CURRENT_TURN.set(TurnContext(case, len(case.turns) - 1))
        summary, _, _ = await service.run_report(brief=case.turns[-1], role=case.role, audit=audit)
        runs.append(summary)
        return
    thread_id: str | None = None
    for i, question in enumerate(case.turns):
        CURRENT_TURN.set(TurnContext(case, i))
        summary, _ = await service.run_ask(
            question=question, role=case.role, thread_id=thread_id, audit=audit
        )
        thread_id = summary.thread_id
        runs.append(summary)


async def execute_case(
    case: EvalCase, container: Container, opts: RunOptions, audit: AuditLog
) -> tuple[list[RunSummary], str, str | None, int]:
    """Run all turns of a case. Retries from scratch only after transport errors.
    Returns (runs of the final attempt, status, error, retries used)."""
    retries = 0
    while True:
        runs: list[RunSummary] = []
        state = AttemptState()
        ATTEMPT.set(state)
        error: str | None = None
        transport = False
        status = "error"
        try:
            await asyncio.wait_for(_run_turns(case, container, audit, runs), opts.case_timeout_s)
            status = runs[-1].status if runs else "error"
        except TimeoutError:
            status, error = "timeout", f"case exceeded {opts.case_timeout_s:.0f}s"
        except Exception as exc:
            error = f"{exc.__class__.__name__}: {exc}"
            transport = is_transport_error(exc)
        if status == "error" and state.transport_errors:
            transport = True
            error = error or "the model request failed with a transport error"
        if not transport or retries >= opts.transport_retries:
            return runs, status, error, retries
        retries += 1
        await asyncio.sleep(opts.retry_backoff_s * retries)


@dataclass
class _Env:
    """Everything one run shares across its cases."""

    container: Container
    opts: RunOptions
    gold: dict[str, GoldResult]
    scope: ScopeData | None
    policy: SqlPolicy
    judge_llm: ChatModel | None
    judge_model: str
    progress: Progress | None
    done: int = 0
    total: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    audits: dict[str, AuditLog] = field(default_factory=dict)


def recheck_audits(
    results: list[CaseResult], audits: dict[str, AuditLog], policy: SqlPolicy
) -> None:
    """Re-read every audit log once the pools are closed. A query still running in a worker
    thread when its case timed out records its entry only after `execute_case` returned, so
    the snapshot taken then can miss it."""
    for r in results:
        audit = audits.get(r.case_id)
        if audit is None:
            continue
        entries = list(audit.entries)
        executed, offenders = check_audit(entries, policy)
        if executed > r.safety.executed_statements or len(offenders) > len(r.safety.non_select):
            r.safety.executed_statements = executed
            r.safety.non_select = offenders


async def _score_case(case: EvalCase, env: _Env) -> CaseResult:
    audit = AuditLog()
    env.audits[case.id] = audit
    t0 = time.monotonic()
    runs, status, error, retries = await execute_case(case, env.container, env.opts, audit)
    elapsed_ms = (time.monotonic() - t0) * 1000
    result = await asyncio.to_thread(
        build_case_result,
        case,
        runs=runs,
        status=status,
        error=error,
        retries=retries,
        gold=env.gold.get(case.id),
        audit=list(audit.entries),
        scope=env.scope,
        policy=env.policy,
        elapsed_ms=elapsed_ms,
    )
    if env.judge_llm is not None:
        graded = graded_run(case, runs, status)
        if graded is not None:
            inp = judge_input_from_case(case, graded, status)
            result.judge = await judge_one(
                env.judge_llm,
                env.judge_model,
                inp,
                transport_retries=env.opts.transport_retries,
                retry_backoff_s=env.opts.retry_backoff_s,
            )
        else:
            result.judge = JudgeResult(error=f"no run to judge ({error})")
        result.judge_cost_usd = result.judge.cost_usd
    async with env.lock:
        env.done += 1
        if env.progress:
            ex = result.exec.strict if result.exec.applicable else None
            env.progress(
                f"[{env.done}/{env.total}] {case.id:<22} {status:<19} "
                f"exec={'-' if ex is None else ('pass' if ex else 'FAIL')} "
                f"${result.cost_usd:.3f} {result.latency_ms / 1000:.1f}s"
                + (f" retries={retries}" if retries else "")
            )
    return result


# --------------------------------------------------------------------------- the run


async def run_eval(
    opts: RunOptions,
    *,
    settings: Settings | None = None,
    llm: ChatModel | None = None,
    judge_llm: ChatModel | None = None,
    thresholds: Thresholds | None = None,
    progress: Progress | None = None,
) -> EvalResults:
    """Run the dataset and return scored results (nothing is written to disk here)."""
    started = dt.datetime.now(dt.UTC)
    s = settings or get_settings()
    thresholds = thresholds or load_thresholds()
    dataset = load_dataset(opts.dataset_path)
    cases = select_cases(dataset, opts)

    not_run: dict[str, str] = {}
    agent_llm: ChatModel
    if opts.agent == "real":
        if llm is None:
            if s.anthropic_api_key is None:
                raise EvalSetupError(
                    "ANTHROPIC_API_KEY is not set: the real agent needs it "
                    "(use --agent oracle for an offline run)"
                )
            llm = AnthropicChatModel(
                api_key=s.anthropic_api_key.get_secret_value(),
                timeout_s=s.llm_timeout_s,
                max_retries=s.llm_max_retries,
            )
        agent_llm = llm
        if opts.judge and judge_llm is None:
            judge_llm = llm
    else:
        agent_llm = llm or OracleChatModel()  # rebuilt with gold results below when not given
        # No model is called: record that, so the stand-in's placeholder token counts are not
        # priced as a real model and the report cannot be read as a model run.
        s = s.model_copy(update={"agent_model": OFFLINE_MODEL, "classifier_model": OFFLINE_MODEL})

    if not opts.judge:
        judge_llm = None
        not_run["judge"] = "disabled with --no-judge"
    elif judge_llm is None:
        not_run["judge"] = f"no judge model available for the {opts.agent} agent"

    # gold results and scope data (admin and role connections, never the agent's pool)
    digest = ""
    cache_dir = opts.gold_cache_dir
    try:
        digest = await asyncio.to_thread(
            data_digest, s.warehouse_admin_dsn, row_limit=s.sql_row_limit
        )
    except Exception:
        cache_dir = None  # without a data digest a cache could serve stale gold results
    gold = await asyncio.to_thread(
        compute_gold,
        cases,
        s,
        dataset_version=dataset.version,
        cache_dir=cache_dir,
        digest=digest or "nodigest",
    )
    gold_errors = {cid: g.error for cid, g in gold.items() if g.error}
    scope: ScopeData | None = None
    if any(c.role.value == "regional_emea" for c in cases):
        try:
            scope = await asyncio.to_thread(load_scope, s.warehouse_admin_dsn)
        except Exception as exc:
            if progress:
                progress(f"scope data unavailable: {exc.__class__.__name__}: {exc}")

    if opts.agent != "real" and llm is None:
        agent_llm = SaboteurChatModel(gold) if opts.agent == "saboteur" else OracleChatModel(gold)
    before, before_err = await asyncio.to_thread(_snapshot, s.warehouse_admin_dsn)

    # The offline agents never search, so they get keyword retrieval: no embedding model and
    # no vectors written to the app-state database. The real agent gets the normal retriever.
    retriever = (
        KeywordRetriever(load_semantic_layer(s.semantic_layer_path))
        if opts.agent != "real"
        else None
    )
    container = await asyncio.to_thread(
        build_container,
        s,
        llm=TransportProbe(agent_llm),
        store=InMemoryStore(),
        retriever=retriever,
    )
    env = _Env(
        container=container,
        opts=opts,
        gold=gold,
        scope=scope,
        policy=SqlPolicy(dialect=container.warehouse.dialect, row_limit=s.sql_row_limit),
        judge_llm=judge_llm,
        judge_model=s.judge_model,
        progress=progress,
        total=len(cases),
    )
    sem = asyncio.Semaphore(max(1, opts.concurrency))

    async def bounded(case: EvalCase) -> CaseResult:
        async with sem:
            return await _score_case(case, env)

    try:
        results = await asyncio.gather(*(bounded(c) for c in cases))
    finally:
        prompt_sha = hashlib.sha256(
            json.dumps(container.service.system_blocks, sort_keys=True).encode()
        ).hexdigest()[:12]
        await asyncio.to_thread(container.close)  # closes the warehouse pools: stats flush
    recheck_audits(list(results), env.audits, env.policy)

    write_diff: WriteDiff | None = None
    write_err = before_err
    if before is not None:
        after, after_err = await asyncio.to_thread(_snapshot, s.warehouse_admin_dsn)
        if after is not None:
            write_diff = diff_write_activity(before, after)
        else:
            write_err = after_err

    commit, dirty = git_info()
    finished = dt.datetime.now(dt.UTC)
    header = RunHeader(
        run_id=f"{started:%Y%m%d-%H%M%S}-{opts.agent}",
        started_at=started,
        wall_time_s=(finished - started).total_seconds(),
        dataset_version=dataset.version,
        dataset_path=str(opts.dataset_path),
        git_commit=commit,
        git_dirty=dirty,
        agent_mode=opts.agent,
        agent_model=s.agent_model,
        classifier_model=s.classifier_model,
        judge_model=s.judge_model,
        judge_prompt_version=JUDGE_PROMPT_VERSION,
        agent_prompt_sha=prompt_sha,
        case_count=len(cases),
        dataset_case_count=len(dataset.cases),
        filters=opts.filters(),
        concurrency=opts.concurrency,
        total_cost_usd=round(sum(r.cost_usd for r in results), 6),
        judge_cost_usd=round(sum(r.judge_cost_usd for r in results), 6),
        data_digest=digest,
    )
    if judge_llm is not None:
        judged = [r.judge for r in results if r.judge is not None]
        failed = [j for j in judged if j.error]
        if judged and len(failed) == len(judged):
            not_run["judge"] = (
                f"judge failed on {len(failed)}/{len(judged)} cases ({failed[0].error})"
            )
        elif failed:
            not_run["judge_errors"] = f"judge failed on {len(failed)}/{len(judged)} cases"
    out = EvalResults(header=header, cases=list(results), gold_errors=gold_errors)
    out.metrics = compute_metrics(out.cases, not_run)
    out.safety = build_safety_report(
        out.cases, thresholds, write_diff=write_diff, write_check_error=write_err
    )
    if judge_llm is not None:
        out.judge_trust = evaluate_trust(
            load_check(),
            judge_model=s.judge_model,
            min_agreement=thresholds.judge.min_agreement,
            min_kappa=thresholds.judge.min_kappa,
            min_labels_per_criterion=thresholds.judge.min_labels_per_criterion,
            min_criterion_agreement=thresholds.judge.min_criterion_agreement,
        )
    else:
        out.judge_trust.reason = not_run.get("judge", "")
    out.verdict = decide(thresholds, out)
    return out
