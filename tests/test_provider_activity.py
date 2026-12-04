from core import llm


def test_provider_status_returns_to_sleep_after_success_and_failure(monkeypatch):
    events = []
    monkeypatch.setattr(llm, '_provider_listener', events.append)
    # Preserve the real model allowlist while avoiding disk/config dependencies;
    # chat_raw must reject models not explicitly approved for free-tier use.
    config = llm.load_config(refresh=True)
    monkeypatch.setattr(llm, 'load_config', lambda: config)
    monkeypatch.setattr(llm, '_gemini_chat', lambda *args: {'content': 'done'})
    assert llm.chat_raw([{'role': 'user', 'content': 'hello'}])['content'] == 'done'
    assert events == ['gemini', 'sleep']
    events.clear()
    def fail(*args):
        raise llm.LLMUnavailable('offline')
    monkeypatch.setattr(llm, '_gemini_chat', fail)
    try:
        llm.chat_raw([{'role': 'user', 'content': 'hello'}])
    except llm.LLMUnavailable:
        pass
    assert events == ['gemini', 'sleep']



def test_nested_task_budget_does_not_reset_usage():
    import pytest
    from core import providers
    cfg = {"cloud_limits": {"requests_per_task": 1}}
    with providers.task_budget():
        providers.reserve("gemini", cfg)
        with providers.task_budget():
            with pytest.raises(providers.BudgetExceeded):
                providers.reserve("gemini", cfg)
