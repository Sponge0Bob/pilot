"""
token_manager.py - Token 消耗追踪、上下文估算与预算控制
"""
from __future__ import annotations

import json
from typing import Any, Sequence

from app.core.config import settings


class TokenTracker:
    """追踪单次任务执行过程中的真实 Token 消耗与预算状态"""

    def __init__(self) -> None:
        self.prompt_tokens: int = 0
        self.completion_tokens: int = 0
        self.cached_tokens: int = 0
        self.total_tokens: int = 0
        self._seen_message_ids: set[str] = set()

    def record_usage(self, response_or_meta: Any) -> dict[str, int]:
        """
        从 AIMessage、usage_metadata 字典或消息列表中提取并累加 Token 消耗。
        """
        if response_or_meta is None:
            return self.to_dict()

        if isinstance(response_or_meta, (list, tuple)):
            for item in response_or_meta:
                self.record_usage(item)
            return self.to_dict()

        usage: dict[str, Any] = {}
        if isinstance(response_or_meta, dict):
            usage = response_or_meta
        else:
            msg_id = getattr(response_or_meta, "id", None)
            if msg_id:
                key = str(msg_id)
                if key in self._seen_message_ids:
                    return self.to_dict()
                self._seen_message_ids.add(key)
            meta = getattr(response_or_meta, "usage_metadata", None)
            if isinstance(meta, dict) and meta:
                usage = meta
            else:
                resp_meta = getattr(response_or_meta, "response_metadata", None)
                if isinstance(resp_meta, dict):
                    usage = resp_meta.get("token_usage") or resp_meta.get("usage") or {}

        if usage:
            in_tok = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
            out_tok = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
            tot_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
            in_details = usage.get("input_token_details") or usage.get("prompt_tokens_details") or {}
            cached_tok = int(
                usage.get("cached_tokens")
                or usage.get("prompt_cache_hit_tokens")
                or (in_details.get("cache_read") if isinstance(in_details, dict) else 0)
                or (in_details.get("cached_tokens") if isinstance(in_details, dict) else 0)
                or 0
            )
            self.prompt_tokens += in_tok
            self.completion_tokens += out_tok
            self.cached_tokens += cached_tok
            self.total_tokens += tot_tok

        return self.to_dict()

    @staticmethod
    def estimate_text_tokens(text: str) -> int:
        """快速估算文本 Token 数（兼容中英文混合场景）"""
        if not text:
            return 0
        return max(1, len(text) // 3)

    @classmethod
    def estimate_messages_tokens(cls, messages: Sequence[Any]) -> int:
        """发送前快速估算消息列表的总 Token 数"""
        total = 0
        for msg in messages:
            total += 4  # 每条消息结构化开销
            if isinstance(msg, dict):
                content = msg.get("content", "")
                tool_calls = msg.get("tool_calls")
            else:
                content = getattr(msg, "content", "")
                tool_calls = getattr(msg, "tool_calls", None)

            if isinstance(content, str):
                total += cls.estimate_text_tokens(content)
            elif content is not None:
                total += cls.estimate_text_tokens(json.dumps(content, ensure_ascii=False, default=str))

            if tool_calls:
                total += cls.estimate_text_tokens(json.dumps(tool_calls, ensure_ascii=False, default=str))
        return total

    def is_over_budget(self, max_tokens: int | None = None) -> bool:
        """判断是否超出单任务 Token 预算（<=0 表示不限制）"""
        limit = max_tokens if max_tokens is not None else settings.MAX_TASK_TOKENS
        if limit <= 0:
            return False
        return self.total_tokens >= limit

    def to_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "cached_tokens": self.cached_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }
