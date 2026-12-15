"""
orchestrator.py - 第二关端到端任务流水线编排器 (Worktree -> CoderRunner -> 本地预览 / 远端 MR)
"""
from __future__ import annotations

import inspect
import logging
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from django.db import close_old_connections

from app.agents.coder.nodes.reviewer import find_hollow_tests_in_diff
from app.agents.coder.runner import CoderRunner, get_coder_runner
from app.agents.coder.schemas import CoderStatus
from app.agents.coder.snapshot import (
    apply_snapshot,
    clear_snapshot,
    load_snapshot,
    load_snapshot_memory,
    save_snapshot,
)
from app.core.config import settings
from app.gitlab.issues import GitLabIssueService
from app.gitlab.merge_requests import GitLabMergeRequestService
from app.web.models import CodingTask, TaskStatus
from app.worktree.manager import WorktreeManager
from app.worktree.security import redact_secrets

logger = logging.getLogger(__name__)

_PLACEHOLDER_KEYS = {"", "placeholder_key", "your_llm_api_key_here"}


def _sanitize_branch_slug(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", (raw or "").strip().lower().replace("/", "-").replace("_", "-"))
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    return cleaned[:48].strip("-")


def _infer_branch_type(title: str) -> str:
    t = (title or "").strip()
    m = re.match(r"^(feat|fix|refactor|chore|docs|test|perf)\b", t, re.IGNORECASE)
    if m:
        return m.group(1).lower()
    if any(k in t.lower() for k in ("修复", "bug", "fix", "异常", "报错", "故障")):
        return "fix"
    if any(k in t.lower() for k in ("重构", "优化", "refactor", "清理")):
        return "refactor"
    if any(k in t.lower() for k in ("文档", "readme", "doc")):
        return "docs"
    if any(k in t.lower() for k in ("测试", "单测", "test")):
        return "test"
    return "feat"


def _extract_recommended_branch(task_markdown: str, evaluation_result: dict | None) -> str:
    if isinstance(evaluation_result, dict):
        eval_slug = str(evaluation_result.get("suggested_branch_slug") or "").strip()
        if eval_slug:
            return eval_slug
    m = re.search(
        r"(?:推荐分支|建议分支|分支名|branch)\s*[:：]\s*[`'\"]?([a-zA-Z0-9/_-]+)[`'\"]?",
        task_markdown or "",
        re.IGNORECASE,
    )
    return m.group(1).strip() if m else ""


def _suggest_branch_slug_with_llm(title: str, task_markdown: str) -> str:
    api_key = (getattr(settings, "LLM_API_KEY", "") or "").strip()
    if api_key in _PLACEHOLDER_KEYS:
        return ""
    try:
        from app.core.llm import create_chat_llm
        llm = create_chat_llm(
            api_key=api_key,
            temperature=0.1,
            max_tokens=1024,
            timeout=8,
            streaming=False,
            max_retries=0,
        )
        prompt = (
            "Generate a concise git branch suffix in English kebab-case (2 to 5 words, "
            "starting with a type like feat-, fix-, refactor-, chore-, docs-, test-). "
            "Output ONLY the branch suffix, nothing else.\n"
            f"Title: {title}\n"
            f"Context: {(task_markdown or '')[:400]}"
        )
        resp = llm.invoke(prompt)
        return _sanitize_branch_slug(str(getattr(resp, "content", resp) or ""))
    except Exception as exc:
        logger.debug(f"AI 分支命名降级为规则提取: {exc}")
        return ""


def build_target_branch(task: CodingTask) -> str:
    """生成以 Issue 编号开头的语义化分支名（如 1-feat-retry-button / 2-fix-calc）"""
    issue_prefix = str(task.gitlab_issue_iid) if task.gitlab_issue_iid else str(task.id)[:8]
    eval_res = task.evaluation_result if isinstance(task.evaluation_result, dict) else None

    recommended = _extract_recommended_branch(task.task_markdown, eval_res)
    slug = _sanitize_branch_slug(recommended)

    if not slug:
        slug = _suggest_branch_slug_with_llm(task.title, task.task_markdown)

    if not slug:
        branch_type = _infer_branch_type(task.title)
        title_body = re.sub(r"^[a-z]+(?:\([^)]*\))?:\s*", "", (task.title or "").strip(), flags=re.IGNORECASE)
        ascii_words = re.findall(r"[a-zA-Z0-9]+", title_body)
        tail = "-".join(w.lower() for w in ascii_words[:5]) or "task"
        slug = _sanitize_branch_slug(f"{branch_type}-{tail}" if not tail.startswith(f"{branch_type}-") else tail)

    if slug.startswith(f"{issue_prefix}-"):
        slug = slug[len(issue_prefix) + 1:]

    branch = f"{issue_prefix}-{slug or 'feat-task'}"
    if (task.revision_round or 1) > 1:
        branch = f"{branch}-r{task.revision_round}"
    return branch[:64].strip("-")


def verify_merge_readiness(
    wt_mgr: WorktreeManager,
    wt_path: Path,
    base_branch: str,
    diff_patch: str,
    changed_files: list[str],
) -> dict:
    """推送前合并审查：空变更检测 + git merge-tree 冲突预演 + 空壳测试检测"""
    empty_diff = not changed_files and not (diff_patch or "").strip()
    hollow_tests = find_hollow_tests_in_diff(diff_patch)
    has_conflicts = False
    conflict_files: list[str] = []
    if hasattr(wt_mgr, "check_merge_conflicts"):
        try:
            has_conflicts, conflict_files = wt_mgr.check_merge_conflicts(wt_path, base_branch)
        except Exception as exc:
            logger.warning(f"merge-tree 冲突预演跳过: {exc}")

    issues: list[str] = []
    if empty_diff:
        issues.append("代码变更为空")
    if has_conflicts:
        issues.append(f"与基准分支 {base_branch} 存在合并冲突: {', '.join(conflict_files[:5])}")
    if hollow_tests:
        issues.append(f"检测到空壳测试函数: {', '.join(hollow_tests)}")

    merge_ready = not issues
    return {
        "merge_ready": merge_ready,
        "has_conflicts": has_conflicts,
        "conflict_files": conflict_files,
        "empty_diff": empty_diff,
        "hollow_tests": hollow_tests,
        "summary": "合并前审查通过，已推送分支至远端" if merge_ready else "；".join(issues),
    }


class PipelineDispatcher:
    """管理并发编码任务线程池、中止信号与僵尸任务恢复"""

    def __init__(self, max_workers: int | None = None) -> None:
        workers = max_workers or settings.MAX_CONCURRENT_TASKS
        self._executor = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="abpilot-coder")
        self._lock = threading.Lock()
        self._active_tasks: dict[str, Future] = {}

    def is_running(self, task_id: str) -> bool:
        with self._lock:
            fut = self._active_tasks.get(str(task_id))
            return bool(fut and not fut.done())

    def submit_task(
        self,
        task_id: str,
        *,
        human_guidance: str = "",
        async_exec: bool = True,
        runner: Optional[CoderRunner] = None,
        worktree_manager: Optional[WorktreeManager] = None,
    ) -> Optional[Future]:
        tid = str(task_id)
        with self._lock:
            existing = self._active_tasks.get(tid)
            if existing and not existing.done():
                logger.info(f"任务 {tid} 已在执行队列中，忽略重复提交")
                return existing

        if not async_exec:
            self._execute_task(
                tid,
                human_guidance=human_guidance,
                runner=runner,
                worktree_manager=worktree_manager,
            )
            return None

        future = self._executor.submit(
            self._execute_task,
            tid,
            human_guidance=human_guidance,
            runner=runner,
            worktree_manager=worktree_manager,
        )
        with self._lock:
            self._active_tasks[tid] = future
        future.add_done_callback(lambda _f: self._cleanup_future(tid))
        return future

    def _cleanup_future(self, task_id: str) -> None:
        with self._lock:
            self._active_tasks.pop(str(task_id), None)

    def request_cancel(self, task_id: str) -> bool:
        """向指定任务发送优雅中止信号"""
        close_old_connections()
        updated = CodingTask.objects.filter(id=task_id).update(cancel_requested=True)
        return updated > 0

    def recover_stale_tasks(self) -> int:
        """服务启动或看板加载时，恢复因进程意外重启滞留在 RUNNING/TESTING 的僵尸任务"""
        close_old_connections()
        stale_qs = CodingTask.objects.filter(status__in=[TaskStatus.RUNNING, TaskStatus.TESTING])
        recovered = 0
        for task in stale_qs:
            tid = str(task.id)
            if self.is_running(tid):
                continue
            task.status = TaskStatus.FAILED
            task.error_message = "后台编码进程因服务重启意外中断，请点击「重试编码」继续。"
            task.execution_logs = ((task.execution_logs or "") + "\n[RECOVERY] 检测到僵尸运行态，已重置为 FAILED").strip()
            task.save(update_fields=["status", "error_message", "execution_logs", "updated_at"])
            recovered += 1
        return recovered

    def _resolve_clone_url(self, task: CodingTask) -> str:
        eval_res = task.evaluation_result if isinstance(task.evaluation_result, dict) else {}
        if eval_res.get("clone_url"):
            return str(eval_res["clone_url"])
        from app.gitlab.client import GitLabClient
        project = GitLabClient.get_project(task.project_id)
        return str(project.http_url_to_repo)

    def _execute_task(
        self,
        task_id: str,
        *,
        human_guidance: str = "",
        runner: Optional[CoderRunner] = None,
        worktree_manager: Optional[WorktreeManager] = None,
    ) -> None:
        close_old_connections()
        wt_mgr: Optional[WorktreeManager] = None
        wt_path: Optional[Path] = None
        target_branch = ""
        project_id = 0

        try:
            wt_mgr = worktree_manager or WorktreeManager()
            coder_runner = runner or get_coder_runner()
            task = CodingTask.objects.get(id=task_id)
            project_id = task.project_id
            target_branch = build_target_branch(task)

            task.status = TaskStatus.RUNNING
            task.cancel_requested = False
            task.error_message = ""
            task.target_branch = target_branch
            task.save(update_fields=["status", "cancel_requested", "error_message", "target_branch", "updated_at"])

            clone_url = self._resolve_clone_url(task)
            wt_path = wt_mgr.create_worktree(
                task_id=str(task.id),
                project_id=task.project_id,
                clone_url=clone_url,
                base_branch=task.base_branch,
                branch_name=target_branch,
            )

            # 断点续跑：若存在上次中断前保存的 Worktree 补丁快照或跨轮记忆，则在新建 Worktree 内自动还原
            saved_memory = ""
            try:
                saved_memory = load_snapshot_memory(task_id)
                saved_patch = load_snapshot(task_id)
                if saved_patch.strip():
                    restored, restore_msg = apply_snapshot(task_id, wt_path)
                    if restored:
                        logger.info(f"任务 {task_id} 已恢复上次中断前的 Worktree 补丁快照，继续断点续跑")
                    else:
                        logger.warning(f"任务 {task_id} 恢复补丁快照失败，本次从干净工作区重新编码: {restore_msg}")
                        clear_snapshot(task_id)
                        saved_memory = ""
            except Exception as restore_exc:
                logger.warning(f"任务 {task_id} 快照恢复流程异常（忽略并继续）: {restore_exc}")

            log_buffer: list[str] = []
            last_flush = [time.monotonic()]

            def _flush_logs(force: bool = False) -> None:
                now = time.monotonic()
                if not force and (now - last_flush[0]) < 1.5:
                    return
                if not log_buffer:
                    return
                close_old_connections()
                chunk = "\n".join(log_buffer)
                log_buffer.clear()
                last_flush[0] = now
                t_obj = CodingTask.objects.filter(id=task_id).values_list("execution_logs", flat=True).first() or ""
                merged = f"{t_obj}\n{chunk}".strip() if t_obj else chunk
                CodingTask.objects.filter(id=task_id).update(execution_logs=merged)

            def _log_cb(line: str) -> None:
                log_buffer.append(redact_secrets(line))
                _flush_logs(force=False)

            def _cancel_checker() -> bool:
                close_old_connections()
                return bool(
                    CodingTask.objects.filter(id=task_id).values_list("cancel_requested", flat=True).first()
                )

            run_kwargs: dict[str, Any] = {
                "evaluation_result": task.evaluation_result,
                "cancel_checker": _cancel_checker,
                "log_callback": _log_cb,
                "human_guidance": human_guidance,
            }
            if saved_memory:
                try:
                    sig_params = inspect.signature(coder_runner.run).parameters
                    if "compacted_memory" in sig_params or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
                    ):
                        run_kwargs["compacted_memory"] = saved_memory
                except (TypeError, ValueError):
                    pass

            result = coder_runner.run(
                wt_path,
                task.task_markdown,
                **run_kwargs,
            )
            _flush_logs(force=True)

            close_old_connections()
            task = CodingTask.objects.get(id=task_id)
            prev_stage1 = task.token_usage.get("stage1") if isinstance(task.token_usage, dict) else None
            s2_tokens = dict(result.token_usage or {})
            if isinstance(prev_stage1, dict) and prev_stage1:
                task.token_usage = {
                    "prompt_tokens": int(s2_tokens.get("prompt_tokens", 0)) + int(prev_stage1.get("prompt_tokens", 0)),
                    "cached_tokens": int(s2_tokens.get("cached_tokens", 0)) + int(prev_stage1.get("cached_tokens", 0)),
                    "completion_tokens": int(s2_tokens.get("completion_tokens", 0)) + int(prev_stage1.get("completion_tokens", 0)),
                    "total_tokens": int(s2_tokens.get("total_tokens", 0)) + int(prev_stage1.get("total_tokens", 0)),
                    "stage1": prev_stage1,
                    "stage2": s2_tokens,
                }
            else:
                task.token_usage = s2_tokens
            tok_line = (
                f"[STAGE 2 TOKEN USAGE] prompt={s2_tokens.get('prompt_tokens', 0)} | "
                f"cached={s2_tokens.get('cached_tokens', 0)} | "
                f"completion={s2_tokens.get('completion_tokens', 0)} | "
                f"total={s2_tokens.get('total_tokens', 0)} | "
                f"全链路总计={task.token_usage.get('total_tokens', 0)}"
            )
            task.execution_logs = f"{task.execution_logs.rstrip()}\n{tok_line}" if task.execution_logs else tok_line
            task.coder_preview = {
                "diff_patch": result.diff_patch,
                "changed_files": result.changed_files,
                "is_draft_mr": result.is_draft_mr,
                "summary": result.summary,
                "review_report": result.review_report,
                "test_output": (getattr(result, "test_output", "") or "")[-3000:],
                "escalation_reason": result.escalation_reason,
                "loop_count": result.loop_count,
                "target_branch": target_branch,
                "eval_metrics": result.eval_metrics,
            }

            if result.status == CoderStatus.SUCCESS:
                raw_title = (task.title or "").strip()
                has_cc_prefix = bool(
                    re.match(
                        r"^(feat|fix|refactor|chore|docs|test|perf|style|build|ci)(\([^)]+\))?:\s*",
                        raw_title,
                        re.IGNORECASE,
                    )
                )
                base_msg = raw_title if has_cc_prefix else f"{_infer_branch_type(raw_title)}: {raw_title}"
                commit_msg = (
                    f"{base_msg} (Closes #{task.gitlab_issue_iid})"
                    if task.gitlab_issue_iid
                    else base_msg
                )
                commit_sha = wt_mgr.commit_local(wt_path, commit_msg)
                merge_check = verify_merge_readiness(
                    wt_mgr,
                    wt_path,
                    task.base_branch,
                    result.diff_patch,
                    result.changed_files,
                )
                task.coder_preview["commit_sha"] = commit_sha
                task.coder_preview["merge_check"] = merge_check
                if merge_check["merge_ready"]:
                    wt_mgr.push_branch(wt_path, target_branch)
                    token_val = (getattr(settings, "GITLAB_PRIVATE_TOKEN", "") or "").strip()
                    if token_val and "placeholder" not in token_val:
                        try:
                            mr_info = GitLabMergeRequestService.create_or_update_merge_request(
                                project_id=task.project_id,
                                source_branch=target_branch,
                                target_branch=task.base_branch,
                                title=base_msg,
                                issue_iid=task.gitlab_issue_iid,
                                is_draft=bool(result.is_draft_mr),
                                reviewer_username=getattr(task.user, "username", ""),
                                labels=task.labels,
                                summary=result.summary,
                                review_report=result.review_report,
                                changed_files=result.changed_files,
                                task_markdown=task.task_markdown,
                                test_output=getattr(result, "test_output", ""),
                            )
                            task.gitlab_mr_iid = mr_info.get("iid")
                            task.gitlab_mr_url = mr_info.get("web_url", "")
                            task.coder_preview["mr"] = mr_info
                            mr_log = f"[MR] 已自动创建/更新 Merge Request !{task.gitlab_mr_iid} ({target_branch} -> {task.base_branch}): {task.gitlab_mr_url}"
                            task.execution_logs = f"{task.execution_logs.rstrip()}\n{mr_log}" if task.execution_logs else mr_log
                        except Exception as mr_exc:
                            safe_mr_err = redact_secrets(str(mr_exc))
                            logger.warning(f"任务 {task_id} 创建 MR 失败（分支已推送）: {safe_mr_err}")
                            task.coder_preview["mr_error"] = safe_mr_err
                            mr_warn = f"[MR] 分支已推送，但自动创建 MR 失败: {safe_mr_err}"
                            task.execution_logs = f"{task.execution_logs.rstrip()}\n{mr_warn}" if task.execution_logs else mr_warn
                    task.status = TaskStatus.SUCCESS
                    # 任务成功后清理快照，避免下次误恢复旧补丁
                    clear_snapshot(task_id)
                else:
                    task.status = TaskStatus.FAILED
                    task.error_message = f"推送前合并审查未通过：{merge_check['summary']}"
            elif result.status == CoderStatus.NEEDS_HUMAN:
                task.status = TaskStatus.FAILED
                task.error_message = result.escalation_reason or "编码执行受阻失败"
            else:
                task.status = TaskStatus.FAILED
                task.error_message = result.summary or "编码执行失败"

            # 非成功终态（失败/中止/需人工）保存非空 Worktree 补丁快照与跨轮记忆，供下次「重试编码」还原续跑
            if task.status != TaskStatus.SUCCESS:
                save_snapshot(task_id, wt_path, compacted_memory=getattr(result, "compacted_memory", ""))

            # 将编码与验证结果（白盒报告）自动回写到关联 GitLab Issue 评论区
            token_val = (getattr(settings, "GITLAB_PRIVATE_TOKEN", "") or "").strip()
            if task.gitlab_issue_iid and token_val and "placeholder" not in token_val:
                note_body = GitLabIssueService.build_verification_note(
                    passed=(task.status == TaskStatus.SUCCESS),
                    branch_name=target_branch,
                    base_branch=task.base_branch,
                    commit_sha=str(task.coder_preview.get("commit_sha") or ""),
                    mr_iid=task.gitlab_mr_iid,
                    mr_url=task.gitlab_mr_url,
                    changed_files=result.changed_files,
                    summary=result.summary,
                    test_output=getattr(result, "test_output", ""),
                    review_report=result.review_report,
                    error_message=task.error_message,
                    total_tokens=int((task.token_usage or {}).get("total_tokens", 0)),
                )
                if GitLabIssueService.add_issue_note(task.project_id, task.gitlab_issue_iid, note_body):
                    note_log = f"[Issue] 已将验证报告回写至 Issue #{task.gitlab_issue_iid} 评论区"
                    task.execution_logs = f"{task.execution_logs.rstrip()}\n{note_log}" if task.execution_logs else note_log

            task.save(update_fields=[
                "status",
                "error_message",
                "gitlab_mr_iid",
                "gitlab_mr_url",
                "token_usage",
                "coder_preview",
                "execution_logs",
                "updated_at",
            ])

        except Exception as exc:
            logger.exception(f"任务 {task_id} 编排执行异常")
            close_old_connections()
            safe_err = redact_secrets(str(exc))
            CodingTask.objects.filter(id=task_id).update(
                status=TaskStatus.FAILED,
                error_message=f"流水线编排异常: {safe_err}",
            )
        finally:
            if wt_mgr is not None and wt_path is not None and project_id:
                try:
                    wt_mgr.cleanup_worktree(wt_path, project_id=project_id, branch_name=target_branch or None)
                except Exception as cleanup_exc:
                    logger.warning(f"清理 worktree 失败 ({task_id}): {cleanup_exc}")
            close_old_connections()


_dispatcher_singleton: Optional[PipelineDispatcher] = None
_dispatcher_lock = threading.Lock()


def get_dispatcher() -> PipelineDispatcher:
    global _dispatcher_singleton
    with _dispatcher_lock:
        if _dispatcher_singleton is None:
            _dispatcher_singleton = PipelineDispatcher()
        return _dispatcher_singleton
