"""Run the real API app offline, for working on the web UI without an Anthropic key.

    uv run python -m tests.support.demo_server 8010

It reads the compose warehouse (localhost:5433) as the two agent roles, so SQL, role
isolation and row-level security are real; the model is the scripted `DemoChatModel` and
run history lives in memory (the compose app-state database is not touched). Then:

    cd web; $env:API_TARGET="http://127.0.0.1:8010"; $env:WEB_PORT="5180"; npm run dev
"""

from __future__ import annotations

import asyncio
import sys

import uvicorn

from analyst.api.app import create_app
from analyst.appstate import InMemoryStore
from analyst.config import Settings
from analyst.container import Container, build_container
from analyst.semantic import KeywordRetriever, load_semantic_layer
from tests.support.demo_model import DemoChatModel


def build_demo_container() -> Container:
    settings = Settings(_env_file=None, anthropic_api_key=None)  # type: ignore[call-arg]
    layer = load_semantic_layer(settings.semantic_layer_path)
    return build_container(
        settings,
        llm=DemoChatModel(),
        store=InMemoryStore(),
        retriever=KeywordRetriever(layer),
    )


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8010
    if port == 8000:
        raise SystemExit("port 8000 belongs to the compose stack")
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    uvicorn.run(create_app(build_demo_container), host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
