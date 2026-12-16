from app.core.config import settings
from app.core.llm import create_chat_llm


def test_create_chat_llm_defaults(monkeypatch):
    monkeypatch.setattr(settings, "LLM_ENABLE_THINKING", None)
    monkeypatch.setattr(settings, "LLM_EXTRA_BODY", {})

    llm = create_chat_llm()
    assert llm.model_name == settings.LLM_MODEL
    assert llm.max_tokens == settings.LLM_MAX_TOKENS
    assert llm.request_timeout == float(settings.LLM_TIMEOUT)
    assert llm.streaming is settings.LLM_STREAMING
    assert llm.stream_usage is bool(settings.LLM_STREAMING)
    assert llm.frequency_penalty == settings.LLM_FREQUENCY_PENALTY
    assert llm.max_retries == settings.LLM_MAX_RETRIES
    assert not llm.extra_body


def test_create_chat_llm_overrides_and_extra_body():
    llm = create_chat_llm(
        model="custom-strong-model",
        temperature=0.0,
        max_tokens=64,
        timeout=15,
        streaming=False,
        frequency_penalty=0.05,
        max_retries=0,
        enable_thinking=False,
        extra_body={"top_k": 20},
    )
    assert llm.model_name == "custom-strong-model"
    assert llm.temperature == 0.0
    assert llm.max_tokens == 64
    assert llm.request_timeout == 15.0
    assert llm.streaming is False
    assert llm.frequency_penalty == 0.05
    assert llm.max_retries == 0
    assert llm.extra_body == {
        "top_k": 20,
        "chat_template_kwargs": {"enable_thinking": False},
    }

    llm_effort = create_chat_llm(reasoning_effort="medium")
    assert llm_effort.reasoning_effort == "medium"


def test_get_coder_runner_uses_settings_and_factory():
    from app.agents.coder.runner import DeepAgentsLangGraphRunner, get_coder_runner

    runner = get_coder_runner()
    assert isinstance(runner, DeepAgentsLangGraphRunner)
    llm = runner._get_llm()
    assert llm.model_name == settings.LLM_MODEL


def test_parse_token_amount_shorthand():
    from app.core.config import parse_token_amount

    assert parse_token_amount("1M") == 1_000_000
    assert parse_token_amount("10m") == 10_000_000
    assert parse_token_amount("128K") == 128_000
    assert parse_token_amount("1.5M") == 1_500_000
    assert parse_token_amount("100W") == 1_000_000
    assert parse_token_amount(32768) == 32768


def test_token_tracker_deduplicates_message_ids():
    from langchain_core.messages import AIMessage
    from app.agents.coder.context.token_manager import TokenTracker

    tracker = TokenTracker()
    msg = AIMessage(content="ok", id="msg-dup-1", usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120})
    tracker.record_usage(msg)
    tracker.record_usage(msg)
    assert tracker.total_tokens == 120


def test_create_chat_llm_dual_thinking_profiles(monkeypatch):
    # 1. 云端默认全空时，thinking_mode=True 也不传任何私有参数
    monkeypatch.setattr(settings, "LLM_TEMPERATURE", 0.2)
    monkeypatch.setattr(settings, "LLM_ENABLE_THINKING", None)
    monkeypatch.setattr(settings, "LLM_EXTRA_BODY", {})
    monkeypatch.setattr(settings, "LLM_THINKING_TEMPERATURE", None)
    monkeypatch.setattr(settings, "LLM_THINKING_ENABLE", None)
    monkeypatch.setattr(settings, "LLM_THINKING_EXTRA_BODY", {})

    cloud_llm = create_chat_llm(thinking_mode=True)
    assert cloud_llm.temperature == 0.2
    assert not cloud_llm.extra_body

    # 2. 本地 Qwen4 配置双档后，非思考档与思考档精准切换
    monkeypatch.setattr(settings, "LLM_TEMPERATURE", 0.7)
    monkeypatch.setattr(settings, "LLM_ENABLE_THINKING", False)
    monkeypatch.setattr(settings, "LLM_EXTRA_BODY", {"top_p": 0.8, "presence_penalty": 1.5})
    monkeypatch.setattr(settings, "LLM_THINKING_TEMPERATURE", 1.0)
    monkeypatch.setattr(settings, "LLM_THINKING_ENABLE", True)
    monkeypatch.setattr(settings, "LLM_THINKING_EXTRA_BODY", {"top_p": 0.95, "presence_penalty": 0.0})

    fast_llm = create_chat_llm(thinking_mode=False)
    assert fast_llm.temperature == 0.7
    assert fast_llm.extra_body["top_p"] == 0.8
    assert fast_llm.extra_body["presence_penalty"] == 1.5
    assert fast_llm.extra_body["chat_template_kwargs"] == {"enable_thinking": False}

    think_llm = create_chat_llm(thinking_mode=True)
    assert think_llm.temperature == 1.0
    assert think_llm.extra_body["top_p"] == 0.95
    assert think_llm.extra_body["presence_penalty"] == 0.0
    assert think_llm.extra_body["chat_template_kwargs"] == {"enable_thinking": True}


def test_token_tracker_extracts_cached_tokens():
    from langchain_core.messages import AIMessage
    from app.agents.coder.context.token_manager import TokenTracker

    tracker = TokenTracker()
    m1 = AIMessage(
        content="a",
        id="c1",
        usage_metadata={
            "input_tokens": 1000,
            "output_tokens": 50,
            "total_tokens": 1050,
            "input_token_details": {"cache_read": 800},
        },
    )
    m2 = AIMessage(
        content="b",
        id="c2",
        response_metadata={
            "usage": {
                "prompt_tokens": 500,
                "completion_tokens": 20,
                "total_tokens": 520,
                "prompt_tokens_details": {"cached_tokens": 400},
            }
        },
    )
    tracker.record_usage([m1, m2])
    assert tracker.to_dict() == {
        "prompt_tokens": 1500,
        "cached_tokens": 1200,
        "completion_tokens": 70,
        "total_tokens": 1570,
    }
