"""Chat-model seam. Production talks to Anthropic through the official SDK; tests use
`FakeChatModel`, which replays scripted `anthropic.types.Message` objects offline."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

import anthropic
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage
from pydantic import BaseModel

TextCallback = Callable[[str], Awaitable[None]]


class ChatModel(Protocol):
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
        """One model turn (streamed when `on_text` is given). Returns the final Message."""
        ...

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
        """Structured output call. Returns (parsed or None on refusal, raw message)."""
        ...


class ModelCredentialsError(RuntimeError):
    """The SDK found no credentials, or the API rejected them. Retrying cannot help."""

    def __init__(self) -> None:
        super().__init__(
            "no valid Anthropic credentials; set ANTHROPIC_API_KEY in .env and restart the API"
        )


def model_error_reason(exc: BaseException) -> str:
    """What to tell the user about a failed model call: the fix when it is known."""
    return str(exc) if isinstance(exc, ModelCredentialsError) else exc.__class__.__name__


@contextmanager
def _credentials_errors() -> Iterator[None]:
    try:
        yield
    except anthropic.AuthenticationError as exc:
        raise ModelCredentialsError() from exc
    except TypeError as exc:
        # the SDK raises a bare TypeError when its credential chain resolves nothing
        if "authentication method" in str(exc):
            raise ModelCredentialsError() from exc
        raise


class AnthropicChatModel:
    def __init__(self, *, api_key: str | None, timeout_s: float, max_retries: int) -> None:
        # Without a key the SDK falls back to its own credential chain (env, profiles).
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key, timeout=timeout_s, max_retries=max_retries
        )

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
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": messages,
            "output_config": {"effort": effort},
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = {"type": "auto"}
        with _credentials_errors():
            async with self._client.messages.stream(**kwargs) as stream:
                async for event in stream:
                    if event.type == "text" and on_text is not None:
                        await on_text(event.text)
                return await stream.get_final_message()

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
        with _credentials_errors():
            resp = await self._client.messages.parse(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=messages,  # type: ignore[arg-type]
                output_format=output_format,
                output_config={"effort": effort},  # type: ignore[typeddict-item]
            )
        if resp.stop_reason == "refusal":
            return None, resp
        return resp.parsed_output, resp


# --------------------------------------------------------------------------- fakes


def fake_message(
    content: Sequence[Any],
    *,
    stop_reason: str = "end_turn",
    model: str = "fake-model",
    input_tokens: int = 100,
    output_tokens: int = 20,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> Message:
    return Message(
        id="msg_fake",
        type="message",
        role="assistant",
        model=model,
        content=list(content),
        stop_reason=stop_reason,  # type: ignore[arg-type]
        stop_sequence=None,
        usage=Usage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_input_tokens=cache_read_tokens,
            cache_creation_input_tokens=cache_write_tokens,
        ),
    )


def text(t: str) -> TextBlock:
    return TextBlock(type="text", text=t)


_tool_counter = 0


def tool_use(name: str, input: dict[str, Any], id: str | None = None) -> ToolUseBlock:
    global _tool_counter
    _tool_counter += 1
    return ToolUseBlock(
        type="tool_use", id=id or f"toolu_fake_{_tool_counter}", name=name, input=input
    )


ScriptStep = Message | Callable[[list[dict[str, Any]]], Message]


@dataclass
class FakeChatModel:
    """Replays scripted turns. Each `complete` pops the next step; a callable step
    receives the messages so a test can build the reply from earlier tool results."""

    script: list[ScriptStep] = field(default_factory=list)
    parse_results: list[BaseModel] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)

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
        self.calls.append(
            {
                "kind": "complete",
                "model": model,
                "system": system,
                "tools": tools,
                "messages": list(messages),
                "max_tokens": max_tokens,
                "effort": effort,
            }
        )
        if not self.script:
            raise AssertionError("FakeChatModel script exhausted")
        step = self.script.pop(0)
        msg = step(messages) if callable(step) else step
        if msg.model == "fake-model":  # report the model that was asked, as the API does
            msg = msg.model_copy(update={"model": model})
        if on_text is not None:
            for block in msg.content:
                if block.type == "text":
                    await on_text(block.text)
        return msg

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
        self.calls.append(
            {
                "kind": "parse",
                "model": model,
                "system": system,
                "messages": list(messages),
                "max_tokens": max_tokens,
                "effort": effort,
            }
        )
        result = self.parse_results.pop(0) if self.parse_results else None
        if result is not None and not isinstance(result, output_format):
            raise AssertionError(f"scripted parse result is not a {output_format.__name__}")
        return result, fake_message([text(result.model_dump_json() if result else "")], model=model)
