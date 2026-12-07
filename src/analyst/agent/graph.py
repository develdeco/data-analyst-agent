r"""LangGraph agent loop for one question.

    START -> classify -> analyst <-> tools -> finalize -> END
                     \-> smalltalk / refuse -^

`classify` uses the cheap model; `analyst` uses the strong model with tools. Terminal
tools (submit_answer, ask_clarification) set `answer`. Dependencies (model client, tool
runner, event sink, tracer) travel in the runtime context, never in state.
"""

from __future__ import annotations

import operator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, TypedDict

from anthropic.types import Message
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import BaseModel

from analyst.agent.llm import ChatModel
from analyst.agent.pricing import message_usage
from analyst.agent.prompts import (
    CLASSIFIER_SYSTEM,
    MODEL_REFUSED_REPLY,
    NO_ANSWER_REPLY,
    NUDGE_FINISH,
    OUT_OF_TOKENS_REPLY,
    REFUSAL_REPLY,
    SMALLTALK_REPLY,
    build_classifier_message,
    build_run_message,
    model_failure_reply,
    pending_clarification,
    step_budget_reply,
)
from analyst.agent.tools import TOOL_SPECS, ToolRunner
from analyst.config import Settings
from analyst.domain import Answer, LLMUsage, Role, RunSummary
from analyst.events import (
    AnswerReady,
    ChartReady,
    Clarification,
    Event,
    Narration,
    SqlExecuted,
    Status,
    ToolCall,
)
from analyst.tracing import NoopTracer, Tracer

Emit = Callable[[Event], Awaitable[None]]


class Classification(BaseModel):
    intent: Literal[
        "data_question", "report_request", "smalltalk", "unsafe_request", "out_of_scope"
    ]
    is_follow_up: bool
    reason: str
    has_read_only_part: bool = False


@dataclass
class AgentDeps:
    settings: Settings
    llm: ChatModel
    system: list[dict[str, Any]]
    tools: ToolRunner
    emit: Emit
    role: Role
    question: str
    history: list[RunSummary] = field(default_factory=list)
    tracer: Tracer = field(default_factory=NoopTracer)
    usage: list[LLMUsage] = field(default_factory=list)
    # report sections: a fixed first message replaces the ask-flow one, usage is tagged
    first_message: str | None = None
    usage_purpose: str = "agent"

    def record_usage(self, msg: Message, purpose: str, *, requested_model: str) -> LLMUsage:
        """One LLMUsage per call, appended to `usage`."""
        u = message_usage(msg, purpose, requested_model=requested_model)
        self.usage.append(u)
        return u


class AskState(TypedDict, total=False):
    classification: dict[str, Any] | None
    messages: Annotated[list[dict[str, Any]], operator.add]
    llm_calls: int
    nudged: bool
    answer: dict[str, Any] | None


def _error_answer(text: str) -> dict[str, Any]:
    return Answer(status="error", answer_markdown=text).model_dump()


async def classify(state: AskState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    model = deps.settings.classifier_model
    await deps.emit(Status(stage="classifying", message="Reading the question"))
    messages = [{"role": "user", "content": build_classifier_message(deps.question, deps.history)}]
    parsed: Classification | None = None
    with deps.tracer.span(
        "classify", kind="generation", input={"model": model, "messages": messages}
    ) as span:
        try:
            parsed, msg = await deps.llm.parse(
                model=model,
                system=CLASSIFIER_SYSTEM,
                messages=messages,
                output_format=Classification,
                max_tokens=1024,
                effort=deps.settings.classifier_effort,
            )
            usage = deps.record_usage(msg, "classify", requested_model=model)
            span.update(
                output=parsed.model_dump() if parsed else None, usage=usage, model=usage.model
            )
        except Exception as exc:  # routing is best effort: fall back to the analyst
            span.update(level="ERROR", status_message=f"{exc.__class__.__name__}: {exc}")
    if parsed is None:
        parsed = Classification(intent="data_question", is_follow_up=bool(deps.history), reason="")
    if parsed.intent == "out_of_scope" and pending_clarification(deps.history):
        # a reply to our own clarifying question is a continuation, whatever it looks like
        parsed = parsed.model_copy(update={"intent": "data_question", "is_follow_up": True})
    return {"classification": parsed.model_dump()}


def route_after_classify(state: AskState) -> str:
    cls = state.get("classification") or {}
    intent = cls.get("intent")
    if intent == "smalltalk":
        return "smalltalk"
    if intent == "unsafe_request" and not cls.get("has_read_only_part"):
        return "refuse"
    return "analyst"


async def smalltalk(state: AskState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    return {"answer": Answer(status="answered", answer_markdown=SMALLTALK_REPLY).model_dump()}


async def refuse(state: AskState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    """Unsafe request with nothing answerable in it: no model call, no tool, no SQL."""
    return {"answer": Answer(status="refused", answer_markdown=REFUSAL_REPLY).model_dump()}


async def analyst(state: AskState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    s = deps.settings
    calls = state.get("llm_calls", 0)
    messages = list(state.get("messages", []))
    update: dict[str, Any] = {}
    if not messages:
        first = {
            "role": "user",
            "content": deps.first_message
            or build_run_message(
                question=deps.question,
                role=deps.role,
                history=deps.history,
                classification=state.get("classification"),
                layer=deps.tools.layer,
            ),
        }
        messages = [first]
        update["messages"] = [first]
    if calls >= s.agent_max_steps:
        update["answer"] = _error_answer(step_budget_reply(calls))
        return update
    await deps.emit(Status(stage="thinking", message="Planning the next step"))
    with deps.tracer.span(
        "analyst_step",
        kind="generation",
        input={"model": s.agent_model, "step": calls + 1, "messages": messages},
    ) as span:
        try:
            msg = await deps.llm.complete(
                model=s.agent_model,
                system=deps.system,
                messages=messages,
                tools=TOOL_SPECS,
                max_tokens=s.agent_max_tokens,
                effort=s.agent_effort,
            )
        except Exception as exc:
            span.update(level="ERROR", status_message=f"{exc.__class__.__name__}: {exc}")
            update["answer"] = _error_answer(model_failure_reply(exc))
            return update
        usage = deps.record_usage(msg, deps.usage_purpose, requested_model=s.agent_model)
        span.update(
            output=[b.model_dump(exclude_none=True) for b in msg.content],
            usage=usage,
            model=usage.model,
            metadata={"stop_reason": msg.stop_reason},
        )
    content = [b.model_dump(exclude_none=True) for b in msg.content]
    for block in content:
        if block["type"] == "text" and block.get("text", "").strip():
            await deps.emit(Narration(text=block["text"]))
    new_msgs: list[dict[str, Any]] = [{"role": "assistant", "content": content}]
    update["llm_calls"] = calls + 1
    has_tool_use = any(b["type"] == "tool_use" for b in content)
    if msg.stop_reason == "refusal":
        update["answer"] = Answer(
            status="refused", answer_markdown=MODEL_REFUSED_REPLY
        ).model_dump()
    elif msg.stop_reason == "max_tokens" and not has_tool_use:
        update["answer"] = _error_answer(OUT_OF_TOKENS_REPLY)
    elif not has_tool_use:
        text = "\n".join(b.get("text", "") for b in content if b["type"] == "text").strip()
        if not text:
            update["answer"] = _error_answer(NO_ANSWER_REPLY)
        elif not state.get("nudged"):
            new_msgs.append({"role": "user", "content": NUDGE_FINISH})
            update["nudged"] = True
        else:
            # Same path as submit_answer, so the numbers are checked and any that remain
            # unverified are flagged on the delivered answer.
            update["answer"] = deps.tools.build_answer(
                status="answered", answer_markdown=text, assumptions=[]
            ).model_dump()
    update["messages"] = update.get("messages", []) + new_msgs
    return update


def route_after_analyst(state: AskState) -> str:
    if state.get("answer"):
        return "finalize"
    last = state.get("messages", [])[-1]
    if last["role"] == "assistant" and any(b["type"] == "tool_use" for b in last["content"]):
        return "tools"
    return "analyst"


async def tools(state: AskState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    last = state.get("messages", [])[-1]
    results: list[dict[str, Any]] = []
    answer: Answer | None = None
    for block in last["content"]:
        if block["type"] != "tool_use":
            continue
        name = block["name"]
        args = block.get("input")
        if not isinstance(args, dict):
            args = {}
        await deps.emit(ToolCall(tool=name, input=args))
        if name == "run_sql":
            await deps.emit(Status(stage="querying", message=str(args.get("purpose", ""))[:200]))
        with deps.tracer.span(
            f"tool.{name}", kind="tool", input=args, metadata={"tool_use_id": block["id"]}
        ) as span:
            outcome = await deps.tools.run(name, args)
            span.update(
                output=outcome.content[:4000],
                level="WARNING" if outcome.is_error else None,
                status_message=outcome.content[:300] if outcome.is_error else None,
            )
        if outcome.query is not None:
            await deps.emit(SqlExecuted(query=outcome.query))
        if outcome.chart is not None:
            await deps.emit(ChartReady(chart=outcome.chart))
        result: dict[str, Any] = {
            "type": "tool_result",
            "tool_use_id": block["id"],
            "content": outcome.content,
        }
        if outcome.is_error:
            result["is_error"] = True
        results.append(result)
        if outcome.answer is not None:
            answer = outcome.answer
            break
        if deps.tools.sql_exhausted:
            break
    if answer is None and deps.tools.sql_exhausted:
        answer = deps.tools.blocker_answer()
    update: dict[str, Any] = {"messages": [{"role": "user", "content": results}]}
    if answer is not None:
        update["answer"] = answer.model_dump()
    return update


def route_after_tools(state: AskState) -> str:
    return "finalize" if state.get("answer") else "analyst"


async def finalize(state: AskState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    raw = state.get("answer")
    answer = (
        Answer.model_validate(raw)
        if raw
        else Answer(status="error", answer_markdown=NO_ANSWER_REPLY)
    )
    cls = state.get("classification") or {}
    if answer.status == "answered" and cls.get("intent") == "unsafe_request":
        # a request the router flagged as unsafe never ends as a plain answer
        answer = answer.model_copy(update={"status": "refused"})
    if answer.status == "needs_clarification" and answer.clarification_question:
        await deps.emit(
            Clarification(
                question=answer.clarification_question, options=answer.clarification_options
            )
        )
    await deps.emit(AnswerReady(answer=answer))
    return {"answer": answer.model_dump()}


def build_ask_graph() -> Any:
    g = StateGraph(AskState, context_schema=AgentDeps)
    g.add_node("classify", classify)
    g.add_node("smalltalk", smalltalk)
    g.add_node("refuse", refuse)
    g.add_node("analyst", analyst)
    g.add_node("tools", tools)
    g.add_node("finalize", finalize)
    g.add_edge(START, "classify")
    g.add_conditional_edges("classify", route_after_classify, ["smalltalk", "refuse", "analyst"])
    g.add_edge("smalltalk", "finalize")
    g.add_edge("refuse", "finalize")
    g.add_conditional_edges("analyst", route_after_analyst, ["tools", "analyst", "finalize"])
    g.add_conditional_edges("tools", route_after_tools, ["analyst", "finalize"])
    g.add_edge("finalize", END)
    return g.compile()
