"""Provider wiring regressions; no external inference or credentials required."""
import json
from types import SimpleNamespace

import pytest

from core import intent, llm, providers


def test_fresh_install_models_are_permitted(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "CONFIG_PATH", tmp_path / "llm.json")
    monkeypatch.setattr(llm, "_cfg_cache", None)
    for env in llm._ENV.values():
        monkeypatch.delenv(env, raising=False)
    cfg = llm.load_config()
    for role in ("text", "fast", "tool", "code"):
        assert llm.model_for(role, cfg, provider="gemini") in cfg["verified_free_models"]


def test_model_environment_overrides_reach_provider(tmp_path, monkeypatch):
    path = tmp_path / "llm.json"
    path.write_text(json.dumps({"backend": "gemini", "providers": {
        "gemini": {"text_model": "old-gemini"},
    }}), encoding="utf-8")
    monkeypatch.setattr(llm, "CONFIG_PATH", path)
    monkeypatch.setattr(llm, "_cfg_cache", None)
    monkeypatch.delenv("MARK_LLM_BACKEND", raising=False)
    monkeypatch.setenv("MARK_TEXT_MODEL", "new-primary")
    monkeypatch.setenv("MARK_VISION_MODEL", "new-vision")
    cfg = llm.load_config()
    assert llm.model_for("text", cfg, provider="gemini") == "new-primary"
    assert llm.model_for("vision", cfg, provider="gemini") == "new-vision"


def test_configured_credential_environment_is_used(monkeypatch):
    monkeypatch.setenv("MARK_TEST_PROVIDER_KEY", "test-credential")
    monkeypatch.setattr("core.secrets.get_secret", lambda _: "fallback-credential")
    cfg = {"providers": {"gemini": {"api_key_env": "MARK_TEST_PROVIDER_KEY"}}}
    assert providers.credential_for("gemini", cfg) == "test-credential"
    cfg["providers"]["gemini"]["api_key_env"] = "literal-credential"
    assert providers.credential_for("gemini", cfg) == "fallback-credential"


def test_tool_turn_keeps_cancellation_callback(monkeypatch):
    monkeypatch.setattr(llm, "load_config", lambda: {"free_tier_only": False})
    seen = []
    def request(*args):
        seen.append(args[-1])
        return {"content": "ok"}
    monkeypatch.setattr(llm, "_gemini_chat", request)
    cancelled = lambda: False
    llm.chat_raw([{"role": "user", "content": "check status"}],
                 tools=[{"type": "function"}], cancelled=cancelled, provider_override="gemini")
    assert seen == [cancelled]


def test_gemini_generate_uses_shared_request_budget(monkeypatch):
    monkeypatch.setattr(llm, "load_config", lambda: {
        "backend": "gemini", "free_tier_only": False, "max_response_tokens": 23,
    })
    calls = []
    def request(*args):
        calls.append(args)
        return {"content": "ok"}
    monkeypatch.setattr(llm, "_gemini_chat", request)
    assert llm.generate("hello", max_tokens=999) == "ok"
    assert calls[0][4] == 23


def test_gemini_adapter_enforces_context_limit(monkeypatch):
    monkeypatch.setattr(llm, "load_config", lambda: {
        "backend": "gemini", "free_tier_only": False, "max_text_context_bytes": 20,
    })
    monkeypatch.setattr(llm, "_gemini_chat", lambda *args: pytest.fail("oversized request sent"))
    with pytest.raises(llm.LLMUnavailable, match="context budget"):
        llm.Client().models.generate_content(contents="too much text for this context limit")


def test_content_adapter_preserves_json_mode(monkeypatch):
    seen = []
    monkeypatch.setattr(llm, "chat_raw", lambda *args, **kwargs: seen.append(kwargs) or {"content": "{}"})
    assert llm.Client().models.generate_content(contents="JSON", config={"response_mime_type": "application/json"}).text == "{}"
    assert seen[0]["json_mode"] is True


def test_gemini_memory_role_uses_its_configured_model(monkeypatch):
    from google import genai
    cfg = {"free_tier_only": True, "verified_free_models": ["memory-model"],
           "gemini": {"text_model": "text-model", "memory_model": "memory-model"}}
    monkeypatch.setattr(llm, "load_config", lambda: cfg)
    monkeypatch.setattr(providers, "credential_for", lambda *args: "test-key")
    monkeypatch.setattr(providers, "client_for", lambda *args: None)
    calls = []
    def generate(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(text="ok")
    monkeypatch.setattr(genai, "Client", lambda **kwargs: SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    assert llm.generate("summarize", role="memory") == "ok"
    assert calls[0]["model"] == "memory-model"


@pytest.mark.parametrize("text,expected", [
    ("Mark, please open notepad", ("open_app", {"app_name": "notepad"})),
    ("Notepad open karo", ("open_app", {"app_name": "notepad"})),
    ("calculator khol do", ("open_app", {"app_name": "calculator"})),
    ("Hey Mark, volume up please", ("computer_settings", {"action": "volume_up"})),
    ("MARK status", ("runtime_status", {})),
    ("Mark ka status", ("runtime_status", {})),
])
def test_complete_local_commands_accept_wake_word_and_hinglish(text, expected):
    assert intent.match_local_command(text) == expected
    assert intent.match_local_command(text + " and delete a file") is None
