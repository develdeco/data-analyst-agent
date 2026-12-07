"""HTTP API. Demo login is a cookie holding a user name and one of the demo roles;
access control itself is enforced by the database roles, not here."""

from __future__ import annotations

import asyncio
import datetime as dt
import re
import unicodedata
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote, unquote

import anyio
from fastapi import APIRouter, Cookie, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import EventSourceResponse, FileResponse, PlainTextResponse
from fastapi.sse import ServerSentEvent
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from analyst.agent.service import ThreadRoleMismatchError
from analyst.appstate.store import AppStore, EvalCandidate, ReportRecord, ThreadInfo
from analyst.container import Container, build_container
from analyst.domain import (
    ROLE_DESCRIPTIONS,
    Answer,
    ChartArtifact,
    QueryRecord,
    Role,
    RunSummary,
)
from analyst.events import ErrorEvent, Event, RunFinished, RunStarted


class SessionIn(BaseModel):
    user_name: str = Field(min_length=1, max_length=60)
    role: Role


class SessionOut(BaseModel):
    user_name: str | None
    role: Role | None
    roles: dict[str, str]


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    thread_id: str | None = None


class ReportIn(BaseModel):
    brief: str = Field(min_length=1, max_length=4000)

    @field_validator("brief")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("brief must not be blank")
        return v


class ReportListItem(BaseModel):
    """A stored report without its documents (those are large; fetch one report for them)."""

    report_id: str
    run_id: str
    title: str
    brief: str
    created_at: dt.datetime | None


class ReportDetail(ReportListItem):
    """One stored report: the Markdown document plus the charts and queries behind it."""

    markdown: str
    charts: list[ChartArtifact]
    queries: list[QueryRecord]


class FeedbackIn(BaseModel):
    verdict: Literal["wrong", "right"] = "wrong"
    note: str = Field(default="", max_length=2000)


class FeedbackOut(BaseModel):
    candidate: EvalCandidate | None


def _container(request: Request) -> Container:
    return request.app.state.container


def _role(
    demo_role: Annotated[str | None, Cookie()] = None,
    x_expected_role: Annotated[str | None, Header()] = None,
) -> Role:
    """The session role. The cookie is shared by every tab, so a client that shows a role
    sends it as `X-Expected-Role`; a mismatch is a 409 instead of data under another role."""
    if not demo_role:
        raise HTTPException(status_code=401, detail="log in with a demo role first")
    try:
        role = Role(demo_role)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="unknown role") from exc
    if x_expected_role and x_expected_role != role.value:
        raise HTTPException(
            status_code=409,
            detail=f"the session role is now {role.value}: reload to continue as that role",
        )
    return role


ContainerDep = Annotated[Container, Depends(_container)]
RoleDep = Annotated[Role, Depends(_role)]

router = APIRouter(prefix="/api")


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/session")
async def get_session(
    demo_user: Annotated[str | None, Cookie()] = None,
    demo_role: Annotated[str | None, Cookie()] = None,
) -> SessionOut:
    role = Role(demo_role) if demo_role in {r.value for r in Role} else None
    return SessionOut(
        user_name=unquote(demo_user) if demo_user else None,
        role=role,
        roles={r.value: d for r, d in ROLE_DESCRIPTIONS.items()},
    )


@router.post("/session")
async def set_session(body: SessionIn, response: Response) -> SessionOut:
    # cookie headers are latin-1: percent-encode so any name (Lukasz, a CJK name) works
    response.set_cookie("demo_user", quote(body.user_name), httponly=True, samesite="lax")
    response.set_cookie("demo_role", body.role.value, httponly=True, samesite="lax")
    return SessionOut(
        user_name=body.user_name,
        role=body.role,
        roles={r.value: d for r, d in ROLE_DESCRIPTIONS.items()},
    )


@router.delete("/session")
async def clear_session(response: Response) -> dict[str, str]:
    response.delete_cookie("demo_user")
    response.delete_cookie("demo_role")
    return {"status": "logged_out"}


def _sse(event: Event) -> ServerSentEvent:
    return ServerSentEvent(event=event.type, data=event.model_dump(mode="json"))


def _mark_interrupted(store: AppStore, run_id: str) -> None:
    """A client that leaves mid-run cancels it; record that instead of leaving "running"."""
    run = store.get_run(run_id)
    if run is None or run.status != "running":
        return
    answer = Answer(status="error", answer_markdown="The run was cancelled before it finished.")
    store.save_run(run.model_copy(update={"status": "error", "answer": answer}))


async def _relay(events: AsyncIterator[Event], store: AppStore) -> AsyncIterator[ServerSentEvent]:
    """Frame run events as SSE (event name = event type, data = the event as JSON)."""
    run_id: str | None = None
    finished = False
    try:
        async for event in events:
            if isinstance(event, RunStarted):
                run_id = event.run_id
            elif isinstance(event, RunFinished):
                finished = True
            yield _sse(event)
    finally:
        with anyio.CancelScope(shield=True):
            aclose = getattr(events, "aclose", None)
            if aclose is not None:
                await aclose()
            if run_id is not None and not finished:
                await asyncio.to_thread(_mark_interrupted, store, run_id)


@router.post("/ask", response_class=EventSourceResponse)
async def ask(
    body: AskIn,
    c: ContainerDep,
    role: RoleDep,
    demo_user: Annotated[str | None, Cookie()] = None,
) -> AsyncIterator[ServerSentEvent]:
    events = c.service.ask(
        question=body.question,
        role=role,
        thread_id=body.thread_id,
        user_name=unquote(demo_user) if demo_user else "demo",
    )
    try:
        async for item in _relay(events, c.store):
            yield item
    except ThreadRoleMismatchError as exc:
        yield _sse(ErrorEvent(message=str(exc)))


@router.post("/reports", response_class=EventSourceResponse)
async def create_report(
    body: ReportIn,
    c: ContainerDep,
    role: RoleDep,
    demo_user: Annotated[str | None, Cookie()] = None,
) -> AsyncIterator[ServerSentEvent]:
    events = c.service.report(brief=body.brief, role=role, user_name=unquote(demo_user) if demo_user else "demo")
    async for item in _relay(events, c.store):
        yield item


@router.get("/threads/{thread_id}")
async def get_thread(thread_id: str, c: ContainerDep, role: RoleDep) -> ThreadInfo:
    thread = await asyncio.to_thread(c.store.get_thread, thread_id)
    if thread is None or thread.role != role:
        raise HTTPException(status_code=404, detail="thread not found")
    return thread


@router.get("/runs")
async def list_runs(c: ContainerDep, role: RoleDep, limit: int = 100) -> list[RunSummary]:
    return await asyncio.to_thread(c.store.list_runs, limit=min(limit, 500), role=role)


@router.get("/runs/{run_id}")
async def get_run(run_id: str, c: ContainerDep, role: RoleDep) -> RunSummary:
    run = await asyncio.to_thread(c.store.get_run, run_id)
    if run is None or run.role != role:
        raise HTTPException(status_code=404, detail="run not found")
    return run


@router.post("/runs/{run_id}/feedback")
async def feedback(run_id: str, body: FeedbackIn, c: ContainerDep, role: RoleDep) -> FeedbackOut:
    run = await asyncio.to_thread(c.store.get_run, run_id)
    if run is None or run.role != role:
        raise HTTPException(status_code=404, detail="run not found")
    cand = await asyncio.to_thread(
        c.store.add_feedback, run_id=run_id, verdict=body.verdict, note=body.note
    )
    return FeedbackOut(candidate=cand)


@router.get("/eval-candidates")
async def eval_candidates(c: ContainerDep, role: RoleDep) -> list[EvalCandidate]:
    cands = await asyncio.to_thread(c.store.list_eval_candidates)
    return [x for x in cands if x.role == role]


@router.get("/semantic")
async def semantic(c: ContainerDep, role: RoleDep) -> dict[str, Any]:
    return c.layer.model_dump()


async def _own_report(c: Container, role: Role, report_id: str) -> ReportRecord:
    record = await asyncio.to_thread(c.store.get_report, report_id)
    if record is None or record.role != role:
        raise HTTPException(status_code=404, detail="report not found")
    return record


@router.get("/reports")
async def list_reports(c: ContainerDep, role: RoleDep, limit: int = 50) -> list[ReportListItem]:
    records = await asyncio.to_thread(c.store.list_reports, limit=min(limit, 200), role=role)
    return [ReportListItem.model_validate(r.model_dump()) for r in records]


@router.get("/reports/{report_id}")
async def get_report(report_id: str, c: ContainerDep, role: RoleDep) -> ReportDetail:
    record = await _own_report(c, role, report_id)
    run = await asyncio.to_thread(c.store.get_run, record.run_id)
    return ReportDetail(
        **record.model_dump(exclude={"html", "role", "markdown"}),
        markdown=record.markdown,
        charts=run.charts if run else [],
        queries=run.queries if run else [],
    )


def _export_name(title: str, ext: str) -> str:
    """ASCII slug of the title for the plain filename; the full title rides in filename*."""
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")[:80].strip("-")
    return f"{slug or 'report'}.{ext}"


def _disposition(kind: str, title: str, ext: str) -> str:
    plain = _export_name(title, ext)
    cleaned = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", " ", title)
    full = " ".join(cleaned.split())[:120] or "report"
    return f"{kind}; filename=\"{plain}\"; filename*=UTF-8''{quote(f'{full}.{ext}')}"


@router.get("/reports/{report_id}/export.md", response_class=PlainTextResponse)
async def export_markdown(report_id: str, c: ContainerDep, role: RoleDep) -> Response:
    record = await _own_report(c, role, report_id)
    return Response(
        record.markdown,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": _disposition("attachment", record.title, "md"),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/reports/{report_id}/export.html")
async def export_html(
    report_id: str, c: ContainerDep, role: RoleDep, inline: bool = False
) -> Response:
    """The stored document as is: `analyst.reports.export` escapes and sanitises everything
    model-written, and the page carries its own restrictive Content-Security-Policy.
    `inline=true` is for the sandboxed preview in the app; the default is a download."""
    record = await _own_report(c, role, report_id)
    kind = "inline" if inline else "attachment"
    return Response(
        record.html,
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Disposition": _disposition(kind, record.title, "html"),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'; "
            "style-src 'unsafe-inline'; img-src data:",
        },
    )


# The app never needs a remote origin. Everything model-written is untrusted, so the page
# may load only its own scripts, data and data: images (no zero-click fetches of
# attacker URLs). Vega compiles expressions with Function(), hence 'unsafe-eval'.
SPA_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; "
    "frame-src 'self'"
)
_SPA_HEADERS = {"Content-Security-Policy": SPA_CSP, "X-Content-Type-Options": "nosniff"}


def _mount_spa(app: FastAPI, dist: Path) -> None:
    if not (dist / "index.html").is_file():
        return
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")
    root = dist.resolve()

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str) -> FileResponse:
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404)
        candidate = (root / full_path).resolve()
        if full_path and candidate.is_file() and root in candidate.parents:
            return FileResponse(candidate, headers=_SPA_HEADERS)
        return FileResponse(root / "index.html", headers=_SPA_HEADERS)


def create_app(container_factory: Callable[[], Container] | None = None) -> FastAPI:
    factory = container_factory or build_container

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = await asyncio.to_thread(factory)
        app.state.container = container
        try:
            yield
        finally:
            await asyncio.to_thread(container.close)

    app = FastAPI(title="Lumenkin AI data analyst", lifespan=lifespan)
    app.include_router(router)
    from analyst.config import get_settings

    _mount_spa(app, get_settings().web_dist_dir)
    return app
