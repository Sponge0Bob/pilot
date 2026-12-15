"""
graph.py - 外层 LangGraph 门禁与自愈反思状态机装配
"""
from __future__ import annotations

from typing import Any, Callable

from langgraph.graph import END, StateGraph

from app.agents.coder.context.token_manager import TokenTracker
from app.agents.coder.nodes.army import army_node
from app.agents.coder.nodes.coder_node import coder_node
from app.agents.coder.nodes.context_loader import context_loader_node
from app.agents.coder.nodes.planner import planner_node
from app.agents.coder.nodes.reflector import reflector_node
from app.agents.coder.nodes.reviewer import reviewer_node
from app.agents.coder.nodes.test_runner import test_runner_node
from app.agents.coder.sandbox_backend import WorktreeSandboxBackend
from app.agents.coder.schemas import CoderStatus
from app.agents.coder.state import CoderGraphState


def _finalize_node(state: CoderGraphState) -> dict:
    status = state.get("status")
    if status in (CoderStatus.NEEDS_HUMAN.value, CoderStatus.FAILED.value):
        return {
            "status": status,
            "summary": state.get("summary") or state.get("error_message") or state.get("escalation_reason") or "任务未完成",
        }

    changed = state.get("changed_files") or []
    draft_tag = "（Draft 静态走查）" if state.get("is_draft_mr") else ""
    if len(changed) > 6:
        files_preview = f"{', '.join(changed[:6])} 等共 {len(changed)} 个文件"
    else:
        files_preview = ", ".join(changed)
    summary = f"已完成编码并验证通过{draft_tag}，共修改 {len(changed)} 个文件：{files_preview}"
    return {
        "status": CoderStatus.SUCCESS.value,
        "summary": summary,
    }


def build_coder_graph(
    *,
    llm: Any,
    thinking_llm: Any | None = None,
    backend: WorktreeSandboxBackend,
    token_tracker: TokenTracker,
    cancel_checker: Callable[[], bool] | None = None,
    log_cb: Callable[[str], None] | None = None,
    agent_factory: Callable[..., Any] | None = None,
    worktree_manager: Any | None = None,
    checkpointer: Any | None = None,
):
    """构建并返回编译后的 LangGraph 编码自愈状态机（可选接入官方 Checkpointer 支持断点续跑）"""
    workflow = StateGraph(CoderGraphState)
    decision_llm = thinking_llm if thinking_llm is not None else llm

    def _select_coder_llm(state: CoderGraphState) -> Any:
        # 难度 3-5 启用思考模式以保证复杂状态机/多文件契约准确性；难度 1-2 保持非思考求快
        if int(state.get("difficulty_score") or 0) >= 3:
            return decision_llm
        return llm

    workflow.add_node("context_loader", lambda s: context_loader_node(s, log_cb=log_cb))
    workflow.add_node("planner", lambda s: planner_node(s, llm=decision_llm, token_tracker=token_tracker, log_cb=log_cb))
    workflow.add_node(
        "army",
        lambda s: army_node(
            s,
            llm=_select_coder_llm(s),
            backend=backend,
            token_tracker=token_tracker,
            cancel_checker=cancel_checker,
            log_cb=log_cb,
            agent_factory=agent_factory,
            worktree_manager=worktree_manager,
        ),
    )
    workflow.add_node(
        "coder",
        lambda s: coder_node(
            s,
            llm=_select_coder_llm(s),
            backend=backend,
            token_tracker=token_tracker,
            cancel_checker=cancel_checker,
            log_cb=log_cb,
            agent_factory=agent_factory,
        ),
    )
    workflow.add_node("test_runner", lambda s: test_runner_node(s, log_cb=log_cb))
    workflow.add_node("reviewer", lambda s: reviewer_node(s, llm=decision_llm, token_tracker=token_tracker, backend=backend, log_cb=log_cb))
    workflow.add_node("reflector", lambda s: reflector_node(s, llm=decision_llm, token_tracker=token_tracker, log_cb=log_cb))
    workflow.add_node("finalize", _finalize_node)

    workflow.set_entry_point("context_loader")
    workflow.add_edge("context_loader", "planner")

    def _route_after_planner(state: CoderGraphState) -> str:
        if state.get("status") == CoderStatus.NEEDS_HUMAN.value:
            return "finalize"
        if state.get("execution_mode") == "parallel" and len(state.get("subtasks") or []) >= 2:
            return "army"
        return "coder"

    def _route_after_army(state: CoderGraphState) -> str:
        if state.get("status") in (CoderStatus.FAILED.value, CoderStatus.NEEDS_HUMAN.value):
            return "finalize"
        if state.get("army_merge_conflicts"):
            return "coder"
        return "test_runner"

    def _route_after_coder(state: CoderGraphState) -> str:
        if state.get("status") in (CoderStatus.FAILED.value, CoderStatus.NEEDS_HUMAN.value):
            return "finalize"
        return "test_runner"

    def _route_after_test(state: CoderGraphState) -> str:
        if state.get("test_passed"):
            return "reviewer"
        return "reflector"

    def _route_after_review(state: CoderGraphState) -> str:
        if state.get("review_passed"):
            return "finalize"
        return "reflector"

    def _route_after_reflect(state: CoderGraphState) -> str:
        if state.get("status") in (CoderStatus.NEEDS_HUMAN.value, CoderStatus.FAILED.value):
            return "finalize"
        return "coder"

    workflow.add_conditional_edges("planner", _route_after_planner, {"finalize": "finalize", "army": "army", "coder": "coder"})
    workflow.add_conditional_edges("army", _route_after_army, {"finalize": "finalize", "coder": "coder", "test_runner": "test_runner"})
    workflow.add_conditional_edges("coder", _route_after_coder, {"finalize": "finalize", "test_runner": "test_runner"})
    workflow.add_conditional_edges("test_runner", _route_after_test, {"reviewer": "reviewer", "reflector": "reflector"})
    workflow.add_conditional_edges("reviewer", _route_after_review, {"finalize": "finalize", "reflector": "reflector"})
    workflow.add_conditional_edges("reflector", _route_after_reflect, {"finalize": "finalize", "coder": "coder"})
    workflow.add_edge("finalize", END)

    return workflow.compile(checkpointer=checkpointer)
