"""
state.py - 外层 LangGraph 编码自愈状态机 TypedDict 定义
"""
from __future__ import annotations

from typing import Any, TypedDict


class CoderGraphState(TypedDict, total=False):
    worktree_path: str
    task_markdown: str
    evaluation_result: dict[str, Any]
    human_guidance: str
    project_id: int
    task_id: str
    target_branch: str

    # 上下文与预算控制
    repo_context: str
    difficulty_score: int      # 1-5 级精准难度评分
    complexity: str            # "simple" | "medium" | "complex"
    max_loops: int             # 8 | 10 | 15 | 22 | 30
    recursion_limit: int       # 100 | 120 | 140 | 160 | 200
    execution_mode: str        # "single" | "parallel"
    stage_plan: list[str]
    verification_checklist: list[str]
    subtasks: list[dict[str, Any]]
    shared_contract: str
    worker_results: list[dict[str, Any]]
    army_merge_conflicts: list[str]
    loop_count: int
    start_time: float
    max_duration_seconds: int  # 3600

    # 编码产物与停滞检测
    diff_patch: str
    changed_files: list[str]
    coder_summary: str
    last_diff_hash: str
    last_error_sig: str
    stagnant_rounds: int
    attempt_history: list[dict[str, Any]]
    pivot_hint: str
    pivot_used: bool
    compacted_memory: str
    task_token_budget: int
    round_token_limit: int

    # 测试与独立走查
    declared_test_commands: list[str]
    test_passed: bool
    test_output: str
    env_issue: bool
    env_probe_attempted: bool
    is_draft_mr: bool
    review_passed: bool
    review_report: str

    # 终态输出
    status: str                # CoderStatus.value
    summary: str
    escalation_reason: str
    logs: list[str]
    token_usage: dict[str, int]
    eval_metrics: dict[str, Any]
