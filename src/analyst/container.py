"""Composition root: builds every dependency from settings. Tests pass fakes in."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from analyst.agent.llm import AnthropicChatModel, ChatModel
from analyst.agent.service import AnalystService
from analyst.appstate.store import AppStore, PostgresStore
from analyst.config import Settings, get_settings
from analyst.domain import Role
from analyst.semantic import KeywordRetriever, SemanticLayer, SemanticRetriever, load_semantic_layer
from analyst.semantic.hybrid import HybridRetriever
from analyst.tracing import Tracer, create_tracer
from analyst.warehouse.base import Warehouse

log = logging.getLogger(__name__)


@dataclass
class Container:
    settings: Settings
    layer: SemanticLayer
    warehouse: Warehouse
    store: AppStore
    retriever: SemanticRetriever
    llm: ChatModel
    tracer: Tracer
    service: AnalystService
    # Shown in the UI when the model is not the real one (the offline demo server).
    model_notice: str | None = None

    def close(self) -> None:
        self.warehouse.close()
        close_retriever = getattr(self.retriever, "close", None)
        if callable(close_retriever):
            close_retriever()
        close = getattr(self.store, "close", None)
        if callable(close):
            close()
        # Bounded flush of pending traces at shutdown; per-run flushes never block.
        shutdown = getattr(self.tracer, "shutdown", None)
        if callable(shutdown):
            shutdown()
        else:
            self.tracer.flush()


def build_retriever(settings: Settings, layer: SemanticLayer) -> SemanticRetriever:
    """Hybrid (embeddings + lexical) retrieval; keyword retrieval if it cannot start."""
    try:
        return HybridRetriever.create(settings, layer)
    except Exception as exc:  # embedding model or app-state database unavailable
        log.warning("hybrid retrieval unavailable, using keyword retrieval: %s", exc)
        return KeywordRetriever(layer)


def build_tracer(settings: Settings) -> Tracer:
    """Langfuse tracer when both keys are set, else the no-op."""
    return create_tracer(settings)


def build_container(
    settings: Settings | None = None,
    *,
    llm: ChatModel | None = None,
    warehouse: Warehouse | None = None,
    store: AppStore | None = None,
    retriever: SemanticRetriever | None = None,
    tracer: Tracer | None = None,
    model_notice: str | None = None,
) -> Container:
    s = settings or get_settings()
    layer = load_semantic_layer(s.semantic_layer_path)
    if warehouse is None:
        from analyst.warehouse.postgres import PostgresWarehouse

        warehouse = PostgresWarehouse(
            {Role.FINANCE: s.warehouse_finance_dsn, Role.REGIONAL_EMEA: s.warehouse_regional_dsn}
        )
    if store is None:
        pg_store = PostgresStore(s.appstate_dsn)
        pg_store.migrate()
        store = pg_store
    retriever = retriever or build_retriever(s, layer)
    if llm is None:
        key = s.anthropic_api_key.get_secret_value() if s.anthropic_api_key else None
        llm = AnthropicChatModel(
            api_key=key, timeout_s=s.llm_timeout_s, max_retries=s.llm_max_retries
        )
    tracer = tracer or build_tracer(s)
    service = AnalystService(
        settings=s,
        llm=llm,
        warehouse=warehouse,
        layer=layer,
        retriever=retriever,
        store=store,
        tracer=tracer,
    )
    return Container(
        settings=s,
        layer=layer,
        warehouse=warehouse,
        store=store,
        retriever=retriever,
        llm=llm,
        tracer=tracer,
        service=service,
        model_notice=model_notice,
    )
