"""
planner.py - 复杂度评估与需求歧义拦截节点
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.coder.context.token_manager import TokenTracker
from app.agents.coder.prompts import PLANNER_SYSTEM_PROMPT
from app.agents.coder.schemas import CoderStatus
from app.agents.coder.state import CoderGraphState
from app.core.config import settings

_COMPLEXITY_DEFAULT_SCORE = {
    "simple": 2,
    "medium": 3,
    "complex": 4,
}

# (complexity, max_loops, recursion_limit, task_budget_ratio, round_budget_ratio_of_task)
_DIFFICULTY_PROFILE = {
    1: ("simple", 8, 100, 0.25, 0.50),
    2: ("simple", 10, 120, 0.40, 0.45),
    3: ("medium", 15, 160, 0.70, 0.45),
    4: ("complex", 22, 220, 1.00, 0.45),
    5: ("complex", 30, 260, 1.50, 0.40),
}


def parse_json_payload(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```\s*$", "", cleaned).strip()
    try:
        data = json.loads(cleaned)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        brace = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if brace:
            try:
                data = json.loads(brace.group(0))
                return data if isinstance(data, dict) else {}
            except json.JSONDecodeError:
                pass
    return {}


def planner_node(
    state: CoderGraphState,
    llm: Any,
    token_tracker: TokenTracker,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    human_guidance = (state.get("human_guidance") or "").strip()
    user_prompt = (
        f"### 需求任务书 (Task.md)\n{state['task_markdown']}\n\n"
        f"### 仓库文件概览\n{state.get('repo_context', '')}\n\n"
        f"### 准入评估参考\n{json.dumps(state.get('evaluation_result') or {}, ensure_ascii=False)[:1500]}"
    )
    if human_guidance:
        user_prompt += f"\n\n### 人工补充说明\n{human_guidance}"

    resp = llm.invoke([
        SystemMessage(content=PLANNER_SYSTEM_PROMPT),
        HumanMessage(content=user_prompt),
    ])
    token_tracker.record_usage(resp)
    content = getattr(resp, "content", "") or str(resp)
    parsed = parse_json_payload(content)

    raw_complexity = str(parsed.get("complexity", "medium")).lower()
    if raw_complexity not in _COMPLEXITY_DEFAULT_SCORE:
        raw_complexity = "medium"

    raw_score = parsed.get("difficulty_score")
    try:
        difficulty_score = int(raw_score) if raw_score is not None else _COMPLEXITY_DEFAULT_SCORE[raw_complexity]
    except (ValueError, TypeError):
        difficulty_score = _COMPLEXITY_DEFAULT_SCORE[raw_complexity]
    difficulty_score = max(1, min(5, difficulty_score))

    complexity, max_loops, recursion_limit, task_budget_ratio, round_budget_ratio = _DIFFICULTY_PROFILE[difficulty_score]
    base_budget = int(getattr(settings, "MAX_TASK_TOKENS", 10_000_000) or 10_000_000)
    task_token_budget = max(500_000, int(base_budget * task_budget_ratio))
    round_token_limit = max(250_000, int(task_token_budget * round_budget_ratio))
    needs_human = bool(parsed.get("needs_human", False))
    escalation_reason = str(parsed.get("escalation_reason") or "").strip()
    plan_summary = str(parsed.get("plan_summary") or "").strip()
    raw_stage_plan = parsed.get("stage_plan") if isinstance(parsed.get("stage_plan"), list) else []
    stage_plan = [str(s).strip() for s in raw_stage_plan if str(s).strip()][:6]
    raw_checklist = parsed.get("verification_checklist") if isinstance(parsed.get("verification_checklist"), list) else []
    verification_checklist = [str(c).strip() for c in raw_checklist if str(c).strip()][:8]
    raw_mode = str(parsed.get("execution_mode") or "single").strip().lower()
    raw_subtasks = parsed.get("subtasks") if isinstance(parsed.get("subtasks"), list) else []
    subtasks: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_subtasks[:4], start=1):
        if not isinstance(item, dict):
            continue
        goal = str(item.get("goal") or item.get("description") or "").strip()
        if not goal:
            continue
        subtasks.append({
            "id": str(item.get("id") or f"w{idx}").strip()[:16] or f"w{idx}",
            "title": str(item.get("title") or f"子任务 {idx}").strip(),
            "goal": goal,
            "target_files": [str(f).strip() for f in (item.get("target_files") or []) if str(f).strip()],
        })

    execution_mode = "parallel" if (raw_mode == "parallel" and difficulty_score >= 4 and len(subtasks) >= 2) else "single"
    if execution_mode != "parallel":
        subtasks = []
    shared_contract = str(parsed.get("shared_contract") or "").strip() if execution_mode == "parallel" else ""

    logs = list(state.get("logs") or [])
    if needs_human:
        reason = escalation_reason or "需求存在关键业务歧义或缺少必要上下文，需人工确认"
        msg = f"[Planner] 难度={difficulty_score}/5 ({complexity}) 判定需人工介入 (NEEDS_HUMAN): {reason}"
        logs.append(msg)
        if log_cb:
            log_cb(msg)
        return {
            "difficulty_score": difficulty_score,
            "complexity": complexity,
            "max_loops": max_loops,
            "recursion_limit": recursion_limit,
            "task_token_budget": task_token_budget,
            "round_token_limit": round_token_limit,
            "execution_mode": "single",
            "stage_plan": stage_plan,
            "verification_checklist": verification_checklist,
            "subtasks": [],
            "shared_contract": "",
            "status": CoderStatus.NEEDS_HUMAN.value,
            "escalation_reason": reason,
            "logs": logs,
            "token_usage": token_tracker.to_dict(),
        }

    mode_tag = f", 并行军团={len(subtasks)}子任务" if execution_mode == "parallel" else ", 单兵模式"
    msg = (
        f"[Planner] 难度={difficulty_score}/5 ({complexity}, 预算={max_loops}轮, steps={recursion_limit}, "
        f"token={task_token_budget:,}/单轮{round_token_limit:,}{mode_tag}) | {plan_summary or '开始执行编码'}"
    )
    logs.append(msg)
    if log_cb:
        log_cb(msg)

    return {
        "difficulty_score": difficulty_score,
        "complexity": complexity,
        "max_loops": max_loops,
        "recursion_limit": recursion_limit,
        "task_token_budget": task_token_budget,
        "round_token_limit": round_token_limit,
        "execution_mode": execution_mode,
        "stage_plan": stage_plan,
        "verification_checklist": verification_checklist,
        "subtasks": subtasks,
        "shared_contract": shared_contract,
        "logs": logs,
        "token_usage": token_tracker.to_dict(),
    }
