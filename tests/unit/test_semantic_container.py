"""build_retriever falls back to keyword retrieval instead of failing the app."""

from __future__ import annotations

import logging

import pytest

from analyst.config import Settings
from analyst.container import build_retriever
from analyst.semantic import KeywordRetriever, load_semantic_layer


def test_falls_back_when_the_database_is_unreachable(caplog: pytest.LogCaptureFixture) -> None:
    settings = Settings(
        embedding_backend="hash",
        appstate_dsn="postgresql://postgres:postgres@127.0.0.1:1/appstate?connect_timeout=2",
    )
    layer = load_semantic_layer(settings.semantic_layer_path)
    with caplog.at_level(logging.WARNING, logger="analyst.container"):
        retriever = build_retriever(settings, layer)
    assert isinstance(retriever, KeywordRetriever)
    assert "keyword retrieval" in caplog.text


def test_falls_back_when_the_embedding_model_cannot_load(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise ValueError("Could not load model")

    monkeypatch.setattr("analyst.semantic.embeddings.FastEmbedEmbedder.__init__", broken)
    settings = Settings(embedding_backend="fastembed")
    layer = load_semantic_layer(settings.semantic_layer_path)
    with caplog.at_level(logging.WARNING, logger="analyst.container"):
        retriever = build_retriever(settings, layer)
    assert isinstance(retriever, KeywordRetriever)
    assert "Could not load model" in caplog.text
