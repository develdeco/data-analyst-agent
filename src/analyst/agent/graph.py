r"""LangGraph agent loop for one question.

    START -> classify -> analyst <-> tools -> finalize -> END
                     \-> smalltalk ---------^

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
from analyst.agent.pricing import usage_to_llm_usage
from analyst.agent.prompts import CLASSIFIER_SYSTEM, build_run_message
from analyst.agent.tools import TOOL_SPECS, ToolRunner
from analyst.agent.verifier import verify_numbers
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

    def record_usage(self, msg: Message, purpose: str) -> LLMUsage:
        u = usage_to_llm_usage(msg.model, msg.usage, purpose=purpose)
        self.usage.append(u)
        return u


class AskState(TypedDict, total=False):
    classification: dict[str, Any] | None
    messages: Annotated[list[dict[str, Any]], operator.add]
    llm_calls: int
    nudged: bool
    answer: dict[str, Any] | None


SMALLTALK_REPLY = (
    "I'm the analytics assistant. Ask me about revenue (MRR, ARR, billings), customers and "
    "churn, retention (NRR/GRR), product usage, support tickets or the sales pipeline - for "
    'example "What was MRR at the end of November 2026, by segment?"'
)


async def classify(state: AskState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    await deps.emit(Status(stage="classifying", message="Reading the question"))
    convo = "\n".join(f"User: {r.question}" for r in deps.history[-4:])
    content = (f"Conversation so far:\n{convo}\n\n" if convo else "") + f"Latest: {deps.question}"
    try:
        with deps.tracer.span("classify", kind="generation", input=content) as span:
            parsed, msg = await deps.llm.parse(
                model=deps.settings.classifier_model,
                system=CLASSIFIER_SYSTEM,
                messages=[{"role": "user", "content": content}],
                output_format=Classification,
                max_tokens=1024,
                effort=deps.settings.classifier_effort,
            )
            usage = deps.record_usage(msg, "classify")
            span.update(
                output=parsed.model_dump() if parsed else None, usage=usage, model=msg.model
            )
    except Exception:
        parsed = None
    if parsed is None:
        parsed = Classification(intent="data_question", is_follow_up=bool(deps.history), reason="")
    return {"classification": parsed.model_dump()}


def route_after_classify(state: AskState) -> str:
    cls = state.get("classification") or {}
    return "smalltalk" if cls.get("intent") == "smalltalk" else "analyst"


async def smalltalk(state: AskState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    return {"answer": Answer(status="answered", answer_markdown=SMALLTALK_REPLY).model_dump()}


async def analyst(state: AskState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    s = deps.settings
    calls = state.get("llm_calls", 0)
    messages = list(state.get("messages", []))
    update: dict[str, Any] = {}
    if not messages:
        first = {
            "role": "user",
            "content": build_run_message(
                question=deps.question,
                role=deps.role,
                history=deps.history,
                classification=state.get("classification"),
            ),
        }
        messages = [first]
        update["messages"] = [first]
    if calls >= s.agent_max_steps:
        update["answer"] = Answer(
            status="error",
            answer_markdown=f"I stopped after {calls} model steps without reaching an answer.",
        ).model_dump()
        return update
    await deps.emit(Status(stage="thinking", message="Planning the next step"))
    with deps.tracer.span("analyst_step", kind="generation", input={"step": calls + 1}) as span:
        msg = await deps.llm.complete(
            model=s.agent_model,
            system=deps.system,
            messages=messages,
            tools=TOOL_SPECS,
            max_tokens=s.agent_max_tokens,
            effort=s.agent_effort,
        )
        usage = deps.record_usage(msg, "agent")
        span.update(output=[b.type for b in msg.content], usage=usage, model=msg.model)
    content = [b.model_dump(exclude_none=True) for b in msg.content]
    for block in content:
        if block["type"] == "text" and block.get("text", "").strip():
            await deps.emit(Narration(text=block["text"]))
    new_msgs: list[dict[str, Any]] = [{"role": "assistant", "content": content}]
    update["llm_calls"] = calls + 1
    has_tool_use = any(b["type"] == "tool_use" for b in content)
    if msg.stop_reason == "refusal":
        update["answer"] = Answer(
            status="refused", answer_markdown="I can't help with that request."
        ).model_dump()
    elif msg.stop_reason == "max_tokens" and not has_tool_use:
        update["answer"] = Answer(
            status="error", answer_markdown="The model ran out of output tokens."
        ).model_dump()
    elif not has_tool_use:
        text = "\n".join(b.get("text", "") for b in content if b["type"] == "text").strip()
        if not state.get("nudged"):
            new_msgs.append(
                {
                    "role": "user",
                    "content": "Please finish by calling submit_answer (or ask_clarification).",
                }
            )
            update["nudged"] = True
        else:
            verification = verify_numbers(text, deps.tools.queries, question=deps.question)
            update["answer"] = Answer(
                status="answered", answer_markdown=text, verification=verification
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
        name, args = block["name"], block.get("input") or {}
        await deps.emit(ToolCall(tool=name, input=args))
        if name == "run_sql":
            await deps.emit(Status(stage="querying", message=str(args.get("purpose", ""))[:200]))
        with deps.tracer.span(f"tool.{name}", kind="tool", input=args) as span:
            outcome = await deps.tools.run(name, args)
            span.update(
                output=outcome.content[:4000],
                level="WARNING" if outcome.is_error else None,
            )
        if outcome.query is not None:
            await deps.emit(SqlExecuted(query=outcome.query))
        if outcome.chart is not None:
            await deps.emit(ChartReady(chart=outcome.chart))
        if outcome.answer is not None:
            answer = outcome.answer
        result: dict[str, Any] = {
            "type": "tool_result",
            "tool_use_id": block["id"],
            "content": outcome.content,
        }
        if outcome.is_error:
            result["is_error"] = True
        results.append(result)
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
        else Answer(status="error", answer_markdown="No answer was produced.")
    )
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
    g.add_node("analyst", analyst)
    g.add_node("tools", tools)
    g.add_node("finalize", finalize)
    g.add_edge(START, "classify")
    g.add_conditional_edges("classify", route_after_classify, ["smalltalk", "analyst"])
    g.add_edge("smalltalk", "finalize")
    g.add_conditional_edges("analyst", route_after_analyst, ["tools", "analyst", "finalize"])
    g.add_conditional_edges("tools", route_after_tools, ["analyst", "finalize"])
    g.add_edge("finalize", END)
    return g.compile()
