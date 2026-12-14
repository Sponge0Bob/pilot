"""
army.py - Level 4-5 多 Worktree 并行军团编排节点与非阻塞共享公告板
"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from deepagents import create_deep_agent
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool

from app.agents.coder.context.token_manager import TokenTracker
from app.agents.coder.nodes.coder_node import (
    _CoderLoopWatchdog,
    _build_coordination_tools,
)
from app.agents.coder.prompts import build_coder_system_prompt
from app.agents.coder.sandbox_backend import WorktreeSandboxBackend
from app.agents.coder.schemas import CoderStatus
from app.agents.coder.state import CoderGraphState
from app.core.config import settings
from app.worktree.manager import WorktreeManager, capture_worktree_diff


def _extract_msg_text(msg: Any) -> str:
    content = getattr(msg, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        return "\n".join(parts)
    return str(content or "")


def _summarize_tool_args(tool_name: str, args: dict[str, Any]) -> str:
    if not isinstance(args, dict):
        return str(args)[:80]
    if tool_name == "execute":
        return str(args.get("command") or "")[:100]
    for key in ("file_path", "path", "topic", "pattern"):
        if key in args:
            return f"{key}={str(args[key])[:80]}"
    return json.dumps(args, ensure_ascii=False, default=str)[:80]


class SharedMessageBoard:
    """线程安全的非阻塞共享公告板，供并行 Worker 实时同步契约变更与接口状态"""

    def __init__(
        self,
        *,
        max_messages: int = 60,
        log_cb: Callable[[str], None] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._messages: list[dict[str, Any]] = []
        self._seq = 0
        self._max_messages = max(10, int(max_messages))
        self._log_cb = log_cb

    def post(self, sender: str, topic: str, content: str) -> dict[str, Any]:
        clean_sender = str(sender or "worker").strip() or "worker"
        clean_topic = str(topic or "general").strip() or "general"
        clean_content = str(content or "").strip()
        if not clean_content:
            return {"ok": False, "error": "公告内容不能为空"}

        with self._lock:
            if len(self._messages) >= self._max_messages:
                return {
                    "ok": False,
                    "error": f"公告板已达上限 ({self._max_messages} 条)，请直接基于现有契约完成开发",
                }
            self._seq += 1
            entry = {
                "seq": self._seq,
                "sender": clean_sender,
                "topic": clean_topic,
                "content": clean_content[:1200],
                "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S"),
            }
            self._messages.append(entry)

        if self._log_cb:
            preview = clean_content.replace("\n", " ")[:160]
            self._log_cb(f"[Board] #{entry['seq']} {clean_sender} [{clean_topic}]: {preview}")
        return {"ok": True, "entry": entry}

    def read(self, since_seq: int = 0, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            items = [m for m in self._messages if m["seq"] > since_seq]
            return items[-max(1, min(limit, 50)):]

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._messages)

    def build_tools(self, worker_id: str) -> list[Any]:
        board = self

        @tool
        def post_board_message(topic: str, content: str) -> str:
            """向并行军团共享公告板发送非阻塞通知（如导出接口签名、Schema 变更、阻塞说明）。"""
            res = board.post(worker_id, topic, content)
            if not res.get("ok"):
                return f"发送失败: {res.get('error')}"
            return f"已发布到共享公告板 (seq={res['entry']['seq']})"

        @tool
        def read_board_messages(since_seq: int = 0) -> str:
            """非阻塞读取并行军团共享公告板上的最新消息（可传 since_seq 仅看新消息）。"""
            msgs = board.read(since_seq=since_seq)
            if not msgs:
                return "当前没有新的公告板消息。"
            return json.dumps(msgs, ensure_ascii=False, indent=2)

        return [post_board_message, read_board_messages]


def _build_worker_prompt(
    state: CoderGraphState,
    subtask: dict[str, Any],
    shared_contract: str,
) -> str:
    worker_id = subtask.get("id", "w1")
    title = subtask.get("title", "")
    description = subtask.get("goal") or subtask.get("description") or ""
    target_files = subtask.get("target_files") or []
    return (
        f"你是并行军团中的子智能体 Worker `{worker_id}`，当前在独立隔离的子 Worktree 中工作。\n\n"
        f"## 整体需求\n{state.get('requirement_title', '')}\n\n"
        f"## 军团共享接口契约\n{shared_contract or '无特殊跨模块契约，请严格保持接口兼容。'}\n\n"
        f"## 你的专属子任务\n"
        f"- 任务编号：{worker_id}\n"
        f"- 任务标题：{title}\n"
        f"- 负责文件：{target_files or '由你根据仓库结构自主定位'}\n"
        f"- 具体要求：{description}\n\n"
        f"## 协作与防卡死要求\n"
        f"1. 仅修改你负责范围相关的代码，避免无故改动其他 Worker 的文件。\n"
        f"2. 如需调整共享接口或提醒其他 Worker，请调用 `post_board_message`（非阻塞，发完继续干活）；"
        f"需要了解队友进展时可调用 `read_board_messages`。\n"
        f"3. 严禁无限等待队友消息；完成修改并自测后，调用 `declare_verification_commands` 登记测试命令并立即结束输出总结。"
    )


def _run_single_worker(
    *,
    state: CoderGraphState,
    subtask: dict[str, Any],
    shared_contract: str,
    parent_wt: Path,
    wt_mgr: WorktreeManager,
    llm: Any,
    board: SharedMessageBoard,
    token_tracker: TokenTracker,
    tracker_lock: threading.Lock,
    cancel_checker: Callable[[], bool] | None,
    log_cb: Callable[[str], None] | None,
    agent_factory: Callable[..., Any] | None,
    worker_timeout_sec: float,
) -> dict[str, Any]:
    worker_id = str(subtask.get("id") or "w1")
    title = str(subtask.get("title") or worker_id)
    sub_wt: Path | None = None
    sub_branch: str | None = None
    declared_cmds: list[str] = []
    escalations: list[str] = []

    def emit(msg: str) -> None:
        if log_cb:
            log_cb(f"[Worker:{worker_id}] {msg}")

    try:
        sub_wt, sub_branch = wt_mgr.create_sub_worktree(parent_wt, worker_id)
        emit(f"已创建隔离子 Worktree: {sub_wt.name} (分支 {sub_branch})")

        worker_backend = WorktreeSandboxBackend(worktree_root=sub_wt)
        tools = _build_coordination_tools(declared_cmds, escalations) + board.build_tools(worker_id)
        sys_prompt = build_coder_system_prompt()
        factory = agent_factory or create_deep_agent
        agent = factory(
            model=llm,
            backend=worker_backend,
            tools=tools,
            system_prompt=sys_prompt,
        )

        worker_prompt = _build_worker_prompt(state, subtask, shared_contract)
        recursion_limit = int(state.get("recursion_limit") or 60)
        watchdog = _CoderLoopWatchdog()
        deadline = time.monotonic() + max(30.0, worker_timeout_sec)
        final_text = ""
        watchdog_reason: str | None = None

        for chunk in agent.stream(
            {"messages": [HumanMessage(content=worker_prompt)]},
            config={"recursion_limit": recursion_limit},
            stream_mode="updates",
        ):
            if cancel_checker and cancel_checker():
                emit("收到取消信号，终止子任务")
                return {
                    "id": worker_id,
                    "title": title,
                    "status": "cancelled",
                    "sub_wt": sub_wt,
                    "sub_branch": sub_branch,
                    "changed_files": [],
                    "declared_commands": declared_cmds,
                    "summary": "",
                    "error": "任务已被用户取消",
                }
            if time.monotonic() > deadline:
                emit(f"达到单 Worker 超时上限 ({int(worker_timeout_sec)}s)，强制收口")
                return {
                    "id": worker_id,
                    "title": title,
                    "status": "timeout",
                    "sub_wt": sub_wt,
                    "sub_branch": sub_branch,
                    "changed_files": [],
                    "declared_commands": declared_cmds,
                    "summary": final_text,
                    "error": f"Worker {worker_id} 执行超时 ({int(worker_timeout_sec)}s)",
                }

            for node_name, node_data in (chunk or {}).items():
                if not isinstance(node_data, dict):
                    continue
                msgs = node_data.get("messages") or []
                if hasattr(msgs, "value"):
                    msgs = msgs.value
                if not isinstance(msgs, list):
                    msgs = [msgs]

                for m in msgs:
                    with tracker_lock:
                        token_tracker.record_usage(m)
                    msg_type = getattr(m, "type", "") or m.__class__.__name__.lower()
                    if "ai" in msg_type:
                        tcalls = getattr(m, "tool_calls", None) or []
                        if tcalls:
                            for tc in tcalls:
                                tname = tc.get("name", "unknown")
                                emit(f"[Agent->Tool] {tname}({_summarize_tool_args(tname, tc.get('args') or {})})")
                            reason = watchdog.record_tool_calls(tcalls)
                            if reason:
                                watchdog_reason = reason
                                emit(f"[Watchdog] {reason}")
                        text = _extract_msg_text(m).strip()
                        if text:
                            final_text = text
                    elif "tool" in msg_type:
                        tname = getattr(m, "name", "tool")
                        text = _extract_msg_text(m).strip()
                        reason = watchdog.record_tool_result(text, tool_name=tname)
                        if reason:
                            watchdog_reason = reason
                            emit(f"[Watchdog] {reason}")

                if watchdog_reason:
                    break
            if watchdog_reason:
                break

        if escalations:
            emit(f"请求人工介入: {escalations[-1]}")
            return {
                "id": worker_id,
                "title": title,
                "status": "escalated",
                "sub_wt": sub_wt,
                "sub_branch": sub_branch,
                "changed_files": [],
                "declared_commands": declared_cmds,
                "summary": escalations[-1],
                "error": escalations[-1],
            }

        _, changed_files = capture_worktree_diff(sub_wt, redact=True)
        if changed_files:
            wt_mgr.commit_local(sub_wt, f"chore(army): worker {worker_id} - {title[:50]}")
            emit(f"已完成编码并提交子分支变更 ({len(changed_files)} 个文件)")
        else:
            emit("子任务完成，未产生文件变更")

        return {
            "id": worker_id,
            "title": title,
            "status": "completed",
            "sub_wt": sub_wt,
            "sub_branch": sub_branch,
            "changed_files": changed_files,
            "declared_commands": declared_cmds,
            "summary": final_text or f"Worker {worker_id} 完成",
            "error": "",
        }
    except Exception as exc:
        emit(f"执行异常: {exc}")
        return {
            "id": worker_id,
            "title": title,
            "status": "failed",
            "sub_wt": sub_wt,
            "sub_branch": sub_branch,
            "changed_files": [],
            "declared_commands": declared_cmds,
            "summary": "",
            "error": str(exc),
        }


def army_node(
    state: CoderGraphState,
    *,
    llm: Any,
    backend: WorktreeSandboxBackend,
    token_tracker: TokenTracker,
    cancel_checker: Callable[[], bool] | None = None,
    log_cb: Callable[[str], None] | None = None,
    agent_factory: Callable[..., Any] | None = None,
    worktree_manager: WorktreeManager | None = None,
    worker_timeout_sec: float | None = None,
) -> dict[str, Any]:
    """Level 4-5 并行军团执行节点：多子 Worktree 并发编码 + 共享公告板通信 + 合入主 Worktree"""
    subtasks = list(state.get("subtasks") or [])[:4]
    shared_contract = str(state.get("shared_contract") or "").strip()
    parent_wt = Path(backend.worktree_root).resolve()
    wt_mgr = worktree_manager or WorktreeManager()
    timeout_sec = float(worker_timeout_sec or getattr(settings, "LLM_TIMEOUT", 600) or 600)

    logs = list(state.get("logs") or [])
    start_msg = f"[Army] 启动并行军团模式：共 {len(subtasks)} 个子任务并发执行"
    logs.append(start_msg)
    if log_cb:
        log_cb(start_msg)

    board = SharedMessageBoard(max_messages=60, log_cb=log_cb)
    if shared_contract:
        board.post("coordinator", "contract", shared_contract)

    tracker_lock = threading.Lock()
    results_by_id: dict[str, dict[str, Any]] = {}
    sub_worktrees: list[tuple[Path, str | None]] = []

    try:
        max_workers = max(1, min(len(subtasks), 4))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_map = {
                pool.submit(
                    _run_single_worker,
                    state=state,
                    subtask=st,
                    shared_contract=shared_contract,
                    parent_wt=parent_wt,
                    wt_mgr=wt_mgr,
                    llm=llm,
                    board=board,
                    token_tracker=token_tracker,
                    tracker_lock=tracker_lock,
                    cancel_checker=cancel_checker,
                    log_cb=log_cb,
                    agent_factory=agent_factory,
                    worker_timeout_sec=timeout_sec,
                ): str(st.get("id") or f"w{idx + 1}")
                for idx, st in enumerate(subtasks)
            }
            for fut in as_completed(future_map):
                wid = future_map[fut]
                res = fut.result()
                results_by_id[wid] = res
                if res.get("sub_wt"):
                    sub_worktrees.append((Path(res["sub_wt"]), res.get("sub_branch")))

        ordered_results = [
            results_by_id.get(str(st.get("id") or f"w{idx + 1}"), {})
            for idx, st in enumerate(subtasks)
        ]

        # 按计划顺序将各子分支合入主任务 Worktree
        base_head_sha = wt_mgr._run_git(["-C", str(parent_wt), "rev-parse", "HEAD"]).stdout.strip()
        merge_conflicts: list[str] = []
        merged_files: list[str] = []
        all_declared_cmds: list[str] = list(state.get("declared_test_commands") or [])
        for res in ordered_results:
            for cmd in res.get("declared_commands") or []:
                if cmd not in all_declared_cmds:
                    all_declared_cmds.append(cmd)
            if res.get("status") != "completed" or not res.get("changed_files") or not res.get("sub_branch"):
                continue

            ok, conflicts = wt_mgr.merge_sub_worktree_branch(
                parent_wt,
                res["sub_branch"],
                f"chore(army): merge worker {res['id']}",
            )
            if not ok:
                merge_conflicts.extend(conflicts)
                conflict_msg = f"[Army] 子分支 {res['sub_branch']} 合并冲突: {conflicts}，将交由单兵节点统一解决"
                logs.append(conflict_msg)
                if log_cb:
                    log_cb(conflict_msg)
                break
            for f in res["changed_files"]:
                if f not in merged_files:
                    merged_files.append(f)

        # 若无冲突且已合入子分支，mixed 回退到合入前 HEAD，使所有变更回到工作区非暂存态，便于 capture_worktree_diff 完整捕获
        if not merge_conflicts and merged_files and base_head_sha:
            wt_mgr._run_git(["-C", str(parent_wt), "reset", "--mixed", base_head_sha])

        diff_patch, final_changed = capture_worktree_diff(parent_wt, redact=True)
        for f in final_changed:
            if f not in merged_files:
                merged_files.append(f)

        cancelled = any(r.get("status") == "cancelled" for r in ordered_results)
        escalated = next((r for r in ordered_results if r.get("status") == "escalated"), None)
        failed_only = all(r.get("status") in {"failed", "timeout"} for r in ordered_results) and not merged_files

        sanitized_results = [
            {
                "id": r.get("id"),
                "title": r.get("title"),
                "status": r.get("status"),
                "changed_files": r.get("changed_files") or [],
                "summary": r.get("summary") or "",
                "error": r.get("error") or "",
            }
            for r in ordered_results
        ]

        if cancelled or (cancel_checker and cancel_checker()):
            return {
                "status": CoderStatus.FAILED.value,
                "summary": "任务已被用户取消",
                "worker_results": sanitized_results,
                "army_merge_conflicts": merge_conflicts,
                "token_usage": token_tracker.to_dict(),
                "logs": logs,
            }

        if escalated and not merged_files:
            reason = escalated.get("error") or "Worker 请求人工介入"
            return {
                "status": CoderStatus.NEEDS_HUMAN.value,
                "summary": reason,
                "escalation_reason": reason,
                "worker_results": sanitized_results,
                "army_merge_conflicts": merge_conflicts,
                "token_usage": token_tracker.to_dict(),
                "logs": logs,
            }

        if failed_only:
            errs = "; ".join(r.get("error") or r.get("status", "failed") for r in ordered_results)
            return {
                "status": CoderStatus.FAILED.value,
                "summary": f"并行军团子任务全部失败或超时: {errs}",
                "worker_results": sanitized_results,
                "army_merge_conflicts": merge_conflicts,
                "token_usage": token_tracker.to_dict(),
                "logs": logs,
            }

        summary_lines = [f"- [{r['id']}] {r['status']}: {r['title']} ({len(r['changed_files'])} files)" for r in sanitized_results]
        done_msg = f"[Army] 军团执行收口：共合并 {len(merged_files)} 个变更文件"
        logs.append(done_msg)
        if log_cb:
            log_cb(done_msg)

        return {
            "changed_files": merged_files,
            "diff_patch": diff_patch,
            "declared_test_commands": all_declared_cmds,
            "worker_results": sanitized_results,
            "army_merge_conflicts": merge_conflicts,
            "coder_summary": "并行军团执行结果：\n" + "\n".join(summary_lines),
            "token_usage": token_tracker.to_dict(),
            "logs": logs,
        }
    finally:
        for sub_wt, sub_branch in sub_worktrees:
            wt_mgr.cleanup_sub_worktree(parent_wt, sub_wt, sub_branch)
