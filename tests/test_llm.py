import json
from types import SimpleNamespace

import pytest

from reelforge import llm


@pytest.fixture(autouse=True)
def clear_cached_clients():
    llm.reset()
    yield
    llm.reset()


def test_auto_provider_uses_gemini_when_only_google_key_exists(monkeypatch):
    monkeypatch.setattr(llm.config, "load", lambda: {"llm": {"provider": "auto"}})
    monkeypatch.setattr(llm, "_has_anthropic_credentials", lambda: False)
    monkeypatch.setattr(llm, "_has_gemini_credentials", lambda: True)

    assert llm._provider() == "gemini"


def test_auto_provider_prefers_anthropic_when_both_keys_exist(monkeypatch):
    monkeypatch.setattr(llm.config, "load", lambda: {"llm": {"provider": "auto"}})
    monkeypatch.setattr(llm, "_has_anthropic_credentials", lambda: True)
    monkeypatch.setattr(llm, "_has_gemini_credentials", lambda: True)

    assert llm._provider() == "anthropic"


def test_explicit_gemini_provider_does_not_require_anthropic(monkeypatch):
    monkeypatch.setattr(llm.config, "load", lambda: {"llm": {"provider": "gemini"}})
    monkeypatch.setattr(llm, "_has_anthropic_credentials", lambda: False)
    monkeypatch.setattr(llm, "_has_gemini_credentials", lambda: False)

    assert llm._provider() == "gemini"


def test_status_reports_active_gemini_model(monkeypatch):
    monkeypatch.setattr(llm, "_provider", lambda: "gemini")
    monkeypatch.setattr(llm, "_get_client", lambda provider: object())
    monkeypatch.setattr(llm, "_model", lambda provider: "gemini-2.5-flash")

    assert llm.status() == {
        "online": True,
        "provider": "gemini",
        "label": "Gemini",
        "model": "gemini-2.5-flash",
        "error": None,
    }


def test_no_provider_uses_stage_fallback(monkeypatch):
    monkeypatch.setattr(llm, "_provider", lambda: "none")

    data, source = llm.ask_json(
        "system",
        "prompt",
        {"type": "object", "properties": {}, "required": []},
        fallback=lambda: {"offline": True},
    )

    assert source == "offline"
    assert data == {"offline": True}


class FakeGeminiModels:
    def __init__(self, text):
        self.text = text
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(text=self.text)


class FakeGeminiClient:
    def __init__(self, text):
        self.models = FakeGeminiModels(text)


def test_gemini_json_uses_schema_and_model(monkeypatch):
    schema = {
        "type": "object",
        "properties": {
            "topic": {"type": "string"},
            "score": {"type": "integer"},
        },
        "required": ["topic", "score"],
        "additionalProperties": False,
    }
    client = FakeGeminiClient(json.dumps({"topic": "AI", "score": 80}))
    monkeypatch.setattr(
        llm.config,
        "load",
        lambda: {"llm": {"provider": "gemini", "gemini_model": "gemini-2.5-flash"}},
    )

    data = llm._gemini_json(client, "Be helpful", "Write a topic", schema, 1000)

    assert data == {"topic": "AI", "score": 80}
    call = client.models.calls[0]
    assert call["model"] == "gemini-2.5-flash"
    assert call["contents"] == "Write a topic"
    assert call["config"].response_mime_type == "application/json"
    assert call["config"].response_json_schema == schema
    assert call["config"].system_instruction == "Be helpful"


def test_invalid_gemini_json_falls_back_to_offline(monkeypatch):
    client = FakeGeminiClient("not valid json")
    monkeypatch.setattr(llm, "_provider", lambda: "gemini")
    monkeypatch.setattr(llm, "_get_client", lambda provider: client)
    monkeypatch.setattr(
        llm.config,
        "load",
        lambda: {"llm": {"provider": "gemini", "gemini_model": "gemini-2.5-flash"}},
    )

    data, source = llm.ask_json(
        "system",
        "prompt",
        {"type": "object", "properties": {}, "required": []},
        fallback=lambda: {"offline": True},
        failover=False,  # this test is about Gemini alone; failover has its own tests
    )

    assert source == "offline"
    assert data == {"offline": True}


def test_gemini_model_list_filters_non_text_models(monkeypatch):
    models = [
        SimpleNamespace(
            name="models/gemini-2.5-flash",
            display_name="Gemini 2.5 Flash",
            supported_actions=["generateContent"],
        ),
        SimpleNamespace(
            name="models/embedding-001",
            display_name="Embedding",
            supported_actions=["embedContent"],
        ),
        SimpleNamespace(
            name="models/gemini-2.5-flash-tts",
            display_name="Gemini TTS",
            supported_actions=["generateContent"],
        ),
    ]
    client = SimpleNamespace(models=SimpleNamespace(list=lambda: models))
    monkeypatch.setattr(llm, "_get_client", lambda provider: client)
    monkeypatch.setattr(llm, "_model", lambda provider: "gemini-2.5-flash")

    result = llm.list_models("gemini")

    assert result["error"] is None
    assert result["current"] == "gemini-2.5-flash"
    assert result["models"] == [
        {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash"}
    ]


def test_model_list_surfaces_provider_errors(monkeypatch):
    class FailingModels:
        def list(self):
            raise RuntimeError("API key not valid")

    client = SimpleNamespace(models=FailingModels())
    monkeypatch.setattr(llm, "_get_client", lambda provider: client)
    monkeypatch.setattr(llm, "_model", lambda provider: "gemini-2.5-flash")

    result = llm.list_models("gemini")

    assert result["models"] == []
    assert "API key not valid" in result["error"]

class QuotaError(Exception):
    status_code = 429

    def __str__(self):
        return "429 RESOURCE_EXHAUSTED limit: 0, model: gemini-4-neon"


def test_zero_quota_model_is_skipped_after_first_failure(monkeypatch):
    calls = []

    def boom(*args, **kwargs):
        calls.append(1)
        raise QuotaError()

    monkeypatch.setattr(llm, "_provider", lambda: "gemini")
    monkeypatch.setattr(llm, "_get_client", lambda provider: object())
    monkeypatch.setattr(llm, "_model", lambda provider: "gemini-4-neon")
    monkeypatch.setattr(llm, "_gemini_json", boom)
    schema = {"type": "object", "properties": {}, "required": []}

    first = llm.ask_json("s", "p", schema, fallback=lambda: {"offline": True}, failover=False)
    second = llm.ask_json("s", "p", schema, fallback=lambda: {"offline": True}, failover=False)

    assert first == ({"offline": True}, "offline")
    assert second == ({"offline": True}, "offline")
    assert len(calls) == 1  # second call never reached the API
    assert llm.status()["online"] is False
