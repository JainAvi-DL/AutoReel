from reelforge import llm, orchestrator


def test_contest_requires_two_available_providers(monkeypatch):
    cfg = {"llm": {"contest": {"enabled": True, "providers": ["gemini", "ollama"]}}}
    monkeypatch.setattr(orchestrator.llm, "available", lambda provider: provider == "gemini")
    assert orchestrator._contest_providers(cfg) == ["gemini"]

    monkeypatch.setattr(orchestrator.llm, "available", lambda provider: True)
    assert orchestrator._contest_providers(cfg) == ["gemini", "ollama"]


def test_contest_can_be_disabled(monkeypatch):
    cfg = {"llm": {"contest": {"enabled": False, "providers": ["gemini", "ollama"]}}}
    monkeypatch.setattr(orchestrator.llm, "available", lambda provider: True)
    assert orchestrator._contest_providers(cfg) == []


def test_contest_judge_falls_back_to_available_provider(monkeypatch):
    cfg = {"llm": {"contest": {"judge": "auto", "providers": ["gemini", "ollama"]}}}
    monkeypatch.setattr(orchestrator.llm, "_provider", lambda: "gemini")
    monkeypatch.setattr(orchestrator.llm, "available", lambda provider: provider == "ollama")
    assert orchestrator._contest_judge(cfg) == "ollama"


def test_role_provider_uses_configured_available_provider(monkeypatch):
    cfg = {"llm": {"routing": {"script": "ollama", "critic": "gemini"}}}
    monkeypatch.setattr(orchestrator.llm, "available", lambda provider: True)
    assert orchestrator._role_provider(cfg, "script") == "ollama"
    assert orchestrator._role_provider(cfg, "critic") == "gemini"


def test_role_provider_auto_or_unavailable_returns_none(monkeypatch):
    monkeypatch.setattr(orchestrator.llm, "available", lambda provider: False)
    assert orchestrator._role_provider({"llm": {"routing": {"script": "auto"}}}, "script") is None
    assert orchestrator._role_provider({"llm": {"routing": {"script": "ollama"}}}, "script") is None


def test_ask_json_can_force_provider(monkeypatch):
    llm.reset()
    monkeypatch.setattr(llm, "_provider", lambda: "gemini")
    monkeypatch.setattr(llm, "_get_client", lambda provider: object())
    monkeypatch.setattr(llm, "_model", lambda provider: "test-model")
    monkeypatch.setattr(
        llm,
        "_ollama_json",
        lambda client, system, prompt, schema, max_tokens: {"winner": "ollama"},
    )
    monkeypatch.setattr(
        llm,
        "_gemini_json",
        lambda client, system, prompt, schema, max_tokens: {"winner": "gemini"},
    )

    data, source = llm.ask_json(
        "system",
        "prompt",
        {"type": "object", "properties": {}, "required": []},
        fallback=lambda: {"offline": True},
        provider="ollama",
    )

    assert source == "ollama"
    assert data == {"winner": "ollama"}


class FakeCtx:
    def __init__(self):
        self.cfg = {"critic": {"min_score": 70}}
        self.stage = ""
        self.steps = []
        self.logs = []

    def step(self, *args, **kwargs):
        self.steps.append((args, kwargs))

    def progress(self, *args, **kwargs):
        pass

    def log(self, *args, **kwargs):
        self.logs.append((args, kwargs))

    def partial(self, *args, **kwargs):
        pass


def test_draft_records_provider_and_uses_requested_judge(monkeypatch):
    ctx = FakeCtx()
    topic = {"topic": "AI"}
    candidates = []
    fake_script = {
        "hook": "A hook",
        "hook_on_screen": "A hook",
        "hook_style": "question",
        "scenes": [],
        "cta": "Follow",
        "loop_line": "",
    }
    review = {"overall": 82, "verdict": "approve", "predicted_views": "1k", "fixes": []}
    seen = {}

    def fake_write(ctx, topic, feedback=None, previous=None, provider=None, failover=None):
        seen["writer"] = provider
        return fake_script, provider

    def fake_review(ctx, topic, script, insights, provider=None):
        seen["judge"] = provider
        return review, provider

    monkeypatch.setattr(orchestrator.script, "write", fake_write)
    monkeypatch.setattr(orchestrator.script, "word_count", lambda script: 10)
    monkeypatch.setattr(orchestrator.critic, "review", fake_review)

    sc, src, result, csrc, ok = orchestrator._draft(
        ctx, topic, 0, 1, 0, "gemini", "ollama", {}, candidates)

    assert seen == {"writer": "gemini", "judge": "ollama"}
    assert ok is True
    assert candidates[0]["provider"] == "gemini"
    assert candidates[0]["review"]["overall"] == 82