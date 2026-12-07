"""The `python -m analyst.evals` command line: argument handling, cost estimate, the judge
check and re-rendering a results directory (no database needed)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from analyst.agent.llm import FakeChatModel
from analyst.config import Settings
from analyst.evals import __main__ as cli
from analyst.evals.dataset import load_dataset
from analyst.evals.judge import ALL_CRITERIA, JudgeCheck, JudgeVerdict, load_labeled
from analyst.evals.report import write_outputs
from analyst.evals.runner import RunOptions, estimate_cost, select_cases
from analyst.evals.thresholds import Thresholds, make_baseline
from tests.unit.test_eval_metrics import make_results

DATASET = load_dataset()


@pytest.fixture(autouse=True)
def offline_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    s = Settings(_env_file=None, anthropic_api_key=None)  # type: ignore[call-arg]
    monkeypatch.setattr(cli, "get_settings", lambda: s)
    return s


def test_parser_reads_every_flag() -> None:
    args = cli.build_parser().parse_args(
        [
            "run",
            "--cases",
            "a,b",
            "--category",
            "lookup",
            "--limit",
            "3",
            "--concurrency",
            "2",
            "--no-judge",
            "--agent",
            "saboteur",
            "--record-baseline",
        ]
    )
    assert (args.cases, args.category, args.limit, args.concurrency) == ("a,b", "lookup", 3, 2)
    assert args.no_judge
    assert args.record_baseline
    assert args.agent == "saboteur"
    assert cli.build_parser().parse_args(["run"]).agent == "real"


def test_the_real_agent_without_a_key_is_a_clean_setup_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["run", "--cases", "lookup-001"]) == 2
    err = capsys.readouterr().err
    assert "ANTHROPIC_API_KEY" in err
    assert "estimated cost" in err  # the estimate is printed before anything runs


def test_unknown_case_ids_are_a_setup_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["run", "--agent", "oracle", "--cases", "nope-1"]) == 2
    assert "unknown case ids" in capsys.readouterr().err


def test_select_cases_filters() -> None:
    assert [
        c.id for c in select_cases(DATASET, RunOptions(case_ids=["lookup-002", "lookup-001"]))
    ] == [
        "lookup-001",
        "lookup-002",
    ]
    picked = select_cases(DATASET, RunOptions(category="report", limit=2))
    assert len(picked) == 2
    assert {c.category for c in picked} == {"report"}


def test_cost_estimate_uses_the_baseline_when_there_is_one(offline_settings: Settings) -> None:
    cases = select_cases(DATASET, RunOptions())
    rough, basis = estimate_cost(cases, offline_settings, judge=True, baseline=None)
    assert rough > 0
    assert "heuristic" in basis
    assert estimate_cost(cases, offline_settings, judge=False, baseline=None)[0] < rough
    base = make_baseline(make_results({"exec_ok": True}))
    base.metrics["cost_usd.mean"] = 0.5
    measured, basis = estimate_cost(cases, offline_settings, judge=True, baseline=base)
    assert measured == pytest.approx(0.5 * len(cases))
    assert "baseline" in basis


def test_report_command_rerenders_a_results_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = write_outputs(make_results({"exec_ok": True}), tmp_path)
    paths["markdown"].unlink()
    assert cli.main(["report", str(paths["dir"])]) == 0
    assert paths["markdown"].exists()
    assert "Eval report" in paths["markdown"].read_text(encoding="utf-8")
    assert str(paths["markdown"]) in capsys.readouterr().out


async def test_judge_check_command_scores_saves_and_reports_trust(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    labeled = load_labeled()
    verdicts = [
        JudgeVerdict(rationale="r", **{**{c: True for c in ALL_CRITERIA}, **c.labels})
        for c in labeled
    ]
    saved: list[JudgeCheck] = []
    monkeypatch.setattr(cli, "_judge_model", lambda s: FakeChatModel(parse_results=list(verdicts)))
    monkeypatch.setattr(cli, "save_check", saved.append)
    monkeypatch.setattr(cli, "load_thresholds", lambda: Thresholds())
    code = await cli.cmd_judge_check(None)  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert code == 0
    assert saved[0].agreement == 1.0
    assert "trusted" in out
    assert "addresses_question" in out


async def test_judge_check_below_the_thresholds_exits_non_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    labeled = load_labeled()
    wrong: list[Any] = [
        JudgeVerdict(
            rationale="r",
            **{**{c: True for c in ALL_CRITERIA}, **{k: not v for k, v in c.labels.items()}},
        )
        for c in labeled
    ]
    monkeypatch.setattr(cli, "_judge_model", lambda s: FakeChatModel(parse_results=wrong))
    monkeypatch.setattr(cli, "save_check", lambda c: None)
    monkeypatch.setattr(cli, "load_thresholds", lambda: Thresholds())
    assert await cli.cmd_judge_check(None) != 0  # type: ignore[arg-type]
    assert "UNTRUSTED" in capsys.readouterr().out


def test_an_unreachable_database_is_a_setup_error_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import psycopg

    async def boom(args: Any) -> int:
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(cli, "cmd_run", boom)
    assert cli.main(["run", "--agent", "oracle", "--no-judge"]) == 2
    assert "cannot reach a database" in capsys.readouterr().err


def test_the_eval_reports_do_not_make_the_next_run_dirty(tmp_path: Path) -> None:
    import subprocess

    from analyst.evals import runner

    repo = tmp_path / "repo"
    (repo / "evals" / "reports").mkdir(parents=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.test"]
    subprocess.run([*git, "init", "-q"], cwd=repo, check=True)
    (repo / "a.txt").write_text("x")
    subprocess.run([*git, "add", "."], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-qm", "init"], cwd=repo, check=True)
    runner_root = runner.REPO_ROOT
    try:
        runner.REPO_ROOT = repo  # type: ignore[misc]
        (repo / "evals" / "reports" / "latest.md").write_text("report")
        assert runner.git_info()[1] is False
        (repo / "a.txt").write_text("changed")
        assert runner.git_info()[1] is True
    finally:
        runner.REPO_ROOT = runner_root  # type: ignore[misc]
