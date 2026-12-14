"""LLM wrapper: Claude, Gemini or local Ollama, with an offline fallback.

Every stage calls ``ask_json(system, prompt, schema, fallback=...)``. The provider is
selected in config.yaml:

* ``auto``      - use Anthropic, then Gemini, then local Ollama, then templates
* ``anthropic`` - Claude only
* ``gemini``    - Gemini only
* ``ollama``    - local Ollama only

Ollama runs on this machine; it does not browse the web. The browser research stage
collects facts and Ollama writes/reviews using those notes. Without an LLM (or when
the call fails) the stage's own template fallback runs.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Callable

from . import config

log = logging.getLogger("reelforge.llm")

_clients: dict[str, object] = {}
_client_errs: dict[str, str] = {}
# (provider, model) pairs that failed permanently (retired, or zero quota) this session
_unusable_models: dict[tuple[str, str | None], str] = {}


def _has_anthropic_credentials() -> bool:
    has_env = config.env("ANTHROPIC_API_KEY") or config.env("ANTHROPIC_AUTH_TOKEN")
    has_profile = (Path.home() / ".config" / "anthropic").exists()
    return bool(has_env or has_profile)


def _has_gemini_credentials() -> bool:
    return bool(config.env("GEMINI_API_KEY") or config.env("GOOGLE_API_KEY"))


def _ollama_cfg() -> dict:
    return config.load().get("llm", {}).get("ollama", {}) or {}


def _ollama_enabled() -> bool:
    return bool(_ollama_cfg().get("enabled", True))


def _ollama_host() -> str:
    return str(_ollama_cfg().get("host") or "http://127.0.0.1:11434").rstrip("/")


def _ollama_model_installed(model: str, installed: list[str]) -> bool:
    return any(name == model or name == f"{model}:latest" or name.startswith(f"{model}:")
               for name in installed)


def _provider() -> str:
    """Resolve auto/anthropic/gemini/ollama to the provider this run should use."""
    configured = str(config.load().get("llm", {}).get("provider", "auto")).lower()
    if configured == "ollama":
        return "ollama" if _ollama_enabled() else "none"
    if configured in ("anthropic", "gemini"):
        return configured
    if configured != "auto":
        log.warning("Unknown llm.provider %r; using auto", configured)
    # Preserve cloud-first behaviour; Ollama is the local fallback when no cloud key exists.
    if _has_anthropic_credentials():
        return "anthropic"
    if _has_gemini_credentials():
        return "gemini"
    if _ollama_enabled():
        return "ollama"
    return "none"


def _model(provider: str) -> str | None:
    cfg = config.load().get("llm", {})
    if provider == "gemini":
        return cfg.get("gemini_model") or "gemini-3.5-flash-lite"
    if provider == "anthropic":
        return cfg.get("model") or "claude-opus-5-5"
    if provider == "ollama":
        return _ollama_cfg().get("model") or "llama3.1:8b"
    return None


def _get_client(provider: str):
    if provider in _clients:
        return _clients[provider]
    if provider in _client_errs:
        return None

    try:
        if provider == "ollama":
            if not _ollama_enabled():
                _client_errs[provider] = "Ollama is disabled in Settings"
                log.warning("Ollama unavailable: %s", _client_errs[provider])
                return None
            import requests

            host = _ollama_host()
            resp = requests.get(f"{host}/api/tags", timeout=5)
            resp.raise_for_status()
            models = [m.get("name") for m in resp.json().get("models", []) if m.get("name")]
            _clients[provider] = {"host": host, "models": models}
            return _clients[provider]

        if provider == "gemini":
            key = config.env("GEMINI_API_KEY") or config.env("GOOGLE_API_KEY")
            if not key:
                _client_errs[provider] = "no credentials (set GEMINI_API_KEY in .env)"
                log.warning("Gemini unavailable, using offline templates: %s", _client_errs[provider])
                return None
            from google import genai

            _clients[provider] = genai.Client(api_key=key)
            return _clients[provider]

        if provider == "anthropic":
            if not _has_anthropic_credentials():
                _client_errs[provider] = (
                    "no credentials (set ANTHROPIC_API_KEY in .env, or run `ant auth login`)"
                )
                log.warning("Claude unavailable, using offline templates: %s", _client_errs[provider])
                return None
            import anthropic

            client = anthropic.Anthropic(max_retries=2, timeout=300)
            if not (config.env("ANTHROPIC_API_KEY") or config.env("ANTHROPIC_AUTH_TOKEN")):
                # Probe a profile once so a broken sign-in is detected up front.
                client.with_options(timeout=20, max_retries=0).models.retrieve(_model(provider))
            _clients[provider] = client
            return client
    except Exception as e:
        _client_errs[provider] = f"{type(e).__name__}: {e}"
        log.warning("%s unavailable, using offline templates: %s", provider, _client_errs[provider])
    return None


def available(provider: str | None = None) -> bool:
    provider = provider or _provider()
    if provider == "none":
        return False
    client = _get_client(provider)
    if client is None:
        return False
    if provider == "ollama":
        model = _model(provider)
        return _ollama_model_installed(model, client.get("models", []))
    return True


def status() -> dict:
    provider = _provider()
    if provider == "none":
        error = ("Ollama is disabled and no cloud API key is configured"
                 if not _ollama_enabled() else "no AI provider configured")
        return {
            "online": False,
            "provider": "none",
            "label": "AI",
            "model": None,
            "error": error,
        }
    ok = _get_client(provider) is not None
    model = _model(provider)
    bad = _unusable_models.get((provider, model))
    error = None if ok else _client_errs.get(provider)
    if provider == "ollama" and ok:
        installed = _clients.get("ollama", {}).get("models", [])
        if not _ollama_model_installed(model, installed):
            ok = False
            error = (f"Ollama model '{model}' is not installed. Run: ollama pull {model}"
                     if installed else "No Ollama models installed. Run: ollama pull llama3.1:8b")
    return {
        "online": ok and not bad,
        "provider": provider,
        "label": {"gemini": "Gemini", "anthropic": "Claude", "ollama": "Ollama"}.get(provider, provider),
        "model": model,
        "error": f"model {bad}" if bad else error,
    }


def reset():
    """Clear cached clients after credentials or provider settings change."""
    _clients.clear()
    _client_errs.clear()
    _unusable_models.clear()


def list_models(provider: str = "gemini") -> dict:
    """List models available to the configured provider for text generation."""
    if provider == "auto":
        provider = _provider()
    if provider not in ("gemini", "anthropic", "ollama"):
        return {"provider": provider, "models": [], "current": None,
                "error": "Configure an AI provider first"}

    client = _get_client(provider)
    if client is None:
        return {"provider": provider, "models": [], "current": _model(provider),
                "error": _client_errs.get(provider) or "Provider is not configured"}

    try:
        found: list[dict] = []
        if provider == "gemini":
            # Exclude non-text/specialised endpoints even if they expose generateContent.
            skip = ("embedding", "imagen", "veo", "tts", "image", "live", "aqa")
            for m in client.models.list():
                mid = (getattr(m, "name", "") or "").removeprefix("models/")
                actions = getattr(m, "supported_actions", None) or []
                if not mid or (actions and "generateContent" not in actions):
                    continue
                if any(part in mid.lower() for part in skip):
                    continue
                found.append({"id": mid, "label": getattr(m, "display_name", None) or mid})
        elif provider == "ollama":
            found = [{"id": name, "label": name} for name in client.get("models", []) if name]
        else:
            for m in client.models.list():
                mid = getattr(m, "id", None)
                if mid:
                    found.append({"id": mid, "label": getattr(m, "display_name", None) or mid})

        found.sort(key=lambda m: m["id"])
        current = _model(provider)
        if current and not any(m["id"] == current for m in found):
            found.insert(0, {"id": current, "label": f"{current} (current)"})
        return {"provider": provider, "models": found, "current": current, "error": None}
    except Exception as e:
        log.error("%s model listing failed: %s", provider, str(e)[:500])
        return {"provider": provider, "models": [], "current": _model(provider),
                "error": f"{type(e).__name__}: {e}"[:500]}


def _validate(value, schema: dict, path: str = "response") -> None:
    """Validate the JSON-Schema subset used by the pipeline's stage schemas."""
    expected = schema.get("type")
    if expected == "object":
        if not isinstance(value, dict):
            raise ValueError(f"{path} must be an object")
        for key in schema.get("required", []):
            if key not in value:
                raise ValueError(f"{path}.{key} is missing")
        for key, child in schema.get("properties", {}).items():
            if key in value:
                _validate(value[key], child, f"{path}.{key}")
    elif expected == "array":
        if not isinstance(value, list):
            raise ValueError(f"{path} must be an array")
        item_schema = schema.get("items")
        if item_schema:
            for i, item in enumerate(value):
                _validate(item, item_schema, f"{path}[{i}]")
    elif expected == "string":
        if not isinstance(value, str):
            raise ValueError(f"{path} must be a string")
    elif expected == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(f"{path} must be an integer")
    elif expected == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f"{path} must be a number")
    elif expected == "boolean":
        if not isinstance(value, bool):
            raise ValueError(f"{path} must be a boolean")

    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path} is not one of {schema['enum']}")


def _anthropic_json(client, system: str, prompt: str, schema: dict, max_tokens: int) -> dict:
    import anthropic

    cfg = config.load()["llm"]
    try:
        resp = client.beta.messages.create(
            model=_model("anthropic"),
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={
                "effort": cfg.get("effort", "medium"),
                "format": {"type": "json_schema", "schema": schema},
            },
            # If a safety classifier declines, the API re-runs on a fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if resp.stop_reason == "refusal":
            raise RuntimeError("Claude declined the request")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError("response truncated at max_tokens")
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        data = json.loads(text)
        _validate(data, schema)
        return data
    except anthropic.AuthenticationError:
        _clients.pop("anthropic", None)
        _client_errs["anthropic"] = "authentication failed"
        raise
    except anthropic.RateLimitError as e:
        log.error("Claude rate limited: %s", e)
        raise
    except anthropic.APIStatusError as e:
        log.error("Claude API error %s: %s", e.status_code, e)
        raise
    except anthropic.APIConnectionError as e:
        log.error("Claude connection error: %s", e)
        raise


def _gemini_json(client, system: str, prompt: str, schema: dict, max_tokens: int) -> dict:
    from google.genai import types

    resp = client.models.generate_content(
        model=_model("gemini"),
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system,
            max_output_tokens=max_tokens,
            response_mime_type="application/json",
            response_json_schema=schema,
        ),
    )
    text = getattr(resp, "text", None)
    if not text:
        raise RuntimeError("Gemini returned no text (the request may have been blocked)")
    data = json.loads(text)
    _validate(data, schema)
    return data


def _ollama_json(client, system: str, prompt: str, schema: dict, max_tokens: int) -> dict:
    import requests

    model = _model("ollama")
    installed = client.get("models", [])
    if not installed:
        raise RuntimeError("No Ollama models installed. Run: ollama pull llama3.1:8b")
    if not _ollama_model_installed(model, installed):
        raise RuntimeError(f"Ollama model '{model}' not found. Run: ollama pull {model}")

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "stream": False,
        "format": schema,
        "options": {"temperature": 0.4, "num_predict": min(max_tokens, 4096)},
    }
    timeout = int(_ollama_cfg().get("timeout_seconds", 300))
    try:
        resp = requests.post(f"{client['host']}/api/chat", json=payload, timeout=timeout)
        resp.raise_for_status()
    except requests.HTTPError as e:
        # Older Ollama versions do not accept a JSON schema in `format`.
        if e.response is None or e.response.status_code != 400:
            raise
        payload["format"] = "json"
        payload["messages"][1]["content"] += (
            "\n\nReturn JSON that matches this schema:\n" + json.dumps(schema)
        )
        resp = requests.post(f"{client['host']}/api/chat", json=payload, timeout=timeout)
        resp.raise_for_status()

    text = (resp.json().get("message") or {}).get("content", "")
    if not text:
        raise RuntimeError("Ollama returned no text")
    data = json.loads(text)
    _validate(data, schema)
    return data


def ask_json(system: str, prompt: str, schema: dict, fallback: Callable[[], dict],
             max_tokens: int = 16000, provider: str | None = None) -> tuple[dict, str]:
    """Return ``(data, source)`` where source is claude, gemini, ollama or offline.

    ``provider`` optionally forces a provider for model-vs-model contests.
    """
    provider = provider or _provider()
    if provider == "none":
        return fallback(), "offline"

    client = _get_client(provider)
    if client is None:
        return fallback(), "offline"

    model = _model(provider)
    if (provider, model) in _unusable_models:
        # Already known to fail; don't send dozens of doomed requests.
        return fallback(), "offline"

    try:
        if provider == "gemini":
            return _gemini_json(client, system, prompt, schema, max_tokens), "gemini"
        if provider == "ollama":
            return _ollama_json(client, system, prompt, schema, max_tokens), "ollama"
        return _anthropic_json(client, system, prompt, schema, max_tokens), "claude"
    except Exception as e:
        status_code = (getattr(e, "status_code", None) or getattr(e, "code", None)
                       or getattr(getattr(e, "response", None), "status_code", None))
        msg = str(e)
        no_quota = status_code == 429 and "limit: 0" in msg
        if status_code == 404 or no_quota:
            reason = ("is retired or unavailable for your account" if status_code == 404
                      else "has no free-tier quota for your account")
            _unusable_models[(provider, model)] = reason
            log.error("%s model '%s' %s. Using offline templates until you pick another model "
                      "in Settings > Model (or restart).", provider, model, reason)
            return fallback(), "offline"
        if status_code in (401, 403) or type(e).__name__ in ("AuthenticationError", "PermissionDenied"):
            _clients.pop(provider, None)
            _client_errs[provider] = f"authentication failed: {e}"[:500]
            log.error("%s authentication failed; switching to offline mode", provider)
        else:
            log.error("%s request failed (%s): %s", provider, type(e).__name__, str(e)[:500])
        return fallback(), "offline"