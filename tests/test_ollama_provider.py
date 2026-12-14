import json

import pytest
import requests

from reelforge import llm


def test_auto_provider_uses_ollama_when_no_cloud_keys(monkeypatch):
    monkeypatch.setattr(
        llm.config,
        "load",
        lambda: {"llm": {"provider": "auto", "ollama": {"enabled": True}}},
    )
    monkeypatch.setattr(llm, "_has_anthropic_credentials", lambda: False)
    monkeypatch.setattr(llm, "_has_gemini_credentials", lambda: False)

    assert llm._provider() == "ollama"


def test_ollama_disabled_falls_back_to_no_provider(monkeypatch):
    monkeypatch.setattr(
        llm.config,
        "load",
        lambda: {"llm": {"provider": "auto", "ollama": {"enabled": False}}},
    )
    monkeypatch.setattr(llm, "_has_anthropic_credentials", lambda: False)
    monkeypatch.setattr(llm, "_has_gemini_credentials", lambda: False)

    assert llm._provider() == "none"


def test_explicit_ollama_provider_requires_toggle(monkeypatch):
    monkeypatch.setattr(
        llm.config,
        "load",
        lambda: {"llm": {"provider": "ollama", "ollama": {"enabled": False}}},
    )

    assert llm._provider() == "none"


def test_ollama_json_uses_local_chat_api(monkeypatch):
    captured = {}

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"message": {"content": json.dumps({"topic": "AI", "score": 80})}}

    def fake_post(url, json, timeout):
        captured["url"] = url
        captured["payload"] = json
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(
        llm.config,
        "load",
        lambda: {"llm": {"ollama": {"model": "llama3.1:8b", "timeout_seconds": 12}}},
    )
    client = {"host": "http://127.0.0.1:11434", "models": ["llama3.1:8b"]}
    schema = {
        "type": "object",
        "properties": {"topic": {"type": "string"}, "score": {"type": "integer"}},
        "required": ["topic", "score"],
    }

    data = llm._ollama_json(client, "Be helpful", "Write a topic", schema, 1000)

    assert data == {"topic": "AI", "score": 80}
    assert captured["url"] == "http://127.0.0.1:11434/api/chat"
    assert captured["payload"]["model"] == "llama3.1:8b"
    assert captured["payload"]["stream"] is False
    assert captured["payload"]["format"] == schema
    assert captured["timeout"] == 12


def test_ollama_json_requires_installed_model(monkeypatch):
    monkeypatch.setattr(
        llm.config,
        "load",
        lambda: {"llm": {"ollama": {"model": "llama3.1:8b"}}},
    )
    client = {"host": "http://127.0.0.1:11434", "models": []}

    with pytest.raises(RuntimeError, match="ollama pull"):
        llm._ollama_json(client, "system", "prompt", {"type": "object"}, 100)


def test_ask_json_reports_ollama_source(monkeypatch):
    monkeypatch.setattr(llm, "_provider", lambda: "ollama")
    monkeypatch.setattr(llm, "_get_client", lambda provider: object())
    monkeypatch.setattr(llm, "_model", lambda provider: "llama3.1:8b")
    monkeypatch.setattr(
        llm,
        "_ollama_json",
        lambda client, system, prompt, schema, max_tokens: {"topic": "Local AI"},
    )

    data, source = llm.ask_json(
        "system",
        "prompt",
        {"type": "object", "properties": {}, "required": []},
        fallback=lambda: {"offline": True},
    )

    assert data == {"topic": "Local AI"}
    assert source == "ollama"


def test_list_models_for_ollama(monkeypatch):
    client = {"host": "http://127.0.0.1:11434", "models": ["qwen2.5:7b", "llama3.1:8b"]}
    monkeypatch.setattr(llm, "_get_client", lambda provider: client)
    monkeypatch.setattr(llm, "_model", lambda provider: "llama3.1:8b")

    result = llm.list_models("ollama")

    assert result["error"] is None
    assert result["models"] == [
        {"id": "llama3.1:8b", "label": "llama3.1:8b"},
        {"id": "qwen2.5:7b", "label": "qwen2.5:7b"},
    ]


def test_status_reports_missing_ollama_model(monkeypatch):
    monkeypatch.setattr(llm, "_provider", lambda: "ollama")
    monkeypatch.setattr(
        llm,
        "_get_client",
        lambda provider: {"host": "http://127.0.0.1:11434", "models": []},
    )
    monkeypatch.setattr(llm, "_model", lambda provider: "llama3.1:8b")

    status = llm.status()

    assert status["online"] is False
    assert "ollama pull" in status["error"]


def test_available_ollama_requires_installed_model(monkeypatch):
    monkeypatch.setattr(llm, "_model", lambda provider: "llama3.1:8b")
    monkeypatch.setattr(
        llm,
        "_get_client",
        lambda provider: {"host": "http://127.0.0.1:11434", "models": []},
    )
    assert llm.available("ollama") is False

    monkeypatch.setattr(
        llm,
        "_get_client",
        lambda provider: {"host": "http://127.0.0.1:11434", "models": ["llama3.1:8b"]},
    )
    assert llm.available("ollama") is True