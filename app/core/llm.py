"""
llm.py - 统一 ChatOpenAI 大模型工厂函数
"""
from __future__ import annotations

from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI

from app.core.config import settings


def is_valid_api_key(api_key: str | None) -> bool:
    """校验 API Key 非空且非模板占位符"""
    cleaned = (api_key or "").strip()
    return bool(cleaned) and "placeholder" not in cleaned and "your_" not in cleaned


def _is_anthropic_base_url(url: str) -> bool:
    normalized = (url or "").strip().rstrip("/").lower()
    return normalized.endswith("/anthropic") or "api.anthropic.com" in normalized


def create_chat_llm(
    *,
    model: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    timeout: int | float | None = None,
    streaming: bool | None = None,
    frequency_penalty: float | None = None,
    reasoning_effort: str | None = None,
    max_retries: int | None = None,
    enable_thinking: bool | None = None,
    extra_body: dict[str, Any] | None = None,
    thinking_mode: bool = False,
    api_key: str | None = None,
    base_url: str | None = None,
) -> BaseChatModel:
    """
    统一大模型工厂函数：自动根据 LLM_BASE_URL 识别 OpenAI 兼容或 Anthropic 兼容协议。
    thinking_mode=True 时优先读取 LLM_THINKING_* 思考档配置，否则走默认非思考档。
    """
    effective_streaming = streaming if streaming is not None else settings.LLM_STREAMING
    if temperature is not None:
        effective_temp = temperature
    elif thinking_mode and settings.LLM_THINKING_TEMPERATURE is not None:
        effective_temp = settings.LLM_THINKING_TEMPERATURE
    else:
        effective_temp = settings.LLM_TEMPERATURE

    effective_api_key = api_key if api_key is not None else settings.LLM_API_KEY
    effective_base_url = base_url if base_url is not None else settings.LLM_BASE_URL
    effective_model = model if model is not None else settings.LLM_MODEL
    effective_max_tokens = max_tokens if max_tokens is not None else settings.LLM_MAX_TOKENS
    effective_timeout = timeout if timeout is not None else settings.LLM_TIMEOUT
    effective_retries = max_retries if max_retries is not None else settings.LLM_MAX_RETRIES

    if _is_anthropic_base_url(effective_base_url):
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(
            model=effective_model,
            anthropic_api_key=effective_api_key,
            anthropic_api_url=effective_base_url,
            temperature=effective_temp,
            max_tokens=effective_max_tokens,
            default_request_timeout=effective_timeout,
            streaming=effective_streaming,
            max_retries=effective_retries,
        )

    kwargs: dict[str, Any] = {
        "api_key": effective_api_key,
        "base_url": effective_base_url,
        "model": effective_model,
        "temperature": effective_temp,
        "max_tokens": effective_max_tokens,
        "timeout": effective_timeout,
        "streaming": effective_streaming,
        "max_retries": effective_retries,
    }
    if effective_streaming:
        kwargs["stream_usage"] = True

    freq_penalty = frequency_penalty if frequency_penalty is not None else settings.LLM_FREQUENCY_PENALTY
    if freq_penalty is not None:
        kwargs["frequency_penalty"] = freq_penalty

    effort = (reasoning_effort if reasoning_effort is not None else settings.LLM_REASONING_EFFORT) or ""
    effort = effort.strip()
    if effort:
        kwargs["reasoning_effort"] = effort

    base_extra = (
        settings.LLM_THINKING_EXTRA_BODY
        if thinking_mode and settings.LLM_THINKING_EXTRA_BODY
        else settings.LLM_EXTRA_BODY
    )
    merged_extra: dict[str, Any] = dict(base_extra or {})
    if extra_body:
        merged_extra.update(extra_body)

    if enable_thinking is not None:
        thinking = enable_thinking
    elif thinking_mode and settings.LLM_THINKING_ENABLE is not None:
        thinking = settings.LLM_THINKING_ENABLE
    else:
        thinking = settings.LLM_ENABLE_THINKING

    if thinking is not None:
        chat_kwargs = dict(merged_extra.get("chat_template_kwargs") or {})
        chat_kwargs["enable_thinking"] = thinking
        merged_extra["chat_template_kwargs"] = chat_kwargs

    if merged_extra:
        kwargs["extra_body"] = merged_extra

    return ChatOpenAI(**kwargs)
