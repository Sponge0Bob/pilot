"""
services.py - Web 看板后台准入流水线编排、孤儿任务恢复与标签视觉辅助服务
"""
from __future__ import annotations

import logging
import threading
import traceback
from datetime import timedelta

from django.utils import timezone

from app.core.config import settings
from .models import CodingTask, TaskStatus

logger = logging.getLogger(__name__)

_SERVER_BOOT_TIME = timezone.now()
ACTIVE_ADMISSION_TASKS: set[str] = set()
ACTIVE_TASKS_LOCK = threading.Lock()
_ORPHAN_TIMEOUT_SECONDS = settings.ORPHAN_EVAL_TIMEOUT_SECONDS

_DEFAULT_LABEL_PALETTE = {
    "doing": "#4f46e5",
    "todo": "#f59e0b",
    "done": "#10b981",
    "bug": "#ef4444",
    "bugfix": "#ef4444",
    "fix": "#ef4444",
    "feat": "#06b6d4",
    "feature": "#06b6d4",
    "docs": "#3b82f6",
    "refactor": "#8b5cf6",
    "test": "#14b8a6",
    "urgent": "#dc2626",
}

_FALLBACK_LABEL_COLORS = [
    "#4f46e5", "#06b6d4", "#10b981", "#f59e0b",
    "#ec4899", "#8b5cf6", "#3b82f6", "#14b8a6",
]


def merge_round_logs(existing_logs: str, revision_round: int, new_logs: str) -> str:
    """按修正轮次拼接并持久化任务调试日志"""
    header = f"================ 第 {revision_round} 轮评估执行日志 ================"
    block = f"{header}\n{new_logs.strip()}" if new_logs and new_logs.strip() else header
    if existing_logs and existing_logs.strip():
        return f"{existing_logs.strip()}\n\n{block}"
    return block


def get_contrast_text_color(hex_color: str) -> str:
    """根据背景十六进制色值计算高对比度文字颜色（深色或纯白）"""
    cleaned = (hex_color or "").lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(c * 2 for c in cleaned)
    if len(cleaned) != 6:
        return "#ffffff"
    try:
        r = int(cleaned[0:2], 16)
        g = int(cleaned[2:4], 16)
        b = int(cleaned[4:6], 16)
    except ValueError:
        return "#ffffff"
    luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    return "#0f172a" if luminance > 0.65 else "#ffffff"


def attach_label_badges(tasks_iterable, label_cache: dict) -> None:
    """为任务对象附加带色彩的标签徽章数据（优先使用 GitLab 缓存色值，否则使用语义调色板）"""
    project_color_maps: dict[int, dict[str, str]] = {}
    for task in tasks_iterable:
        pid = task.project_id
        if pid not in project_color_maps:
            cached = label_cache.get(pid)
            if cached and isinstance(cached[1], list):
                project_color_maps[pid] = {
                    str(item.get("name", "")): str(item.get("color") or "")
                    for item in cached[1]
                    if item.get("name")
                }
            else:
                project_color_maps[pid] = {}

        color_map = project_color_maps[pid]
        badges = []
        for lbl in (task.labels or []):
            name = str(lbl)
            hex_color = color_map.get(name) or _DEFAULT_LABEL_PALETTE.get(name.lower())
            if not hex_color:
                idx = sum(ord(ch) for ch in name) % len(_FALLBACK_LABEL_COLORS)
                hex_color = _FALLBACK_LABEL_COLORS[idx]
            badges.append({
                "name": name,
                "color": hex_color,
                "text_color": get_contrast_text_color(hex_color),
            })
        task.label_badges = badges


def recover_orphaned_evaluating_tasks(tasks_iterable, dispatch_fn) -> None:
    """检测并恢复因服务重启或异常中断而滞留在 AI评估中(EVALUATING) 的孤儿任务"""
    now = timezone.now()
    stale_cutoff = now - timedelta(seconds=_ORPHAN_TIMEOUT_SECONDS)

    for task in tasks_iterable:
        if task.status != TaskStatus.EVALUATING:
            continue

        task_id_str = str(task.id)
        with ACTIVE_TASKS_LOCK:
            is_active = task_id_str in ACTIVE_ADMISSION_TASKS
        if is_active:
            continue

        is_pre_boot = bool(task.updated_at and task.updated_at < _SERVER_BOOT_TIME)
        is_timed_out = bool(task.updated_at and task.updated_at < stale_cutoff)
        if not (is_pre_boot or is_timed_out):
            continue

        recovery_marker = f"[AUTO-RECOVERY R{task.revision_round}]"
        recovery_count = (task.execution_logs or "").count(recovery_marker)
        if recovery_count < 3 and is_pre_boot:
            logger.warning(
                f"检测到孤儿评估任务 {task_id_str} (updated_at={task.updated_at}, 第{recovery_count + 1}次恢复)，自动重新拉起评估"
            )
            task.execution_logs = merge_round_logs(
                task.execution_logs,
                task.revision_round,
                f"{recovery_marker} 检测到后台服务曾重启导致评估线程中断，系统已自动重新拉起评估（第 {recovery_count + 1} 次）...",
            )
            task.updated_at = now
            task.save(update_fields=["execution_logs", "updated_at"])
            dispatch_fn(task_id_str, async_exec=True)
        elif recovery_count == 0 and is_timed_out:
            logger.warning(f"检测到超时评估任务 {task_id_str} (updated_at={task.updated_at})，尝试自动重新拉起评估")
            task.execution_logs = merge_round_logs(
                task.execution_logs,
                task.revision_round,
                f"{recovery_marker} 检测到评估任务长时间无响应，系统已自动重新拉起评估...",
            )
            task.updated_at = now
            task.save(update_fields=["execution_logs", "updated_at"])
            dispatch_fn(task_id_str, async_exec=True)
        else:
            logger.error(f"任务 {task_id_str} 自动恢复后仍超时中断，收敛为驳回状态")
            task.status = TaskStatus.REJECTED
            task.error_message = "后台评估线程因服务重启或执行超时中断，请点击重新提交或稍后再试。"
            task.execution_logs = merge_round_logs(
                task.execution_logs,
                task.revision_round,
                f"[AUTO-RECOVERY TIMEOUT R{task.revision_round}] 自动恢复后仍未能完成，已终止阻塞状态。",
            )
            task.save(update_fields=["status", "error_message", "execution_logs", "updated_at"])


def _format_parent_context(revision_round: int, err_msg: str, notes: str) -> str | None:
    """格式化上一轮修正上下文，过滤系统内部异常干扰"""
    err = (err_msg or "").strip()
    note = (notes or "").strip()
    parts: list[str] = []
    if err and not err.startswith("流水线执行异常:"):
        parts.append(f"- 上一轮 (Round {revision_round - 1}) 拦截诊断反馈:\n{err}\n")
    if note:
        parts.append(f"- 上一轮架构师手记提示: {note}\n")
    return "".join(parts) if parts else None


def _extract_parent_context(task: CodingTask) -> str | None:
    if task.revision_round > 1 and isinstance(task.evaluation_result, dict) and "previous_rejection" in task.evaluation_result:
        prev_dec = task.evaluation_result.get("previous_decision") or {}
        return _format_parent_context(
            task.revision_round,
            task.evaluation_result.get("previous_rejection") or "",
            prev_dec.get("architect_notes") or "",
        )
    if task.parent_task:
        parent = task.parent_task
        parent_notes = ""
        if parent.evaluation_result and isinstance(parent.evaluation_result, dict):
            dec = parent.evaluation_result.get("decision") or {}
            parent_notes = dec.get("architect_notes") or ""
        return _format_parent_context(task.revision_round, parent.error_message or "", parent_notes)
    return None


def run_async_admission_pipeline(task_id: str) -> None:
    """后台驱动第一关准入审查流水线 (物理探查 + 架构师免克隆审查 + 建立 Issue)"""
    from django.db import connection

    connection.close()

    try:
        task = CodingTask.objects.get(id=task_id)
    except CodingTask.DoesNotExist:
        logger.error(f"异步任务不存在: {task_id}")
        return

    logger.info(f"启动准入流水线: Task ID={task_id}, 项目={task.project_name}, 分支={task.base_branch}")
    parent_context = _extract_parent_context(task)

    try:
        from app.evaluator.pipeline import TaskAdmissionPipeline

        pipeline = TaskAdmissionPipeline(use_architect_agent=True)
        res = pipeline.process_task_submission(
            project_id=task.project_id,
            base_branch=task.base_branch,
            title=task.title,
            raw_markdown=task.task_markdown,
            selected_labels=task.labels,
            priority=settings.DEFAULT_ISSUE_PRIORITY,
            creator_username=task.user.username,
            parent_task_context=parent_context,
            auto_create_issue=False,
            runtime_env=task.runtime_env,
        )

        round_logs = res.pop("execution_logs", "") if isinstance(res, dict) else ""
        stage1_tokens = res.pop("token_usage", None) if isinstance(res, dict) else None
        if isinstance(stage1_tokens, dict) and stage1_tokens:
            task.token_usage = {**stage1_tokens, "stage1": dict(stage1_tokens)}
        if res.get("can_proceed"):
            issue_info = res.get("issue") or {}
            raw_iid = issue_info.get("iid")
            try:
                parsed_iid = int(raw_iid) if raw_iid is not None else None
            except (ValueError, TypeError):
                parsed_iid = None

            if res.get("requires_confirmation") or parsed_iid is None:
                task.status = TaskStatus.CONFIRMING
                task.gitlab_issue_iid = None
                task.gitlab_issue_url = ""
                logger.info(f"Task {task_id} 准入通过，已生成拟建 Issue 预览等待确认立项")
            else:
                task.status = TaskStatus.QUEUED
                task.gitlab_issue_iid = parsed_iid
                task.gitlab_issue_url = issue_info.get("web_url", "")
                logger.info(f"Task {task_id} 准入通过并成功建单 Issue #{task.gitlab_issue_iid}")

            task.evaluation_result = res
            task.error_message = ""
            task.execution_logs = merge_round_logs(task.execution_logs, task.revision_round, round_logs)
            task.save(
                update_fields=[
                    "status",
                    "gitlab_issue_iid",
                    "gitlab_issue_url",
                    "evaluation_result",
                    "error_message",
                    "execution_logs",
                    "token_usage",
                    "updated_at",
                ]
            )
        else:
            task.status = TaskStatus.REJECTED
            task.error_message = res.get("message", "前置检查或方案冲突拦截")
            task.evaluation_result = res
            task.execution_logs = merge_round_logs(task.execution_logs, task.revision_round, round_logs)
            task.save(update_fields=["status", "error_message", "evaluation_result", "execution_logs", "token_usage", "updated_at"])
            logger.warning(f"Task {task_id} 准入被拦截驳回: {task.error_message}")
    except Exception as e:
        logger.error(f"Task {task_id} 执行异常: {e}", exc_info=True)
        task.status = TaskStatus.REJECTED
        task.error_message = f"流水线执行异常: {str(e)}"
        task.execution_logs = merge_round_logs(
            task.execution_logs,
            task.revision_round,
            f"[FATAL EXCEPTION] {str(e)}\n{traceback.format_exc()}",
        )
        task.save(update_fields=["status", "error_message", "execution_logs", "updated_at"])
    finally:
        with ACTIVE_TASKS_LOCK:
            ACTIVE_ADMISSION_TASKS.discard(str(task_id))
        connection.close()
