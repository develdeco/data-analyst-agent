"""The SSE relay: framing, and what happens to the run when the client goes away."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

from analyst.api.app import _relay
from analyst.appstate import InMemoryStore
from analyst.domain import Answer, Role, RunSummary
from analyst.events import Event, RunFinished, RunStarted, Status


def running(run_id: str = "run_1") -> RunSummary:
    return RunSummary(
        run_id=run_id,
        thread_id="thr_1",
        kind="ask",
        role=Role.FINANCE,
        question="q",
        status="running",
    )


async def test_relay_frames_events_by_type() -> None:
    store = InMemoryStore()

    async def events() -> AsyncIterator[Event]:
        yield RunStarted(run_id="run_1", thread_id="thr_1", kind="ask", role="finance")
        yield Status(stage="planning", message="m")
        yield RunFinished(
            run_id="run_1", status="answered", cost_usd=0, latency_ms=1, sql_attempts=0
        )

    items = [item async for item in _relay(events(), store)]
    assert [i.event for i in items] == ["run_started", "status", "run_finished"]
    assert items[1].data == {"type": "status", "stage": "planning", "message": "m"}


async def test_client_leaving_mid_run_marks_the_run_instead_of_leaving_it_running() -> None:
    store = InMemoryStore()
    store.save_run(running())
    closed = asyncio.Event()

    async def events() -> AsyncIterator[Event]:
        try:
            yield RunStarted(run_id="run_1", thread_id="thr_1", kind="ask", role="finance")
            await asyncio.sleep(60)
        finally:
            closed.set()

    async def consume() -> None:
        async for _ in _relay(events(), store):
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert closed.is_set()
    run = store.get_run("run_1")
    assert run is not None
    assert run.status == "error"
    assert run.answer is not None
    assert "cancelled" in run.answer.answer_markdown


async def test_a_finished_run_is_left_alone() -> None:
    store = InMemoryStore()
    done = running().model_copy(
        update={"status": "answered", "answer": Answer(status="answered", answer_markdown="ok")}
    )
    store.save_run(done)

    async def events() -> AsyncIterator[Event]:
        yield RunStarted(run_id="run_1", thread_id="thr_1", kind="ask", role="finance")
        yield RunFinished(
            run_id="run_1", status="answered", cost_usd=0, latency_ms=1, sql_attempts=0
        )

    _ = [i async for i in _relay(events(), store)]
    stored = store.get_run("run_1")
    assert stored is not None
    assert stored.status == "answered"
    assert stored.answer is not None
    assert stored.answer.answer_markdown == "ok"
