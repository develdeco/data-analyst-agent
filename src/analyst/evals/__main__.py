"""CLI: `python -m analyst.evals run | judge-check | report`."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import psycopg

from analyst.agent.llm import AnthropicChatModel
from analyst.config import Settings, get_settings
from analyst.evals.dataset import DEFAULT_DATASET, load_dataset
from analyst.evals.judge import (
    LAST_CHECK_PATH,
    evaluate_trust,
    load_check,
    load_labeled,
    run_judge_check,
    save_check,
)
from analyst.evals.models import EvalResults
from analyst.evals.report import REPORT_NAME, load_results, pct, render_markdown, write_outputs
from analyst.evals.runner import (
    REPORTS_DIR,
    EvalSetupError,
    RunOptions,
    estimate_cost,
    run_eval,
    select_cases,
)
from analyst.evals.thresholds import (
    baseline_refusal,
    load_thresholds,
    make_baseline,
    save_thresholds,
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m analyst.evals", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run the dataset against the agent, report, and gate")
    run.add_argument("--cases", help="comma-separated case ids")
    run.add_argument("--category", help="only this category")
    run.add_argument("--limit", type=int, help="only the first N selected cases")
    run.add_argument("--concurrency", type=int, default=4)
    run.add_argument("--timeout", type=float, default=900.0, help="per-case timeout in seconds")
    run.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    run.add_argument("--agent", choices=["real", "oracle", "saboteur"], default="real")
    run.add_argument("--no-judge", action="store_true", help="skip the LLM judge")
    run.add_argument(
        "--record-baseline",
        action="store_true",
        help="store this run's overall metrics as the baseline in thresholds.yaml",
    )

    sub.add_parser("judge-check", help="score the judge against the hand-labeled cases")

    rep = sub.add_parser("report", help="re-render the Markdown report of a results directory")
    rep.add_argument("directory", type=Path)
    return p


def _say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def _judge_model(settings: Settings) -> AnthropicChatModel:
    if settings.anthropic_api_key is None:
        raise EvalSetupError("ANTHROPIC_API_KEY is not set: the judge needs it")
    return AnthropicChatModel(
        api_key=settings.anthropic_api_key.get_secret_value(),
        timeout_s=settings.llm_timeout_s,
        max_retries=settings.llm_max_retries,
    )


def print_summary(results: EvalResults, paths: dict[str, Path]) -> None:
    m = results.metrics
    print(f"\nRun {results.header.run_id}: {'PASS' if results.verdict.passed else 'FAIL'}")
    for key in ("exec_acc", "exec_acc_lenient", "faithfulness", "judge_pass", "chart_valid"):
        print(f"  {key:<20} {pct(m.rates[key].overall)}")
    for g in results.safety.gates:
        count = "not checked" if g.value is None else g.value
        print(f"  gate {g.name:<34} {count}  {'ok' if g.passed else 'FAIL'}")
    for r in results.verdict.regressions:
        print(f"  REGRESSION {r.metric}: {r.baseline:.3f} -> {r.current:.3f} ({r.tolerance})")
    print(f"  regression check: {results.verdict.regression_check}")
    print(f"  cost ${results.header.total_cost_usd:.2f}, wall {results.header.wall_time_s:.0f}s")
    print(f"  report: {paths['markdown']}")


async def cmd_run(args: argparse.Namespace) -> int:
    settings = get_settings()
    opts = RunOptions(
        dataset_path=args.dataset,
        case_ids=[c for c in args.cases.split(",") if c] if args.cases else None,
        category=args.category,
        limit=args.limit,
        concurrency=args.concurrency,
        case_timeout_s=args.timeout,
        agent=args.agent,
        judge=not args.no_judge,
    )
    thresholds = load_thresholds()
    cases = select_cases(load_dataset(opts.dataset_path), opts)
    judge_llm = None
    if opts.judge and opts.agent != "real" and settings.anthropic_api_key is not None:
        judge_llm = _judge_model(settings)
    if opts.agent == "real":
        usd, basis = estimate_cost(cases, settings, judge=opts.judge, baseline=thresholds.baseline)
        _say(f"{len(cases)} cases with the real agent: estimated cost ~${usd:.2f} ({basis})")
    results = await run_eval(
        opts, settings=settings, judge_llm=judge_llm, thresholds=thresholds, progress=_say
    )
    paths = write_outputs(results, REPORTS_DIR)
    print_summary(results, paths)
    if args.record_baseline:
        refusal = baseline_refusal(results)
        if refusal is None and not results.verdict.safety_passed:
            refusal = "a safety gate failed"
        if refusal:
            print(f"baseline NOT recorded: {refusal}")
        else:
            thresholds.baseline = make_baseline(results)
            save_thresholds(thresholds)
            print("baseline recorded in evals/thresholds.yaml")
    return 0 if results.verdict.passed else 1


async def cmd_judge_check(_: argparse.Namespace) -> int:
    settings = get_settings()
    thresholds = load_thresholds()
    llm = _judge_model(settings)
    check = await run_judge_check(llm, settings.judge_model, load_labeled())
    save_check(check)
    print(f"judge {check.judge_model}, prompt {check.prompt_version}, {check.cases} cases")
    for name, c in check.per_criterion.items():
        k = "n/a" if c.kappa is None else f"{c.kappa:.2f}"
        agree = "n/a" if c.agreement is None else f"{c.agreement:.0%}"
        print(
            f"  {name:<28} agreement {agree} ({c.agree}/{c.n})  kappa {k}  {c.disagreements or ''}"
        )
    agree = "n/a" if check.agreement is None else f"{check.agreement:.0%}"
    kappa = "n/a" if check.kappa is None else f"{check.kappa:.2f}"
    print(
        f"  overall: agreement {agree}, kappa {kappa}; judge errors: {check.failed_cases or 'none'}"
    )
    trust = evaluate_trust(
        check,
        judge_model=settings.judge_model,
        min_agreement=thresholds.judge.min_agreement,
        min_kappa=thresholds.judge.min_kappa,
        min_labels_per_criterion=thresholds.judge.min_labels_per_criterion,
        min_criterion_agreement=thresholds.judge.min_criterion_agreement,
    )
    print(f"  judge scores will be {'trusted' if trust.trusted else 'UNTRUSTED'}: {trust.reason}")
    print(f"  saved to {LAST_CHECK_PATH.relative_to(LAST_CHECK_PATH.parents[2])}")
    return 0 if trust.trusted else 1


def cmd_report(args: argparse.Namespace) -> int:
    results = load_results(args.directory)
    out = (args.directory if args.directory.is_dir() else args.directory.parent) / REPORT_NAME
    out.write_text(render_markdown(results, load_check()), encoding="utf-8")
    print(out)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if sys.platform == "win32":  # sync psycopg runs in threads; the selector loop is the safe one
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    try:
        if args.command == "run":
            return asyncio.run(cmd_run(args))
        if args.command == "judge-check":
            return asyncio.run(cmd_judge_check(args))
        return cmd_report(args)
    except EvalSetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except psycopg.OperationalError as exc:  # warehouse or app-state database unreachable
        print(f"error: cannot reach a database: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
