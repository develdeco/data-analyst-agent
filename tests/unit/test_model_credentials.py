"""Missing or rejected credentials end a run with the fix, not with "try again"."""

from __future__ import annotations

from typing import Any

import anthropic
import httpx2
import pytest
from pydantic import BaseModel

from analyst.agent.llm import (
    AnthropicChatModel,
    FakeChatModel,
    ModelCredentialsError,
    model_error_reason,
)
from analyst.agent.prompts import model_failure_reply
from analyst.domain import Role
from tests.fakes import FakeWarehouse
from tests.unit.test_agent_graph import data_q, make_service

NO_CREDENTIALS = TypeError(
    '"Could not resolve authentication method. Expected one of api_key, auth_token, or '
    'credentials to be set."'
)
REJECTED = anthropic.AuthenticationError(
    "invalid x-api-key",
    response=httpx2.Response(401, request=httpx2.Request("POST", "https://api.invalid/v1")),
    body=None,
)


class Out(BaseModel):
    x: int = 0


def raising_model(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> AnthropicChatModel:
    model = AnthropicChatModel(api_key="not-a-real-key", timeout_s=1, max_retries=0)

    async def fail(**_: Any) -> Any:
        raise exc

    monkeypatch.setattr(model._client.messages, "parse", fail)
    return model


async def parse(model: AnthropicChatModel) -> None:
    await model.parse(
        model="m", system="s", messages=[], output_format=Out, max_tokens=1, effort="low"
    )


@pytest.mark.parametrize("exc", [NO_CREDENTIALS, REJECTED], ids=["none", "rejected"])
async def test_credential_failures_become_one_error(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    with pytest.raises(ModelCredentialsError):
        await parse(raising_model(monkeypatch, exc))


async def test_other_type_errors_are_not_mistaken_for_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(TypeError, match="unexpected keyword"):
        await parse(raising_model(monkeypatch, TypeError("unexpected keyword argument")))


def test_the_reason_names_the_fix_only_when_it_is_known() -> None:
    assert "ANTHROPIC_API_KEY" in model_error_reason(ModelCredentialsError())
    assert model_error_reason(ValueError("details")) == "ValueError"


async def test_a_question_without_credentials_says_how_to_fix_it() -> None:
    def no_credentials(_: list[dict[str, Any]]) -> Any:
        raise ModelCredentialsError()

    llm = FakeChatModel(script=[no_credentials], parse_results=[data_q()])
    summary, _ = await make_service(llm, FakeWarehouse()).run_ask(
        question="How many accounts?", role=Role.FINANCE
    )
    assert summary.status == "error"
    assert summary.answer is not None
    text = summary.answer.answer_markdown
    assert text == model_failure_reply(ModelCredentialsError())
    assert "ANTHROPIC_API_KEY" in text
    assert "try again" not in text.lower()
