"""HTTP API. Demo login is a cookie holding a user name and one of the demo roles;
access control itself is enforced by the database roles, not here."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Cookie, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import EventSourceResponse, FileResponse
from fastapi.sse import ServerSentEvent
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from analyst.agent.service import ThreadRoleMismatchError
from analyst.appstate.store import EvalCandidate, ThreadInfo
from analyst.container import Container, build_container
from analyst.domain import ROLE_DESCRIPTIONS, Role, RunSummary
from analyst.events import ErrorEvent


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


class FeedbackIn(BaseModel):
    verdict: Literal["wrong", "right"] = "wrong"
    note: str = Field(default="", max_length=2000)


class FeedbackOut(BaseModel):
    candidate: EvalCandidate | None


def _container(request: Request) -> Container:
    return request.app.state.container


def _role(demo_role: Annotated[str | None, Cookie()] = None) -> Role:
    if not demo_role:
        raise HTTPException(status_code=401, detail="log in with a demo role first")
    try:
        return Role(demo_role)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="unknown role") from exc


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
        user_name=demo_user,
        role=role,
        roles={r.value: d for r, d in ROLE_DESCRIPTIONS.items()},
    )


@router.post("/session")
async def set_session(body: SessionIn, response: Response) -> SessionOut:
    response.set_cookie("demo_user", body.user_name, httponly=True, samesite="lax")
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


@router.post("/ask", response_class=EventSourceResponse)
async def ask(
    body: AskIn,
    c: ContainerDep,
    role: RoleDep,
    demo_user: Annotated[str | None, Cookie()] = None,
) -> AsyncIterator[ServerSentEvent]:
    try:
        async for event in c.service.ask(
            question=body.question,
            role=role,
            thread_id=body.thread_id,
            user_name=demo_user or "demo",
        ):
            yield ServerSentEvent(event=event.type, data=event.model_dump(mode="json"))
    except ThreadRoleMismatchError as exc:
        err = ErrorEvent(message=str(exc))
        yield ServerSentEvent(event=err.type, data=err.model_dump(mode="json"))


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


@router.post("/reports")
async def create_report() -> None:
    raise HTTPException(status_code=501, detail="reports are not implemented yet")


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
            return FileResponse(candidate)
        return FileResponse(root / "index.html")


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
