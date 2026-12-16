"""
claude_code_agent.py - 基于 claude-agent-sdk 的 Gate 1 需求架构师智能体实现

通过进程内 SDK MCP Server 暴露只读 ARCHITECT_TOOLS（免克隆 GitLab 探查 + 宿主机路径/环境校验），
彻底禁用 Claude Code 本地读写与 Bash 工具，复用 Gate 1 确定性硬门禁与 ArchitectDecision 解析契约。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional

from app.agents.coder.claude_code_runner import (
    _extract_token_usage,
    build_sdk_env,
    resolve_anthropic_config,
)
from app.agents.evaluator.agent import (
    RequirementArchitectAgent,
    _trace_ts,
    apply_gate1_guardrails,
    build_architect_user_content,
    record_tool_audit,
)
from app.agents.evaluator.prompts import ARCHITECT_SYSTEM_PROMPT
from app.agents.evaluator.schemas import ArchitectDecision
from app.agents.evaluator.tools import ARCHITECT_TOOLS
from app.core.config import settings

logger = logging.getLogger(__name__)

_MCP_SERVER_NAME = "abpilot_gate1"
_DISALLOWED_BUILTIN_TOOLS = [
    "Bash",
    "Edit",
    "Write",
    "Read",
    "Glob",
    "Grep",
    "WebFetch",
    "WebSearch",
    "NotebookEdit",
    "Task",
    "Agent",
]


def _tool_input_schema(lc_tool: Any) -> dict[str, Any]:
    """提取 LangChain 工具的 JSON Schema 供 SDK MCP Server 注册使用"""
    try:
        schema_cls = lc_tool.get_input_schema()
        return schema_cls.model_json_schema()
    except Exception:
        return {"type": "object", "properties": {}}


class ClaudeCodeArchitectAgent:
    """基于 claude-agent-sdk 的 Gate 1 需求架构师智能体（纯只读 MCP 工具探查 + 确定性门禁）"""

    def __init__(
        self,
        max_tool_iterations: Optional[int] = None,
        *,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        query_fn: Optional[Callable[..., Any]] = None,
    ) -> None:
        default_turns = int(getattr(settings, "CLAUDE_CODE_EVALUATOR_MAX_TURNS", 30) or 30)
        self.max_tool_iterations = int(max_tool_iterations or default_turns)
        self._base_url = base_url
        self._api_key = api_key
        self._model = model
        self._query_fn = query_fn
        self.last_execution_logs: List[str] = []
        self.last_token_usage: Dict[str, int] = {
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }

    def _log_trace(self, trace: List[str], message: str) -> None:
        trace.append(f"[{_trace_ts()}] {message}")

    def analyze_and_architect(
        self,
        project_id: int,
        base_branch: str,
        title: str,
        raw_markdown: str,
        parent_task_context: Optional[str] = None,
        runtime_env: Optional[Dict[str, Any]] = None,
    ) -> ArchitectDecision:
        """驱动 Claude Code SDK 展开 Gate 1 只读探查与风险审计，返回标准 ArchitectDecision。"""
        from app.agents.evaluator.tools.env_tools import (
            format_runtime_env_label,
            normalize_runtime_env,
        )

        norm_env = normalize_runtime_env(runtime_env)
        env_label = format_runtime_env_label(norm_env)
        explicit_target_env = (
            f"{norm_env['mode']}:{norm_env['value']}"
            if norm_env.get("mode") != "auto" and norm_env.get("value")
            else None
        )

        trace: List[str] = []
        self.last_execution_logs = trace
        self.last_token_usage = _extract_token_usage(None)

        base_url, api_key, model = resolve_anthropic_config(
            base_url=self._base_url,
            api_key=self._api_key,
            model=self._model,
        )
        if not api_key or "placeholder" in api_key or "your_" in api_key:
            err = "未配置有效的 ANTHROPIC_API_KEY 或 LLM_API_KEY，无法启动 Gate 1 ClaudeCodeArchitectAgent"
            self._log_trace(trace, f"[ClaudeCode Gate1] {err}")
            return RequirementArchitectAgent._fallback_error_decision(err)

        self._log_trace(
            trace,
            f"[AGENT INIT] 引擎=claude_code | 模型={model or 'default'} | 项目ID={project_id} | 分支={base_branch} | 运行环境={env_label} | 标题={title} | 多轮上下文={bool(parent_task_context)}",
        )
        if parent_task_context:
            self._log_trace(trace, f"[CONTEXT] 注入多轮修正上下文:\n{parent_task_context.strip()}")

        user_content = build_architect_user_content(
            project_id=project_id,
            base_branch=base_branch,
            title=title,
            raw_markdown=raw_markdown,
            env_label=env_label,
            explicit_target_env=explicit_target_env,
            parent_task_context=parent_task_context,
        )

        try:
            outcome = asyncio.run(
                self._execute_sdk(
                    prompt=user_content,
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    explicit_target_env=explicit_target_env,
                    trace=trace,
                )
            )
        except Exception as exc:
            logger.exception("Gate 1 ClaudeCodeArchitectAgent 执行异常")
            self._log_trace(trace, f"[ERROR] Claude Code SDK 执行异常: {exc}")
            return RequirementArchitectAgent._fallback_error_decision(f"Claude Code SDK 执行异常: {exc}")

        self.last_token_usage = outcome["token_usage"]

        if outcome["is_error"] and not outcome["result_text"]:
            return RequirementArchitectAgent._fallback_error_decision(
                outcome["error"] or "Claude Code 审查执行失败"
            )

        if outcome["total_tool_calls"] == 0:
            self._log_trace(trace, "[GATE 1 BLOCKED] 拦截零工具调用直接输出，拒绝采信未验证结论。")
            return RequirementArchitectAgent._fallback_error_decision(
                "智能体未执行任何工具查证，拒绝采信未验证结论，请重试。"
            )

        final_text = outcome["result_text"]
        if not final_text:
            return RequirementArchitectAgent._fallback_error_decision(
                outcome["error"] or "Claude Code 未返回有效审查结论。"
            )

        self._log_trace(trace, f"[ClaudeCode Gate1] 智能体结束探索，原始返回:\n{final_text}")
        decision = RequirementArchitectAgent._parse_architect_output(final_text)
        decision = apply_gate1_guardrails(
            decision,
            raw_markdown,
            outcome["confirmed_repo_paths"],
            outcome["latest_env_blockers"],
            outcome["gate1_audit_items"],
            trace,
        )

        self._log_trace(
            trace,
            f"[TOKEN USAGE] prompt={self.last_token_usage['prompt_tokens']} | cached={self.last_token_usage['cached_tokens']} | completion={self.last_token_usage['completion_tokens']} | total={self.last_token_usage['total_tokens']}",
        )
        self._log_trace(
            trace,
            f"[DECISION] 风险定级=Level {decision.risk_level} ({decision.risk_level_name}) | 准入={decision.can_proceed_to_issue} | 影响文件={decision.impacted_files}",
        )
        return decision

    async def _execute_sdk(
        self,
        *,
        prompt: str,
        base_url: str,
        api_key: str,
        model: str,
        explicit_target_env: Optional[str],
        trace: List[str],
    ) -> Dict[str, Any]:
        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeAgentOptions,
            HookMatcher,
            McpToolAnnotations,
            ResultError,
            ResultMessage,
            TextBlock,
            ToolUseBlock,
            create_sdk_mcp_server,
            query,
            tool as sdk_tool,
        )

        confirmed_repo_paths: set[str] = set()
        gate1_audit_items: List[str] = []
        latest_env_blockers: List[str] = []
        inferred_target_env: Optional[str] = None
        total_tool_calls = 0

        def _make_mcp_tool(lc_tool: Any):
            tool_name = lc_tool.name
            tool_desc = getattr(lc_tool, "description", "") or tool_name
            schema = _tool_input_schema(lc_tool)

            @sdk_tool(
                tool_name,
                tool_desc,
                schema,
                annotations=McpToolAnnotations(readOnlyHint=True),
            )
            async def _wrapped(args: Dict[str, Any]) -> Dict[str, Any]:
                nonlocal latest_env_blockers, inferred_target_env, total_tool_calls
                call_args = dict(args or {})
                effective_env = explicit_target_env or inferred_target_env
                if (
                    tool_name == "check_runtime_environment"
                    and effective_env
                    and not call_args.get("target_env")
                ):
                    call_args["target_env"] = effective_env

                total_tool_calls += 1
                self._log_trace(trace, f"  -> CALL {tool_name}({json.dumps(call_args, ensure_ascii=False)})")
                t0 = time.monotonic()
                try:
                    raw_res = await asyncio.to_thread(lc_tool.invoke, call_args)
                    result_str = str(raw_res)
                except Exception as exc:
                    logger.error(f"Gate 1 MCP 工具 [{tool_name}] 执行异常: {exc}")
                    result_str = f"工具执行异常: {exc}"
                elapsed = time.monotonic() - t0

                latest_env_blockers, inferred_target_env = record_tool_audit(
                    tool_name,
                    call_args,
                    result_str,
                    confirmed_repo_paths,
                    gate1_audit_items,
                    latest_env_blockers,
                    inferred_target_env,
                )

                if len(result_str) > 16000:
                    result_str = (
                        result_str[:16000]
                        + f"\n... [工具返回超长已安全截断，原长 {len(result_str)} 字符，请改用 grep_repository 或分段读取]"
                    )
                preview = (
                    result_str
                    if len(result_str) <= 1200
                    else (result_str[:1200] + f"\n... [已截断，总长度 {len(result_str)} 字符]")
                )
                self._log_trace(trace, f"  <- RESULT {tool_name} ({elapsed:.2f}s, {len(result_str)} chars):\n{preview}")
                return {"content": [{"type": "text", "text": result_str}]}

            return _wrapped

        sdk_tools = [_make_mcp_tool(t) for t in ARCHITECT_TOOLS]
        mcp_server = create_sdk_mcp_server(name=_MCP_SERVER_NAME, tools=sdk_tools)
        allowed_mcp_tools = [f"mcp__{_MCP_SERVER_NAME}__{t.name}" for t in ARCHITECT_TOOLS]
        allowed_raw_names = {t.name for t in ARCHITECT_TOOLS} | set(allowed_mcp_tools)

        async def _pre_tool_guard(input_data: Dict[str, Any], tool_use_id: Optional[str], context: Any) -> Dict[str, Any]:
            t_name = str(input_data.get("tool_name") or "")
            if t_name not in allowed_raw_names:
                reason = f"Gate 1 隔离策略禁止调用非只读/内置工具: {t_name}"
                self._log_trace(trace, f"[ClaudeCode Gate1] {reason}")
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": reason,
                    }
                }
            return {}

        options = ClaudeAgentOptions(
            model=model or None,
            max_turns=self.max_tool_iterations,
            permission_mode="bypassPermissions",
            tools=[],
            allowed_tools=allowed_mcp_tools,
            disallowed_tools=list(_DISALLOWED_BUILTIN_TOOLS),
            mcp_servers={_MCP_SERVER_NAME: mcp_server},
            strict_mcp_config=True,
            setting_sources=[],
            system_prompt=ARCHITECT_SYSTEM_PROMPT,
            env=build_sdk_env(base_url, api_key, model),
            hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[_pre_tool_guard])]},
        )

        run_query = self._query_fn or query
        token_usage = _extract_token_usage(None)
        result_text = ""
        is_error = False
        error_msg = ""

        try:
            async for msg in run_query(prompt=prompt, options=options):
                if isinstance(msg, AssistantMessage):
                    for block in msg.content or []:
                        if isinstance(block, ToolUseBlock):
                            self._log_trace(trace, f"[ClaudeCode Gate1] 调用工具: {block.name}")
                        elif isinstance(block, TextBlock) and block.text.strip():
                            preview = block.text.strip().splitlines()[0][:180]
                            self._log_trace(trace, f"[ClaudeCode Gate1] {preview}")
                elif isinstance(msg, ResultMessage):
                    token_usage = _extract_token_usage(msg.usage)
                    result_text = str(msg.result or "").strip()
                    is_error = bool(msg.is_error)
                    if is_error and msg.errors:
                        error_msg = "; ".join(str(e) for e in msg.errors)
        except ResultError as exc:
            is_error = True
            err_str = str(exc)
            if "maximum number of turns" in err_str.lower():
                error_msg = f"达到最大轮次上限 ({self.max_tool_iterations})"
            else:
                error_msg = err_str
            self._log_trace(trace, f"[ClaudeCode Gate1] {error_msg}")

        return {
            "token_usage": token_usage,
            "result_text": result_text,
            "is_error": is_error,
            "error": error_msg,
            "total_tool_calls": total_tool_calls,
            "confirmed_repo_paths": confirmed_repo_paths,
            "latest_env_blockers": latest_env_blockers,
            "gate1_audit_items": gate1_audit_items,
        }
