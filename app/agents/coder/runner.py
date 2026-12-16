"""
runner.py - 双引擎 CoderRunner 抽象与默认 DeepAgentsLangGraphRunner 实现
"""
from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Callable

from app.agents.coder.context.token_manager import TokenTracker
from app.agents.coder.graph import build_coder_graph
from app.agents.coder.sandbox_backend import WorktreeSandboxBackend
from app.agents.coder.schemas import CoderResult, CoderStatus
from app.core.config import settings
from app.core.llm import create_chat_llm

logger = logging.getLogger(__name__)


class CoderRunner(ABC):
    """编码引擎统一契约接口"""

    @abstractmethod
    def run(
        self,
        worktree_path: Path | str,
        task_markdown: str,
        evaluation_result: dict[str, Any] | None = None,
        cancel_checker: Callable[[], bool] | None = None,
        log_callback: Callable[[str], None] | None = None,
        human_guidance: str = "",
    ) -> CoderResult:
        """在指定隔离 worktree 内执行自主编码与验证，返回 CoderResult"""


class DeepAgentsLangGraphRunner(CoderRunner):
    """默认主力引擎：外层 LangGraph 门禁 + 内部 deepagents Harness"""

    def __init__(
        self,
        llm: Any | None = None,
        agent_factory: Callable[..., Any] | None = None,
        max_duration_seconds: int = 3600,
    ) -> None:
        self._llm = llm
        self._agent_factory = agent_factory
        self._max_duration_seconds = max_duration_seconds

    def _get_llm(self) -> Any:
        if self._llm is not None:
            return self._llm
        return create_chat_llm(thinking_mode=False)

    def _get_thinking_llm(self) -> Any:
        if self._llm is not None:
            return self._llm
        return create_chat_llm(thinking_mode=True)

    def run(
        self,
        worktree_path: Path | str,
        task_markdown: str,
        evaluation_result: dict[str, Any] | None = None,
        cancel_checker: Callable[[], bool] | None = None,
        log_callback: Callable[[str], None] | None = None,
        human_guidance: str = "",
        thread_id: str | None = None,
        checkpointer: Any | None = None,
        compacted_memory: str = "",
        verified_tools_memory: Sequence[str] | None = None,
    ) -> CoderResult:
        wt_path = Path(worktree_path).resolve()
        token_tracker = TokenTracker()
        backend = WorktreeSandboxBackend(wt_path)
        llm = self._get_llm()
        thinking_llm = self._get_thinking_llm()

        # 默认接入官方 InMemorySaver，使同一 thread_id 的多次 run 可基于检查点续跑
        if checkpointer is None:
            from langgraph.checkpoint.memory import InMemorySaver

            checkpointer = InMemorySaver()
        thread_key = str(thread_id or wt_path.name or "default")
        graph_config: dict[str, Any] = {
            "recursion_limit": 200,
            "configurable": {"thread_id": thread_key},
        }

        graph = build_coder_graph(
            llm=llm,
            thinking_llm=thinking_llm,
            backend=backend,
            token_tracker=token_tracker,
            cancel_checker=cancel_checker,
            log_cb=log_callback,
            agent_factory=self._agent_factory,
            checkpointer=checkpointer,
        )

        initial_state = {
            "worktree_path": str(wt_path),
            "task_markdown": task_markdown,
            "evaluation_result": evaluation_result or {},
            "human_guidance": human_guidance,
            "compacted_memory": compacted_memory,
            "verified_tools_memory": [
                str(c).strip() for c in (verified_tools_memory or ()) if str(c or "").strip()
            ],
            "start_time": time.time(),
            "max_duration_seconds": self._max_duration_seconds,
            "loop_count": 0,
            "stagnant_rounds": 0,
            "logs": [],
        }

        try:
            final_state = graph.invoke(initial_state, config=graph_config)
            status_val = final_state.get("status", CoderStatus.FAILED.value)
            try:
                status = CoderStatus(status_val)
            except ValueError:
                status = CoderStatus.FAILED

            return CoderResult(
                status=status,
                diff_patch=final_state.get("diff_patch", ""),
                changed_files=list(final_state.get("changed_files") or []),
                is_draft_mr=bool(final_state.get("is_draft_mr", False)),
                summary=final_state.get("summary", ""),
                review_report=final_state.get("review_report", ""),
                test_output=final_state.get("test_output", ""),
                escalation_reason=final_state.get("escalation_reason", ""),
                compacted_memory=final_state.get("compacted_memory", ""),
                verified_tools_memory=list(final_state.get("verified_tools_memory") or []),
                loop_count=int(final_state.get("loop_count", 0)),
                token_usage=token_tracker.to_dict(),
                eval_metrics=dict(final_state.get("eval_metrics") or {}),
                logs=list(final_state.get("logs") or []),
            )
        except Exception as exc:
            logger.exception("DeepAgentsLangGraphRunner 执行异常")
            err_msg = f"编码引擎系统异常: {exc}"
            if log_callback:
                log_callback(err_msg)
            return CoderResult(
                status=CoderStatus.FAILED,
                summary=err_msg,
                token_usage=token_tracker.to_dict(),
                logs=[err_msg],
            )


class OpenCodeRunner(CoderRunner):
    """预留外部 OpenCode CLI 引擎适配占位"""

    def run(
        self,
        worktree_path: Path | str,
        task_markdown: str,
        evaluation_result: dict[str, Any] | None = None,
        cancel_checker: Callable[[], bool] | None = None,
        log_callback: Callable[[str], None] | None = None,
        human_guidance: str = "",
    ) -> CoderResult:
        raise NotImplementedError("OpenCodeRunner 为预留扩展引擎，当前默认使用 DeepAgentsLangGraphRunner")


class PiSdkRunner(CoderRunner):
    """预留 Pi SDK 引擎适配占位"""

    def run(
        self,
        worktree_path: Path | str,
        task_markdown: str,
        evaluation_result: dict[str, Any] | None = None,
        cancel_checker: Callable[[], bool] | None = None,
        log_callback: Callable[[str], None] | None = None,
        human_guidance: str = "",
    ) -> CoderResult:
        raise NotImplementedError("PiSdkRunner 为预留扩展引擎，当前默认使用 DeepAgentsLangGraphRunner")


def _has_anthropic_config() -> bool:
    api_key = (getattr(settings, "ANTHROPIC_API_KEY", "") or "").strip()
    base_url = (getattr(settings, "ANTHROPIC_BASE_URL", "") or "").strip()
    valid_key = bool(api_key) and "placeholder" not in api_key and "your_" not in api_key
    return valid_key or bool(base_url)


def get_coder_runner(engine: str | None = None) -> CoderRunner:
    """配置了有效 ANTHROPIC_* 自动走 ClaudeCodeRunner，否则走 DeepAgentsLangGraphRunner（保留 engine 参数供单测/内部显式指定）"""
    if engine is None:
        if _has_anthropic_config():
            from app.agents.coder.claude_code_runner import ClaudeCodeRunner

            return ClaudeCodeRunner()
        return DeepAgentsLangGraphRunner()

    selected = engine.strip().lower()
    if selected in ("langgraph", "deepagents"):
        return DeepAgentsLangGraphRunner()
    if selected in ("claude_code", "claude-code", "claudecode", "claude"):
        from app.agents.coder.claude_code_runner import ClaudeCodeRunner

        return ClaudeCodeRunner()
    if selected == "opencode":
        return OpenCodeRunner()
    if selected in ("pi", "pi_sdk"):
        return PiSdkRunner()
    raise ValueError(f"不支持的编码引擎: {selected}")
