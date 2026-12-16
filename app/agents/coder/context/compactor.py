"""
compactor.py - 两步上下文压缩器（旧工具输出裁剪 + 4段式工作记忆摘要）
"""
from __future__ import annotations

import logging
from typing import Any, Sequence

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from app.agents.coder.context.token_manager import TokenTracker
from app.core.config import settings

logger = logging.getLogger(__name__)


def needs_compaction(
    messages: Sequence[Any],
    context_window: int | None = None,
    trigger_ratio: float = 0.75,
) -> bool:
    """当上下文估算 Token >= 0.75 * LLM_CONTEXT_WINDOW 时返回 True"""
    window = context_window or settings.LLM_CONTEXT_WINDOW
    estimated = TokenTracker.estimate_messages_tokens(messages)
    return estimated >= int(window * trigger_ratio)


def _get_msg_role(msg: Any) -> str:
    if isinstance(msg, dict):
        return str(msg.get("role") or msg.get("type") or "")
    return str(getattr(msg, "type", ""))


def _get_msg_content(msg: Any) -> str:
    if isinstance(msg, dict):
        return str(msg.get("content") or "")
    content = getattr(msg, "content", "")
    return content if isinstance(content, str) else str(content)


def prune_old_tool_outputs(
    messages: Sequence[Any],
    keep_recent: int = 6,
    max_lines: int = 150,
) -> list[Any]:
    """
    第一步压缩：将早期（倒数 keep_recent 条之前）超过 max_lines 行的工具输出替换为短占位摘要。
    """
    msg_list = list(messages)
    cutoff = max(0, len(msg_list) - keep_recent)
    pruned: list[Any] = []

    for idx, msg in enumerate(msg_list):
        role = _get_msg_role(msg)
        is_tool = isinstance(msg, ToolMessage) or role == "tool"
        if idx < cutoff and is_tool:
            content = _get_msg_content(msg)
            lines = content.splitlines()
            if len(lines) > max_lines:
                first_line = next((ln.strip() for ln in lines if ln.strip()), "")[:120]
                short_summary = f"[已压缩早期工具输出: 原文共 {len(lines)} 行, 开头预览: {first_line}...]"
                if isinstance(msg, dict):
                    new_msg = dict(msg)
                    new_msg["content"] = short_summary
                    pruned.append(new_msg)
                else:
                    pruned.append(
                        ToolMessage(
                            content=short_summary,
                            tool_call_id=getattr(msg, "tool_call_id", "pruned"),
                            name=getattr(msg, "name", None),
                        )
                    )
                continue
        pruned.append(msg)

    return pruned


def compact_working_memory(
    llm: Any,
    old_messages: Sequence[Any],
    diff_patch: str = "",
    last_test_output: str = "",
    verified_tools: Sequence[str] = (),
) -> str:
    """
    第二步压缩：调用 LLM 生成固定 5 段结构化工作记忆摘要：
    ① 已确认目录与文件
    ② 已改符号与最新 git diff 摘要
    ③ 已跑测试与失败根因
    ④ 禁止重踩的坑
    ⑤ 已验证可用环境、工具链与有效命令
    """
    history_lines = []
    for msg in old_messages:
        role = _get_msg_role(msg)
        content = _get_msg_content(msg)
        if content:
            history_lines.append(f"[{role}] {content[:800]}")
    history_text = "\n".join(history_lines)[-12000:]
    verified_block = "\n".join(f"- `{c}`" for c in (verified_tools or [])) or "（暂无）"

    prompt = (
        "请将以下研发智能体的历史执行上下文压缩为高信噪比工作记忆摘要，严格按以下 5 个标题输出（中文，简洁精确）：\n"
        "① 已确认目录与文件\n"
        "② 已改符号与最新 git diff 摘要\n"
        "③ 已跑测试与失败根因\n"
        "④ 禁止重踩的坑\n"
        "⑤ 已验证可用环境、工具链与有效命令\n\n"
        f"### 已验证可用命令参考\n{verified_block}\n\n"
        f"### 最新 git diff（截断）\n{(diff_patch or '无')[:3000]}\n\n"
        f"### 最近测试输出（截断）\n{(last_test_output or '无')[:2000]}\n\n"
        f"### 历史对话摘录\n{history_text}"
    )

    if llm is not None:
        try:
            resp = llm.invoke([HumanMessage(content=prompt)])
            summary = getattr(resp, "content", None) or str(resp)
            if summary.strip():
                return summary.strip()
        except Exception as exc:
            logger.warning(f"LLM 上下文摘要生成失败，降级为确定性摘要: {exc}")

    # 确定性兜底摘要
    return (
        "① 已确认目录与文件\n- （由系统压缩：请结合当前工作区重新确认关键文件）\n\n"
        f"② 已改符号与最新 git diff 摘要\n{(diff_patch or '暂无代码变更')[:1500]}\n\n"
        f"③ 已跑测试与失败根因\n{(last_test_output or '暂无测试记录')[:1000]}\n\n"
        "④ 禁止重踩的坑\n- 禁止重复已失败的修改路径，必须先验证再提交。\n\n"
        f"⑤ 已验证可用环境、工具链与有效命令\n{verified_block}"
    )


def compact_messages(
    llm: Any,
    messages: Sequence[Any],
    diff_patch: str = "",
    last_test_output: str = "",
    context_window: int | None = None,
    keep_recent: int = 4,
) -> tuple[list[Any], str]:
    """
    执行两步压缩：先裁剪早期超长工具输出；若仍超过 0.35 * window，则生成 4 段式摘要并重置旧历史。
    返回 (压缩后的消息列表, 摘要文本)。
    """
    window = context_window or settings.LLM_CONTEXT_WINDOW
    target_limit = int(window * 0.35)

    step1 = prune_old_tool_outputs(messages, keep_recent=max(keep_recent, 6))
    if TokenTracker.estimate_messages_tokens(step1) <= target_limit:
        return step1, ""

    system_msgs = [m for m in step1 if isinstance(m, SystemMessage) or _get_msg_role(m) == "system"]
    non_system = [m for m in step1 if m not in system_msgs]

    if not non_system:
        return step1, ""

    if len(non_system) <= keep_recent:
        # 即使消息条数不多，只要总 Token 仍超目标上限，也对早期或超长消息执行摘要压缩
        keep_n = 1 if len(non_system) > 1 else 0
        old_msgs = non_system[:-keep_n] if keep_n else non_system
        recent_msgs = non_system[-keep_n:] if keep_n else []
    else:
        old_msgs = non_system[:-keep_recent]
        recent_msgs = non_system[-keep_recent:]
    summary = compact_working_memory(
        llm=llm,
        old_messages=old_msgs,
        diff_patch=diff_patch,
        last_test_output=last_test_output,
    )

    compacted: list[Any] = [
        *system_msgs,
        HumanMessage(content=f"【上下文压缩工作记忆】\n{summary}"),
        *recent_msgs,
    ]
    return compacted, summary
