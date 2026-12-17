"""
coder_node.py - 内部 deepagents Harness 执行节点
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Callable

from deepagents import create_deep_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.errors import GraphRecursionError

from app.agents.coder.context.compactor import compact_messages, compact_working_memory, needs_compaction, prune_old_tool_outputs
from app.agents.coder.context.token_manager import TokenTracker
from app.agents.coder.prompts import build_coder_system_prompt
from app.agents.coder.sandbox_backend import WorktreeSandboxBackend
from app.agents.coder.subagents import build_subagents_for_factory
from app.agents.coder.schemas import CoderStatus
from app.agents.coder.state import CoderGraphState
from app.core.config import settings
from app.worktree.manager import capture_worktree_diff

logger = logging.getLogger(__name__)


def _build_coordination_tools(declared_cmds_sink: list[str], escalation_sink: list[str]):
    @tool
    def declare_verification_commands(commands: list[str]) -> str:
        """向独立测试门禁声明你已完成验证的测试命令列表（如 ['pytest -q'] 或 ['conda run -n myenv pytest']）。"""
        cleaned = [str(c).strip() for c in (commands or []) if str(c).strip()]
        declared_cmds_sink.clear()
        declared_cmds_sink.extend(cleaned)
        return f"已登记 {len(cleaned)} 条验证命令: {cleaned}。请立即停止调用任何工具，直接输出简短完成总结！"

    @tool
    def escalate_to_human(reason: str) -> str:
        """仅当你真实阅读仓库代码并探测环境后，确认存在无法解决的业务歧义或缺失外部硬依赖时，请求人工介入。"""
        msg = str(reason or "").strip() or "Coder 确认存在无法自动解决的硬阻塞"
        escalation_sink.append(msg)
        return f"已记录人工介入请求: {msg}"

    return [declare_verification_commands, escalate_to_human]


_EXPLORE_TOOLS = {"ls", "glob", "grep", "read_file"}
_EDIT_TOOLS = {"edit_file", "write_file"}
_TRAIL_PIPE_RE = re.compile(r"(?:\s*\|\s*(?:tail|head|grep|egrep|awk|sed|wc|tee)\b[^\n]*)+$", re.IGNORECASE)


def _normalize_exec_cmd(cmd: str) -> str:
    """剥离末尾展示性管道后缀与 2>&1，用于识别同一测试命令的变体重复调用"""
    cleaned = re.sub(r"\s*2>&1\b", "", (cmd or "").strip())
    cleaned = _TRAIL_PIPE_RE.sub("", cleaned).strip()
    return re.sub(r"\s+", " ", cleaned)


class _CoderLoopWatchdog:
    """单轮流式看门狗：实时拦截同参重复、验证死循环、编辑乒乓、连续报错空转与单轮 Token 超限"""

    def __init__(self) -> None:
        self.declare_count_since_edit: int = 0
        self.exec_counts_since_edit: dict[str, int] = {}
        self.tool_sig_since_edit: dict[str, int] = {}
        self.edit_sig_total: dict[str, int] = {}
        self.consecutive_errors: int = 0
        self.total_errors: int = 0
        self.has_edited_this_round: bool = False
        self.explore_steps_since_edit: int = 0
        self.exec_probe_warned: bool = False
        self._pending_exec_soft_warn: bool = False

    def consume_exec_soft_warn(self) -> bool:
        """若当前触发的是首次 execute 探测重复，消费该软警告标记并重置探测计数"""
        if not self._pending_exec_soft_warn:
            return False
        self._pending_exec_soft_warn = False
        self.exec_probe_warned = True
        self.exec_counts_since_edit.clear()
        self.tool_sig_since_edit.clear()
        return True

    @staticmethod
    def _normalize_sig(name: str, args: dict[str, Any]) -> str:
        norm_args: dict[str, Any] = {}
        for k, v in (args or {}).items():
            if k in ("path", "file_path") and isinstance(v, str):
                norm_args[k] = v.strip().lstrip("./")
            elif name == "execute" and k == "command" and isinstance(v, str):
                norm_args[k] = _normalize_exec_cmd(v)
            else:
                norm_args[k] = v
        return f"{name}:{json.dumps(norm_args, sort_keys=True, ensure_ascii=False, default=str)}"

    def record_tool_calls(self, tcalls: list[dict[str, Any]]) -> str | None:
        for tc in tcalls:
            name = str(tc.get("name") or "")
            args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
            sig = self._normalize_sig(name, args)

            if name in ("edit_file", "write_file", "delete_file"):
                self.has_edited_this_round = True
                self.explore_steps_since_edit = 0
                self.declare_count_since_edit = 0
                self.exec_counts_since_edit.clear()
                self.tool_sig_since_edit.clear()
                self.edit_sig_total[sig] = self.edit_sig_total.get(sig, 0) + 1
                if self.edit_sig_total[sig] >= 3:
                    return "检测到相同文件编辑操作重复循环，已自动收口"
                continue

            self.tool_sig_since_edit[sig] = self.tool_sig_since_edit.get(sig, 0) + 1
            if name == "declare_verification_commands":
                self.declare_count_since_edit += 1
                if self.declare_count_since_edit >= 2:
                    return "检测到验证声明后重复调用声明工具，已自动收口进入独立门禁复核"
            elif name == "execute":
                norm_cmd = _normalize_exec_cmd(str(args.get("command") or ""))
                if norm_cmd:
                    self.exec_counts_since_edit[norm_cmd] = self.exec_counts_since_edit.get(norm_cmd, 0) + 1
                    cnt = self.exec_counts_since_edit[norm_cmd]
                    if self.declare_count_since_edit >= 1 and cnt >= 2:
                        self._pending_exec_soft_warn = False
                        return "检测到验证声明后重复调用测试工具，已自动收口进入独立门禁复核"
                    if cnt >= 4:
                        if self.declare_count_since_edit == 0 and not self.exec_probe_warned:
                            self._pending_exec_soft_warn = True
                        return "检测到连续重复执行同一命令，已自动收口进入独立门禁复核"

            if name in _EXPLORE_TOOLS and not self.has_edited_this_round:
                self.explore_steps_since_edit += 1
                if self.explore_steps_since_edit >= 12 and not self.exec_probe_warned:
                    self._pending_exec_soft_warn = True
                    return "已连续只读探索 12 步仍未修改代码，请立即收敛并开始编辑目标文件"

            if self.tool_sig_since_edit[sig] >= 3:
                if name in ("execute", "read_file") and self.declare_count_since_edit == 0 and not self.exec_probe_warned:
                    self._pending_exec_soft_warn = True
                return f"检测到重复调用相同工具与参数 ({name})，已自动收口"
        return None

    def record_tool_result(
        self,
        content: str,
        *,
        tool_name: str = "",
        status: str | None = None,
    ) -> str | None:
        is_exec_fail = tool_name == "execute" and (
            "[Command failed with exit code " in content
            or ("exit_code=" in content and "exit_code=0" not in content)
        )
        is_err = (
            status == "error"
            or content.startswith("Error:")
            or (tool_name == "execute" and content.startswith("沙箱安全拦截:"))
            or is_exec_fail
        )
        if is_err:
            self.consecutive_errors += 1
            self.total_errors += 1
        else:
            self.consecutive_errors = 0

        if self.consecutive_errors >= 5:
            return "检测到工具连续报错空转 (≥5次)，已自动收口"
        if self.total_errors >= 10:
            return "检测到单轮工具累计报错过多 (≥10次)，已自动收口"
        return None


def _compute_eval_metrics(out_messages: list[Any], declared_cmds: list[str]) -> tuple[dict[str, Any], list[str]]:
    """统计 Coder 本轮工具调用轨迹指标（先读后改、重复读、改后重测、报错计数）"""
    first_explore_idx: int | None = None
    first_edit_idx: int | None = None
    last_edit_idx: int | None = None
    last_exec_idx: int | None = None
    read_counts: dict[str, int] = {}
    tool_calls_total = 0
    tool_error_count = 0

    for msg in out_messages:
        m_type = getattr(msg, "type", "")
        if m_type == "ai":
            for tc in (getattr(msg, "tool_calls", None) or []):
                idx = tool_calls_total
                tool_calls_total += 1
                name = str(tc.get("name") or "")
                args = tc.get("args") or {}
                if name in _EXPLORE_TOOLS and first_explore_idx is None:
                    first_explore_idx = idx
                if name in _EDIT_TOOLS:
                    if first_edit_idx is None:
                        first_edit_idx = idx
                    last_edit_idx = idx
                if name == "execute":
                    last_exec_idx = idx
                if name == "read_file" and isinstance(args, dict):
                    raw_path = str(args.get("file_path") or args.get("path") or "").strip()
                    if raw_path:
                        norm_path = raw_path.lstrip("./")
                        read_counts[norm_path] = read_counts.get(norm_path, 0) + 1
        elif m_type == "tool":
            tname = getattr(msg, "name", "") or ""
            content = str(getattr(msg, "content", "") or "")
            is_exec_fail = tname == "execute" and (
                "[Command failed with exit code " in content
                or ("exit_code=" in content and "exit_code=0" not in content)
            )
            if getattr(msg, "status", None) == "error" or content.startswith("Error:") or (tname == "execute" and content.startswith("沙箱安全拦截:")) or is_exec_fail:
                tool_error_count += 1

    duplicate_read_count = sum(max(0, c - 1) for c in read_counts.values())
    explored_before_edit = (
        first_explore_idx is not None and first_explore_idx < first_edit_idx
        if first_edit_idx is not None
        else first_explore_idx is not None
    )
    verified_after_last_edit = (
        last_exec_idx is not None and last_exec_idx > last_edit_idx
        if last_edit_idx is not None
        else last_exec_idx is not None
    )
    metrics = {
        "explored_before_edit": explored_before_edit,
        "duplicate_read_count": duplicate_read_count,
        "verified_after_last_edit": verified_after_last_edit,
        "tool_calls_total": tool_calls_total,
        "tool_error_count": tool_error_count,
        "declared_commands_count": len(declared_cmds),
    }
    return metrics, sorted(read_counts.keys())


def _extract_verified_env_commands(
    out_messages: list[Any],
    existing: list[str] | None = None,
    limit: int = 12,
) -> list[str]:
    """确定性提取所有已成功执行 (exit_code=0) 的环境/工具/构建命令，跨轮永久置顶不丢失"""
    verified = [str(c).strip() for c in (existing or []) if str(c).strip()]
    cmd_by_id: dict[str, str] = {}
    for m in out_messages:
        m_type = getattr(m, "type", "")
        if m_type == "ai":
            for tc in (getattr(m, "tool_calls", None) or []):
                if tc.get("name") == "execute" and tc.get("id"):
                    cmd = str((tc.get("args") or {}).get("command") or "").strip()
                    if cmd:
                        cmd_by_id[str(tc["id"])] = cmd
        elif m_type == "tool" and getattr(m, "name", "") == "execute":
            tc_id = str(getattr(m, "tool_call_id", "") or "")
            cmd = cmd_by_id.get(tc_id, "")
            if not cmd:
                continue
            content = str(getattr(m, "content", "") or "")
            status = getattr(m, "status", None)
            failed = (
                status == "error"
                or content.startswith(("Error:", "沙箱安全拦截:", "[TIMEOUT]", "[IDLE TIMEOUT]"))
                or "[Command failed with exit code " in content
                or ("exit_code=" in content and "exit_code=0" not in content)
            )
            if not failed:
                short_cmd = cmd.replace("\n", " ")[:240]
                if short_cmd and short_cmd not in verified:
                    verified.append(short_cmd)
    return verified[-limit:]


def _close_dangling_tool_calls(messages: list[Any], notice: str) -> tuple[list[Any], bool]:
    """确保末尾 AIMessage 的未闭环 tool_calls 均补齐 ToolMessage，满足 OpenAI/vLLM 协议"""
    if not messages:
        return messages, False
    answered_ids = {
        getattr(m, "tool_call_id", None)
        for m in messages
        if getattr(m, "type", "") == "tool"
    }
    last_msg = messages[-1]
    last_tcalls = getattr(last_msg, "tool_calls", None) or []
    injected = False
    for tc in last_tcalls:
        tc_id = tc.get("id")
        if tc_id and tc_id not in answered_ids:
            messages.append(
                ToolMessage(
                    content=notice,
                    tool_call_id=tc_id,
                    name=str(tc.get("name") or "execute"),
                )
            )
            injected = True
    return messages, injected


def coder_node(
    state: CoderGraphState,
    llm: Any,
    backend: WorktreeSandboxBackend,
    token_tracker: TokenTracker,
    cancel_checker: Callable[[], bool] | None = None,
    log_cb: Callable[[str], None] | None = None,
    agent_factory: Callable[..., Any] | None = None,
) -> dict:
    logs = list(state.get("logs") or [])
    if cancel_checker and cancel_checker():
        msg = "[Coder] 收到人工中止信号，安全退出"
        logs.append(msg)
        if log_cb:
            log_cb(msg)
        return {
            "status": CoderStatus.FAILED.value,
            "summary": "任务已被人工中止",
            "logs": logs,
            "token_usage": token_tracker.to_dict(),
        }

    loop_idx = state.get("loop_count", 0) + 1
    msg_start = f"[Coder] 第 {loop_idx}/{state.get('max_loops', 15)} 轮编码开始"
    logs.append(msg_start)
    if log_cb:
        log_cb(msg_start)

    declared_cmds: list[str] = []
    escalation_reasons: list[str] = []
    coord_tools = _build_coordination_tools(declared_cmds, escalation_reasons)
    active_llm = llm

    factory = agent_factory or create_deep_agent
    factory_kwargs = build_subagents_for_factory(
        factory,
        model=active_llm,
        backend=backend,
        factory_kwargs={
            "tools": coord_tools,
            "system_prompt": build_coder_system_prompt(),
        },
    )
    deep_agent = factory(**factory_kwargs)

    prev_messages = list(state.get("coder_messages") or [])
    prev_verified_tools = list(state.get("verified_tools_memory") or [])
    verified_tools_block = (
        "### 已验证可用环境与有效命令（直接复用，无需重复探测）\n"
        + "\n".join(f"- `{c}`" for c in prev_verified_tools)
        if prev_verified_tools
        else ""
    )
    if prev_messages:
        feedback_parts: list[str] = [f"## 进入第 {loop_idx} 轮继续修复（沿用前序已读文件与代码上下文，无需重复 read_file）"]
        if verified_tools_block:
            feedback_parts.append(verified_tools_block)
        if state.get("test_output") and not state.get("test_passed", False):
            feedback_parts.append(f"### 本轮沙箱测试失败输出\n{state['test_output'][-3000:]}")
        if state.get("review_report") and state.get("loop_count", 0) > 0:
            feedback_parts.append(f"### 本轮 Code Review 打回意见\n{state['review_report']}")
        if state.get("pivot_hint"):
            feedback_parts.append(f"### 策略调整建议\n{state['pivot_hint']}")
        input_messages = prev_messages + [HumanMessage(content="\n\n".join(feedback_parts))]
    else:
        instruction_parts = [
            f"## 需求任务书 (Task.md)\n{state['task_markdown']}",
            f"## 仓库目录概览\n{state.get('repo_context', '')}",
        ]
        if state.get("human_guidance"):
            instruction_parts.append(f"## 人工补充说明\n{state['human_guidance']}")
        if state.get("stage_plan"):
            plan_lines = "\n".join(f"- {s}" for s in (state.get("stage_plan") or []))
            instruction_parts.append(f"## 分阶段执行路标\n{plan_lines}")
        if state.get("verification_checklist"):
            chk_lines = "\n".join(f"- {c}" for c in (state.get("verification_checklist") or []))
            instruction_parts.append(f"## 必过验证清单（声明完成前必须逐项跑通）\n{chk_lines}")
        if state.get("compacted_memory"):
            instruction_parts.append(f"## 历史工作记忆摘要\n{state['compacted_memory']}")
        if verified_tools_block:
            instruction_parts.append(verified_tools_block)
        if state.get("test_output") and not state.get("test_passed", False):
            instruction_parts.append(f"## 上一轮测试失败输出\n{state['test_output'][-3000:]}")
        if state.get("review_report") and state.get("loop_count", 0) > 0:
            instruction_parts.append(f"## 上一轮 Code Review 意见\n{state['review_report']}")
        if state.get("pivot_hint"):
            instruction_parts.append(f"## 强制换思路策略 (Strategy Pivot)\n{state['pivot_hint']}")
        input_messages = [HumanMessage(content="\n\n".join(instruction_parts))]
    compacted_memory = state.get("compacted_memory", "")
    if needs_compaction(input_messages):
        input_messages, new_summary = compact_messages(
            llm,
            input_messages,
            diff_patch=state.get("diff_patch", ""),
            last_test_output=state.get("test_output", ""),
        )
        if new_summary:
            compacted_memory = new_summary

    rec_limit = int(state.get("recursion_limit") or 120)
    out_messages: list[Any] = []
    watchdog = _CoderLoopWatchdog()
    start_tokens = token_tracker.total_tokens
    task_budget = state.get("task_token_budget")
    effective_budget = task_budget if task_budget is not None else int(getattr(settings, "MAX_TASK_TOKENS", 0) or 0)
    default_round = max(250_000, int(effective_budget * 0.45)) if effective_budget > 0 else 0
    round_token_limit = int(state.get("round_token_limit") if state.get("round_token_limit") is not None else default_round)
    budget_warned = False
    cancelled_mid_stream = False
    used_stream = hasattr(deep_agent, "stream")
    try:
        if used_stream:
            stream_messages = list(input_messages)
            stream_rec_limit = rec_limit
            while True:
                soft_warn_reason: str | None = None
                for chunk in deep_agent.stream(
                    {"messages": stream_messages},
                    config={"recursion_limit": stream_rec_limit},
                    stream_mode="updates",
                ):
                    if cancel_checker and cancel_checker():
                        cancelled_mid_stream = True
                        break
                    if not isinstance(chunk, dict):
                        continue
                    stop_reason: str | None = None
                    for node_name, node_out in chunk.items():
                        if not isinstance(node_out, dict):
                            continue
                        msgs = node_out.get("messages") or []
                        for m in msgs:
                            out_messages.append(m)
                            m_type = getattr(m, "type", "")
                            if m_type == "ai":
                                token_tracker.record_usage(m)
                                tcalls = getattr(m, "tool_calls", None) or []
                                if tcalls:
                                    call_desc = ", ".join(
                                        f"{tc.get('name')}({str(tc.get('args', {}))[:100]})"
                                        for tc in tcalls
                                    )
                                    trace_line = f"  [Agent->Tool] {call_desc}"
                                    stop_reason = stop_reason or watchdog.record_tool_calls(tcalls)
                                else:
                                    txt = (getattr(m, "content", "") or "").strip().replace("\n", " ")[:180]
                                    trace_line = f"  [Agent思考] {txt}" if txt else ""
                                if trace_line:
                                    logs.append(trace_line)
                                    if log_cb:
                                        log_cb(trace_line)
                                if (
                                    token_tracker.is_over_budget(max_tokens=task_budget)
                                    or (round_token_limit > 0 and (token_tracker.total_tokens - start_tokens) >= round_token_limit)
                                ):
                                    watchdog._pending_exec_soft_warn = False
                                    stop_reason = f"单轮或总 Token 达到实时熔断上限 ({token_tracker.total_tokens})，已自动收口"
                                elif (
                                    not stop_reason
                                    and not budget_warned
                                    and not watchdog.has_edited_this_round
                                    and round_token_limit > 0
                                    and (token_tracker.total_tokens - start_tokens) >= int(round_token_limit * 0.8)
                                ):
                                    budget_warned = True
                                    watchdog._pending_exec_soft_warn = True
                                    stop_reason = f"本轮 Token 消耗已达单轮上限 80% ({token_tracker.total_tokens - start_tokens}/{round_token_limit}) 且尚未修改代码"
                            elif m_type == "tool":
                                tname = getattr(m, "name", "tool")
                                raw_content = str(getattr(m, "content", "") or "")
                                stop_reason = stop_reason or watchdog.record_tool_result(
                                    raw_content,
                                    tool_name=str(tname or ""),
                                    status=getattr(m, "status", None),
                                )
                                tout = raw_content.strip().replace("\n", " ")[:180]
                                trace_line = f"  [Tool<-{tname}] {tout}"
                                logs.append(trace_line)
                                if log_cb:
                                    log_cb(trace_line)
                    if stop_reason:
                        if watchdog.consume_exec_soft_warn():
                            soft_warn_reason = stop_reason
                        else:
                            stop_msg = f"[Coder] {stop_reason}"
                            logs.append(stop_msg)
                            if log_cb:
                                log_cb(stop_msg)
                        break

                if cancelled_mid_stream or not soft_warn_reason:
                    break

                warn_notice = (
                    "⚠️ 系统看门狗警告：禁止继续重复探测或重复读文件！"
                    "请立即基于已知信息调用 edit_file / write_file 修改目标代码，然后再运行测试验证。"
                )
                warn_log = f"[Coder] 检测到重复 execute 探测，已注入警告打回模型强制改代码 ({soft_warn_reason})"
                logs.append(warn_log)
                if log_cb:
                    log_cb(warn_log)

                out_messages, injected_tool_msg = _close_dangling_tool_calls(out_messages, warn_notice)
                if not injected_tool_msg:
                    out_messages.append(HumanMessage(content=warn_notice))

                stream_messages = list(input_messages) + list(out_messages)
                stream_rec_limit = max(20, rec_limit // 2)
        else:
            result = deep_agent.invoke({"messages": input_messages}, config={"recursion_limit": rec_limit})
            out_messages = result.get("messages") or []
    except GraphRecursionError:
        warn_msg = f"[Coder] 本轮工具调用达到步数上限 (recursion_limit={rec_limit})，将基于当前工作区改动进入验证阶段"
        logs.append(warn_msg)
        if log_cb:
            log_cb(warn_msg)
    if cancelled_mid_stream:
        msg = "[Coder] 收到人工中止信号，安全退出"
        logs.append(msg)
        if log_cb:
            log_cb(msg)
        return {
            "status": CoderStatus.FAILED.value,
            "summary": "任务已被人工中止",
            "logs": logs,
            "token_usage": token_tracker.to_dict(),
        }
    if not used_stream:
        for m in out_messages:
            if isinstance(m, AIMessage) or getattr(m, "type", "") == "ai":
                token_tracker.record_usage(m)

    did_full_compact = False
    if needs_compaction(out_messages):
        _, compacted_memory = compact_messages(
            llm,
            out_messages,
            diff_patch=state.get("diff_patch", ""),
            last_test_output=state.get("test_output", ""),
        )
        did_full_compact = True

    wt_path = Path(state["worktree_path"])
    diff_patch, changed_files = capture_worktree_diff(wt_path, redact=True)
    # 从本轮轨迹中提炼真实执行过的命令与输出摘要，透传给 Reviewer 核验
    exec_traces: list[str] = []
    call_cmd_by_id: dict[str, str] = {}
    for m in out_messages:
        m_type = getattr(m, "type", "")
        if m_type == "ai":
            for tc in (getattr(m, "tool_calls", None) or []):
                if tc.get("name") == "execute":
                    cmd = str((tc.get("args") or {}).get("command") or "").strip()
                    if tc.get("id") and cmd:
                        call_cmd_by_id[str(tc["id"])] = cmd
        elif m_type == "tool" and getattr(m, "name", "") == "execute":
            tc_id = str(getattr(m, "tool_call_id", "") or "")
            cmd_str = call_cmd_by_id.get(tc_id, "")
            out_tail = str(getattr(m, "content", "") or "").strip()[-800:]
            if cmd_str or out_tail:
                exec_traces.append(f"$ {cmd_str}\n{out_tail}".strip())
    coder_summary = "\n\n".join(exec_traces[-6:])[-4000:]

    eval_metrics, read_files = _compute_eval_metrics(out_messages, declared_cmds)

    verified_tools = _extract_verified_env_commands(out_messages, existing=prev_verified_tools)

    # 每轮未触发全量压缩但产生过有效工具交互时，也调用 LLM 提炼结构化工作记忆摘要，防止下一轮重头探索
    if not did_full_compact and out_messages:
        distilled = ""
        if len(out_messages) >= 4 and hasattr(llm, "invoke"):
            try:
                distilled = compact_working_memory(
                    llm,
                    out_messages,
                    diff_patch=diff_patch,
                    last_test_output=state.get("test_output", ""),
                    verified_tools=verified_tools,
                )
            except Exception:
                distilled = ""
        if distilled:
            compacted_memory = distilled
            mem_msg = f"[Coder] 已提炼本轮跨轮工作记忆摘要 ({len(distilled)} 字符)"
            logs.append(mem_msg)
            if log_cb:
                log_cb(mem_msg)
        else:
            last_ai = next(
                (getattr(m, "content", "") for m in reversed(out_messages) if getattr(m, "type", "") == "ai" and getattr(m, "content", "")),
                "",
            )
            summary_snippet = str(last_ai).strip()[:800]
            read_hint = f" | 已读文件: {read_files[:15]}" if read_files else ""
            compacted_memory = (
                f"第 {loop_idx} 轮工作记忆 | 已改动文件: {changed_files or ['无']}{read_hint}\n"
                f"本轮编码小结: {summary_snippet}"
            )

    if escalation_reasons:
        reason = escalation_reasons[-1]
        esc_msg = f"[Coder] 自主判定需要人工介入 (NEEDS_HUMAN): {reason}"
        logs.append(esc_msg)
        if log_cb:
            log_cb(esc_msg)
        return {
            "diff_patch": diff_patch,
            "changed_files": changed_files,
            "declared_test_commands": declared_cmds,
            "compacted_memory": compacted_memory,
            "status": CoderStatus.NEEDS_HUMAN.value,
            "escalation_reason": reason,
            "eval_metrics": eval_metrics,
            "logs": logs,
            "token_usage": token_tracker.to_dict(),
        }

    msg_done = f"[Coder] 本轮编码完成，改动文件: {changed_files or ['(无改动)']}"
    logs.append(msg_done)
    if log_cb:
        log_cb(msg_done)

    merged_history, _ = _close_dangling_tool_calls(
        list(input_messages) + list(out_messages),
        "本轮执行已收口，请根据下一轮测试或审查反馈继续修改。",
    )
    next_coder_messages = prune_old_tool_outputs(merged_history, keep_recent=12, max_lines=100)

    return {
        "diff_patch": diff_patch,
        "changed_files": changed_files,
        "coder_summary": coder_summary,
        "declared_test_commands": declared_cmds,
        "compacted_memory": compacted_memory,
        "verified_tools_memory": verified_tools,
        "coder_messages": next_coder_messages,
        "eval_metrics": eval_metrics,
        "logs": logs,
        "token_usage": token_tracker.to_dict(),
    }
