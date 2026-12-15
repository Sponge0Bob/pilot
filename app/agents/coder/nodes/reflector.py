"""
reflector.py - 失败归因、Strategy Pivot 换思路、预算/耗时熔断与 NEEDS_HUMAN 升级节点
"""
from __future__ import annotations

import hashlib
import time
from typing import Any, Callable

from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.coder.context.token_manager import TokenTracker
from app.agents.coder.nodes.planner import parse_json_payload
from app.agents.coder.prompts import REFLECTOR_SYSTEM_PROMPT
from app.agents.coder.schemas import CoderStatus
from app.agents.coder.state import CoderGraphState


def _short_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", errors="replace")).hexdigest()[:12]


def reflector_node(
    state: CoderGraphState,
    llm: Any,
    token_tracker: TokenTracker,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    logs = list(state.get("logs") or [])
    loop_count = state.get("loop_count", 0) + 1
    max_loops = state.get("max_loops", 15)
    elapsed = time.time() - (state.get("start_time") or time.time())
    max_duration = state.get("max_duration_seconds") or 3600

    # 1. 硬预算 / 超时熔断检查
    task_budget = state.get("task_token_budget")
    if token_tracker.is_over_budget(max_tokens=task_budget):
        reason = f"已触及单任务 Token 预算上限 ({token_tracker.total_tokens})"
        msg = f"[Reflector] 熔断: {reason}"
        logs.append(msg)
        if log_cb:
            log_cb(msg)
        return {
            "loop_count": loop_count,
            "status": CoderStatus.NEEDS_HUMAN.value,
            "escalation_reason": reason,
            "logs": logs,
            "token_usage": token_tracker.to_dict(),
        }

    if elapsed >= max_duration:
        reason = f"已触及单任务最大耗时上限 ({int(elapsed)}s / {max_duration}s)"
        msg = f"[Reflector] 超时升级: {reason}"
        logs.append(msg)
        if log_cb:
            log_cb(msg)
        return {
            "loop_count": loop_count,
            "status": CoderStatus.NEEDS_HUMAN.value,
            "escalation_reason": reason,
            "logs": logs,
            "token_usage": token_tracker.to_dict(),
        }

    if loop_count >= max_loops:
        reason = f"已达到最大自愈轮次上限 ({loop_count}/{max_loops}) 仍未收敛"
        msg = f"[Reflector] 轮次耗尽升级: {reason}"
        logs.append(msg)
        if log_cb:
            log_cb(msg)
        return {
            "loop_count": loop_count,
            "status": CoderStatus.NEEDS_HUMAN.value,
            "escalation_reason": reason,
            "logs": logs,
            "token_usage": token_tracker.to_dict(),
        }

    # 2. 语义化多轮对比轨迹（不再用机械哈希强行熔断，交由 LLM 结合历史收敛趋势自主决策）
    diff_hash = _short_hash(state.get("diff_patch", ""))
    error_basis = (state.get("review_report") or "") + "\n" + (state.get("test_output") or "")[-1000:]
    error_sig = _short_hash(error_basis)

    prev_diff_hash = state.get("last_diff_hash", "")
    prev_error_sig = state.get("last_error_sig", "")
    stagnant_rounds = state.get("stagnant_rounds", 0)
    if diff_hash == prev_diff_hash and error_sig == prev_error_sig and prev_diff_hash:
        stagnant_rounds += 1
    else:
        stagnant_rounds = 0

    history = list(state.get("attempt_history") or [])
    raw_test_out = state.get("test_output") or ""
    test_head_tail = (
        f"{raw_test_out[:600]}\n...\n{raw_test_out[-1800:]}"
        if len(raw_test_out) > 2500
        else raw_test_out
    )
    history.append({
        "round": loop_count,
        "changed_files": list(state.get("changed_files") or []),
        "test_passed": bool(state.get("test_passed", False)),
        "test_excerpt": test_head_tail[:800],
        "review_excerpt": (state.get("review_report") or "")[:300],
    })
    history_text = "\n".join(
        f"- 第 {h['round']} 轮 | files={h['changed_files']} | test_passed={h['test_passed']} | output={h['test_excerpt'][:250]}"
        for h in history[-5:]
    )

    advisory_note = ""
    if state.get("env_issue"):
        advisory_note = "（参考信号：上一轮测试命令疑似因环境/版本缺失失败，请优先引导 Coder 探测宿主机工具链或调整兼容方案。）"
    elif stagnant_rounds >= 2:
        advisory_note = f"（参考信号：已有连续 {stagnant_rounds} 轮 diff 与报错未明显变化，请评估是否需要切换策略 pivot 或请求人工介入。）"

    prompt = (
        f"### 当前轮次: {loop_count}/{max_loops}\n"
        f"### 历史轮次对比轨迹（用于评估收敛或偏差扩大）\n{history_text}\n\n"
        f"### 最新测试状态: passed={state.get('test_passed')}\n"
        f"### 测试输出\n{test_head_tail}\n\n"
        f"### Review 意见\n{state.get('review_report') or '无'}\n\n"
        f"### 当前 git diff\n{(state.get('diff_patch') or '')[:3000]}\n\n"
        f"{advisory_note}"
    )

    resp = llm.invoke([
        SystemMessage(content=REFLECTOR_SYSTEM_PROMPT),
        HumanMessage(content=prompt),
    ])
    token_tracker.record_usage(resp)
    content = getattr(resp, "content", "") or str(resp)
    parsed = parse_json_payload(content)

    action = str(parsed.get("action") or "").strip().lower()
    wants_human = bool(parsed.get("needs_human")) or action == "needs_human"
    if wants_human:
        reason = str(parsed.get("escalation_reason") or "Reflector 判定存在环境或需求硬阻塞").strip()
        msg = f"[Reflector] AI 自主升级 (NEEDS_HUMAN): {reason}"
        logs.append(msg)
        if log_cb:
            log_cb(msg)
        return {
            "loop_count": loop_count,
            "last_diff_hash": diff_hash,
            "last_error_sig": error_sig,
            "stagnant_rounds": stagnant_rounds,
            "attempt_history": history,
            "status": CoderStatus.NEEDS_HUMAN.value,
            "escalation_reason": reason,
            "logs": logs,
            "token_usage": token_tracker.to_dict(),
        }

    next_strategy = str(parsed.get("next_strategy") or content).strip()
    if action == "pivot":
        next_strategy = f"【Strategy Pivot 换思路】{next_strategy}"

    msg = f"[Reflector] 第 {loop_count} 轮归因完成 (action={action or 'retry'}): {next_strategy[:120]}"
    logs.append(msg)
    if log_cb:
        log_cb(msg)

    return {
        "loop_count": loop_count,
        "last_diff_hash": diff_hash,
        "last_error_sig": error_sig,
        "stagnant_rounds": stagnant_rounds,
        "attempt_history": history,
        "pivot_used": action == "pivot",
        "pivot_hint": next_strategy,
        "logs": logs,
        "token_usage": token_tracker.to_dict(),
    }
