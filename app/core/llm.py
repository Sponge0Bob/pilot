"""
llm.py - 统一 ChatOpenAI 大模型工厂函数
"""
from __future__ import annotations

from typing import Any

from langchain_openai import ChatOpenAI

from app.core.config import settings


def create_chat_llm(
    *,
    model: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    timeout: int | float | None = None,
    streaming: bool | None = None,
    frequency_penalty: float | None = None,
    max_retries: int | None = None,
    enable_thinking: bool | None = None,
    extra_body: dict[str, Any] | None = None,
    thinking_mode: bool = False,
    api_key: str | None = None,
    base_url: str | None = None,
) -> ChatOpenAI:
    """
    统一装配 ChatOpenAI 实例；默认仅传标准 OpenAI 参数，显式配置时才透传 extra_body。
    thinking_mode=True 时优先读取 LLM_THINKING_* 思考档配置，否则走默认非思考档。
    """
    effective_streaming = streaming if streaming is not None else settings.LLM_STREAMING
    if temperature is not None:
        effective_temp = temperature
    elif thinking_mode and settings.LLM_THINKING_TEMPERATURE is not None:
        effective_temp = settings.LLM_THINKING_TEMPERATURE
    else:
        effective_temp = settings.LLM_TEMPERATURE

    kwargs: dict[str, Any] = {
        "api_key": api_key if api_key is not None else settings.LLM_API_KEY,
        "base_url": base_url if base_url is not None else settings.LLM_BASE_URL,
        "model": model if model is not None else settings.LLM_MODEL,
        "temperature": effective_temp,
        "max_tokens": max_tokens if max_tokens is not None else settings.LLM_MAX_TOKENS,
        "timeout": timeout if timeout is not None else settings.LLM_TIMEOUT,
        "streaming": effective_streaming,
        "max_retries": max_retries if max_retries is not None else settings.LLM_MAX_RETRIES,
    }
    if effective_streaming:
        kwargs["stream_usage"] = True

    freq_penalty = frequency_penalty if frequency_penalty is not None else settings.LLM_FREQUENCY_PENALTY
    if freq_penalty is not None:
        kwargs["frequency_penalty"] = freq_penalty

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
