"""
claude_code_runner.py - 基于 claude-agent-sdk 的 Gate 2 编码引擎实现

支持通过 Anthropic 兼容协议对接云端 Mimo / 本地 Qwen / Anthropic 官方端点，
在隔离 worktree 内完成自主检索、编码、测试与自愈，并输出标准 CoderResult。
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable

from app.agents.coder.runner import CoderRunner
from app.agents.coder.schemas import CoderResult, CoderStatus
from app.core.config import settings
from app.worktree.manager import capture_worktree_diff

logger = logging.getLogger(__name__)

_DANGEROUS_BASH_PATTERNS = (
    re.compile(r"\bgit\s+push\b", re.IGNORECASE),
    re.compile(r"\bgit\s+commit\b", re.IGNORECASE),
    re.compile(r"\bgit\s+reset\s+--hard\b", re.IGNORECASE),
    re.compile(r"\bsudo\b", re.IGNORECASE),
    re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f?\s+(/|\.\.)", re.IGNORECASE),
    re.compile(r"(?:^|\s)\.\./", re.IGNORECASE),
)

_EXPLORATION_BASH_RE = re.compile(
    r"^(?:(?:cd|mkdir|export)\b[^;&|\n]*[;&]{1,2}\s*)*(ls|find|cat|head|tail|grep|rg|awk|sed|wc)\b",
    re.IGNORECASE,
)

_PATH_TOOL_KEYS = ("file_path", "path", "notebook_path")
_SESSION_MARKER_RE = re.compile(r"\[CLAUDE_SESSION_ID:([A-Za-z0-9_-]+)\]")


def extract_claude_session_id(compacted_memory: str) -> str:
    m = _SESSION_MARKER_RE.search(compacted_memory or "")
    return m.group(1).strip() if m else ""


def format_compacted_memory(result_text: str, session_id: str) -> str:
    body = (result_text or "").strip()[:1400]
    if session_id:
        prefix = f"[CLAUDE_SESSION_ID:{session_id}]"
        return f"{prefix}\n{body}".strip()
    return body

_SYSTEM_PROMPT_APPENDIX = (
    "你正在 ab-pilot 隔离 Git Worktree 中执行自动化研发任务。\n"
    "必须严格遵守以下红线：\n"
    "1. 仅在当前工作目录内读写文件与执行命令，严禁访问宿主机其他目录（仅只读测试数据除外）。\n"
    "2. 严禁执行 git commit、git push、git reset --hard、sudo 或危险递归删除命令（提交与推分支由外层流水线统一负责）。\n"
    "3. 禁止用 Bash 执行 ls/find/cat/head/grep/awk 等探索命令，检索代码请直接使用 Glob/Grep/Read；Bash 仅用于编译、测试或运行目标二进制评测。\n"
    "4. 严禁在完成源码修改并通过单测前扫描 /data 原始大文件或编译基线版本；读完任务书涉及的目标源码后立即编写代码与单元测试。\n"
    "5. 修改完成后务必运行项目测试与真实评测确认通过；严禁编写 pass / assert True 等空壳测试。若在工作区生成了临时评测输出（如 ./tmp/），交付前请清理干净，最后用简洁中文总结改动与验证结果。"
)


def resolve_anthropic_config(
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
) -> tuple[str, str, str]:
    """优先读取 ANTHROPIC_*，留空则回退复用 LLM_*（Mimo /v1 自动映射 /anthropic）"""
    resolved_key = (
        api_key
        if api_key is not None
        else (getattr(settings, "ANTHROPIC_API_KEY", "") or getattr(settings, "LLM_API_KEY", "") or "")
    ).strip()
    resolved_model = (
        model
        if model is not None
        else (getattr(settings, "ANTHROPIC_MODEL", "") or getattr(settings, "LLM_MODEL", "") or "")
    ).strip()

    explicit_url = (
        base_url if base_url is not None else getattr(settings, "ANTHROPIC_BASE_URL", "") or ""
    ).strip().rstrip("/")
    if explicit_url:
        return explicit_url, resolved_key, resolved_model

    raw_url = (getattr(settings, "LLM_BASE_URL", "") or "").strip().rstrip("/")
    if not raw_url:
        resolved_url = ""
    elif "xiaomimimo.com" in raw_url and raw_url.endswith("/v1"):
        resolved_url = f"{raw_url[:-3]}/anthropic"
    elif raw_url.endswith("/v1"):
        resolved_url = raw_url[:-3]
    else:
        resolved_url = raw_url

    return resolved_url, resolved_key, resolved_model


def build_sdk_env(base_url: str, api_key: str, model: str) -> dict[str, str]:
    """构造传递给 Claude Code 子进程的环境变量"""
    env: dict[str, str] = {}
    if base_url:
        env["ANTHROPIC_BASE_URL"] = base_url
    if api_key:
        env["ANTHROPIC_AUTH_TOKEN"] = api_key
        env["ANTHROPIC_API_KEY"] = api_key
    if model:
        env["ANTHROPIC_MODEL"] = model
        env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = model
        env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = model
        env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = model
    return env


def build_coder_prompt(
    task_markdown: str,
    evaluation_result: dict[str, Any] | None = None,
    human_guidance: str = "",
    compacted_memory: str = "",
) -> str:
    """组装面向 Claude Code SDK 的结构化任务提示词"""
    sections: list[str] = [f"## 研发任务需求书\n\n{(task_markdown or '').strip()}"]

    eval_data = evaluation_result or {}
    eval_lines: list[str] = []
    if eval_data.get("suggested_commands"):
        cmds = ", ".join(str(c) for c in eval_data["suggested_commands"])
        eval_lines.append(f"- 推荐验证命令: {cmds}")
    if eval_data.get("missing_runtime"):
        eval_lines.append("- 运行环境提示: 宿主机缺少目标运行时，请至少执行静态语法/类型检查验证。")
    if eval_data.get("summary"):
        eval_lines.append(f"- 准入评估摘要: {eval_data['summary']}")
    if eval_lines:
        sections.append("## 环境与评估参考\n\n" + "\n".join(eval_lines))

    if (compacted_memory or "").strip():
        sections.append(f"## 上轮工作记忆（断点续跑）\n\n{compacted_memory.strip()}")

    if (human_guidance or "").strip():
        sections.append(f"## 人工补充指引（高优先级）\n\n{human_guidance.strip()}")

    return "\n\n".join(sections)


def _format_tool_use_log(name: str, tool_input: dict[str, Any] | None) -> str:
    data = tool_input or {}
    if name == "Bash":
        detail = str(data.get("command") or "").strip().replace("\n", " ")[:120]
    elif name in ("Read", "Edit", "Write", "NotebookEdit"):
        detail = str(data.get("file_path") or data.get("notebook_path") or "")
    elif name in ("Glob", "Grep"):
        detail = str(data.get("pattern") or "")
    else:
        detail = ""
    return f"[ClaudeCode] 工具调用: {name} | {detail}" if detail else f"[ClaudeCode] 工具调用: {name}"


def _is_dangerous_bash_command(command: str) -> str | None:
    cmd = (command or "").strip()
    for pattern in _DANGEROUS_BASH_PATTERNS:
        if pattern.search(cmd):
            return f"安全策略拦截危险命令: {cmd[:120]}"
    if _EXPLORATION_BASH_RE.match(cmd):
        return "效率策略拦截探索型 Bash 命令：请使用 Glob/Grep/Read 检索源码，或直接开始编码与运行测试。"
    return None


def _resolve_candidate_path(raw_path: str, wt_path: Path) -> Path:
    p = Path(raw_path)
    return p.resolve() if p.is_absolute() else (wt_path / p).resolve()


def _is_within_roots(raw_path: str, wt_path: Path, roots: tuple[Path, ...]) -> bool:
    try:
        resolved = _resolve_candidate_path(raw_path, wt_path)
    except OSError:
        return False
    return any(resolved.is_relative_to(r) for r in roots)


def check_tool_boundary(
    tool_name: str,
    tool_input: dict[str, Any] | None,
    wt_path: Path,
    extra_read_roots: tuple[Path, ...] = (),
) -> str | None:
    """校验工具调用是否越出隔离 worktree 边界或触发高危命令"""
    data = tool_input or {}
    name = (tool_name or "").strip()

    if name == "Bash":
        return _is_dangerous_bash_command(str(data.get("command") or ""))

    if name in ("Edit", "Write", "NotebookEdit"):
        for key in _PATH_TOOL_KEYS:
            val = data.get(key)
            if val and not _is_within_roots(str(val), wt_path, (wt_path,)):
                return f"安全策略拒绝越权写入工作区外路径: {val}"
        return None

    if name in ("Read", "Glob", "Grep"):
        allowed_roots = (wt_path, *extra_read_roots)
        for key in _PATH_TOOL_KEYS:
            val = data.get(key)
            if val and not _is_within_roots(str(val), wt_path, allowed_roots):
                return f"安全策略拒绝越权读取工作区外路径: {val}"
        if name == "Glob":
            pattern = str(data.get("pattern") or "").strip()
            target_path = str(data.get("path") or "").strip()
            is_outside_wt = bool(target_path) and not _is_within_roots(target_path, wt_path, (wt_path,))
            if is_outside_wt and pattern in ("*", "**", "**/*"):
                return "效率策略拒绝在外部数据目录执行全量通配 Glob，请直接按任务书给定路径运行评测。"
        return None

    return None


def _extract_token_usage(usage: dict[str, Any] | None) -> dict[str, int]:
    u = usage or {}
    prompt_tokens = int(u.get("input_tokens") or 0)
    cached_tokens = int(u.get("cache_read_input_tokens") or 0)
    completion_tokens = int(u.get("output_tokens") or 0)
    return {
        "prompt_tokens": prompt_tokens,
        "cached_tokens": cached_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + cached_tokens + completion_tokens,
    }


class ClaudeCodeRunner(CoderRunner):
    """基于 claude-agent-sdk 的自主编码引擎"""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        max_turns: int | None = None,
        max_duration_seconds: int | None = None,
        extra_read_roots: tuple[Path | str, ...] = (),
        query_fn: Callable[..., Any] | None = None,
    ) -> None:
        self._base_url = base_url
        self._api_key = api_key
        self._model = model
        self._max_turns = max_turns
        self._max_duration_seconds = max_duration_seconds
        self._extra_read_roots = tuple(Path(p).resolve() for p in extra_read_roots)
        self._query_fn = query_fn

    def run(
        self,
        worktree_path: Path | str,
        task_markdown: str,
        evaluation_result: dict[str, Any] | None = None,
        cancel_checker: Callable[[], bool] | None = None,
        log_callback: Callable[[str], None] | None = None,
        human_guidance: str = "",
        thread_id: str | None = None,
        checkpointer: Any | None = None,
        compacted_memory: str = "",
    ) -> CoderResult:
        wt_path = Path(worktree_path).resolve()
        logs: list[str] = []

        def emit(msg: str) -> None:
            logs.append(msg)
            if log_callback:
                log_callback(msg)

        base_url, api_key, model = resolve_anthropic_config(
            base_url=self._base_url,
            api_key=self._api_key,
            model=self._model,
        )
        if not api_key or "placeholder" in api_key or "your_" in api_key:
            err = "未配置有效的 ANTHROPIC_API_KEY 或 LLM_API_KEY，无法启动 ClaudeCodeRunner"
            emit(f"[ClaudeCode] {err}")
            return CoderResult(status=CoderStatus.FAILED, summary=err, logs=logs)

        max_turns = int(self._max_turns or getattr(settings, "CLAUDE_CODE_MAX_TURNS", 100) or 100)
        raw_timeout = self._max_duration_seconds if self._max_duration_seconds is not None else getattr(settings, "CLAUDE_CODE_TIMEOUT_SECONDS", 0)
        timeout_sec = int(raw_timeout or 0)
        resume_session_id = extract_claude_session_id(compacted_memory)
        prompt = build_coder_prompt(
            task_markdown=task_markdown,
            evaluation_result=evaluation_result,
            human_guidance=human_guidance,
            compacted_memory="" if resume_session_id else compacted_memory,
        )

        resume_hint = f" | resume={resume_session_id}" if resume_session_id else ""
        emit(f"[ClaudeCode] 启动编码引擎 | model={model or 'default'} | max_turns={max_turns} | endpoint={base_url or 'default'}{resume_hint}")

        try:
            outcome = asyncio.run(
                self._execute_sdk(
                    wt_path=wt_path,
                    prompt=prompt,
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    max_turns=max_turns,
                    timeout_sec=timeout_sec,
                    resume_session_id=resume_session_id,
                    cancel_checker=cancel_checker,
                    emit=emit,
                )
            )
        except Exception as exc:
            logger.exception("ClaudeCodeRunner 执行异常")
            err_msg = f"Claude Code SDK 执行异常: {exc}"
            emit(f"[ClaudeCode] {err_msg}")
            return CoderResult(status=CoderStatus.FAILED, summary=err_msg, logs=logs)

        diff_patch, changed_files = capture_worktree_diff(wt_path, redact=True)
        is_draft_mr = bool((evaluation_result or {}).get("missing_runtime", False))
        token_usage = outcome["token_usage"]
        num_turns = outcome["num_turns"]
        result_text = outcome["result_text"]
        session_id = outcome["session_id"]
        saved_memory = format_compacted_memory(result_text, session_id)
        eval_metrics = {"claude_session_id": session_id} if session_id else {}

        if outcome["cancelled"]:
            return CoderResult(
                status=CoderStatus.FAILED,
                diff_patch=diff_patch,
                changed_files=changed_files,
                is_draft_mr=is_draft_mr,
                summary=outcome["error"] or "任务已取消",
                compacted_memory=saved_memory,
                loop_count=num_turns,
                token_usage=token_usage,
                eval_metrics=eval_metrics,
                logs=logs,
            )

        if outcome["is_error"]:
            status = CoderStatus.NEEDS_HUMAN if outcome.get("hit_max_turns") else CoderStatus.FAILED
            return CoderResult(
                status=status,
                diff_patch=diff_patch,
                changed_files=changed_files,
                is_draft_mr=is_draft_mr,
                summary=outcome["error"] or result_text or "Claude Code 执行失败",
                escalation_reason=outcome["error"] or "",
                compacted_memory=saved_memory,
                loop_count=num_turns,
                token_usage=token_usage,
                eval_metrics=eval_metrics,
                logs=logs,
            )

        if not changed_files and not diff_patch.strip():
            reason = "Claude Code 执行结束但未产生任何有效代码变更"
            emit(f"[ClaudeCode] {reason}")
            return CoderResult(
                status=CoderStatus.NEEDS_HUMAN,
                summary=result_text or reason,
                escalation_reason=reason,
                compacted_memory=saved_memory,
                loop_count=num_turns,
                token_usage=token_usage,
                eval_metrics=eval_metrics,
                logs=logs,
            )

        emit(f"[ClaudeCode] 编码完成 | 改动文件 {len(changed_files)} 个 | turns={num_turns} | tokens={token_usage['total_tokens']}")
        return CoderResult(
            status=CoderStatus.SUCCESS,
            diff_patch=diff_patch,
            changed_files=changed_files,
            is_draft_mr=is_draft_mr,
            summary=result_text or f"已完成编码并修改 {len(changed_files)} 个文件",
            compacted_memory=saved_memory,
            loop_count=num_turns,
            token_usage=token_usage,
            eval_metrics=eval_metrics,
            logs=logs,
        )

    async def _execute_sdk(
        self,
        *,
        wt_path: Path,
        prompt: str,
        base_url: str,
        api_key: str,
        model: str,
        max_turns: int,
        timeout_sec: int,
        resume_session_id: str,
        cancel_checker: Callable[[], bool] | None,
        emit: Callable[[str], None],
    ) -> dict[str, Any]:
        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeAgentOptions,
            HookMatcher,
            ResultError,
            ResultMessage,
            SystemMessage,
            TextBlock,
            ToolUseBlock,
            query,
        )

        read_ops_before_edit = 0
        external_glob_ops = 0
        has_edited_code = False

        async def _pre_tool_guard(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
            nonlocal read_ops_before_edit, external_glob_ops, has_edited_code
            tool_name = str(input_data.get("tool_name") or "")
            tool_input = input_data.get("tool_input") or {}
            reason = check_tool_boundary(
                tool_name,
                tool_input,
                wt_path,
                extra_read_roots=self._extra_read_roots,
            )
            if not reason and tool_name == "Glob":
                target_path = str(tool_input.get("path") or "").strip()
                if target_path and not _is_within_roots(target_path, wt_path, (wt_path,)):
                    external_glob_ops += 1
                    if external_glob_ops > 8:
                        reason = "效率策略：外部数据目录 Glob 探测已达上限，请直接按任务书给定路径运行评测或输出最终总结。"
            if not reason and not has_edited_code:
                if tool_name in ("Edit", "Write", "NotebookEdit"):
                    fp = str(tool_input.get("file_path") or "")
                    if not fp.endswith(".py") or "/tmp/" not in fp:
                        has_edited_code = True
                elif tool_name in ("Read", "Glob", "Grep"):
                    read_ops_before_edit += 1
                    if read_ops_before_edit > 20:
                        reason = "效率策略：你已连续检索/读取超过 20 次且尚未修改任何源码文件，请立即开始使用 Write/Edit 编写目标代码！"
            if reason:
                emit(f"[ClaudeCode] {reason}")
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": reason,
                    }
                }
            return {}

        options = ClaudeAgentOptions(
            cwd=str(wt_path),
            model=model or None,
            max_turns=max_turns,
            resume=resume_session_id or None,
            permission_mode="bypassPermissions",
            allowed_tools=["Read", "Edit", "Write", "Bash", "Glob", "Grep"],
            disallowed_tools=["WebFetch", "WebSearch"],
            setting_sources=[],
            system_prompt={"type": "preset", "preset": "claude_code", "append": _SYSTEM_PROMPT_APPENDIX},
            env=build_sdk_env(base_url, api_key, model),
            hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[_pre_tool_guard])]},
        )

        run_query = self._query_fn or query
        start_ts = time.monotonic()
        token_usage = _extract_token_usage(None)
        num_turns = 0
        result_text = ""
        session_id = resume_session_id
        is_error = False
        cancelled = False
        hit_max_turns = False
        error_msg = ""

        async def _consume() -> None:
            nonlocal token_usage, num_turns, result_text, session_id, is_error, cancelled, hit_max_turns, error_msg
            try:
                async for msg in run_query(prompt=prompt, options=options):
                    if cancel_checker and cancel_checker():
                        cancelled = True
                        error_msg = "收到人工取消请求，已中止 Claude Code 执行"
                        emit(f"[ClaudeCode] {error_msg}")
                        break

                    if timeout_sec > 0 and (time.monotonic() - start_ts) > timeout_sec:
                        is_error = True
                        error_msg = f"Claude Code 执行超时（超过 {timeout_sec} 秒）"
                        emit(f"[ClaudeCode] {error_msg}")
                        break

                    if isinstance(msg, SystemMessage):
                        sid = str((msg.data or {}).get("session_id") or "").strip()
                        if sid:
                            session_id = sid
                    elif isinstance(msg, AssistantMessage):
                        if getattr(msg, "session_id", None):
                            session_id = str(msg.session_id).strip()
                        for block in msg.content or []:
                            if isinstance(block, ToolUseBlock):
                                emit(_format_tool_use_log(block.name, getattr(block, "input", None)))
                            elif isinstance(block, TextBlock) and block.text.strip():
                                preview = block.text.strip().splitlines()[0][:180]
                                emit(f"[ClaudeCode] {preview}")
                    elif isinstance(msg, ResultMessage):
                        if getattr(msg, "session_id", None):
                            session_id = str(msg.session_id).strip()
                        token_usage = _extract_token_usage(msg.usage)
                        num_turns = int(msg.num_turns or 0)
                        result_text = str(msg.result or "").strip()
                        is_error = bool(msg.is_error)
                        if is_error and msg.errors:
                            error_msg = "; ".join(str(e) for e in msg.errors)
            except ResultError as exc:
                is_error = True
                err_str = str(exc)
                hit_max_turns = "maximum number of turns" in err_str.lower()
                error_msg = f"达到最大轮次上限 ({max_turns})" if hit_max_turns else err_str
                emit(f"[ClaudeCode] {error_msg}")

        if timeout_sec > 0:
            await asyncio.wait_for(_consume(), timeout=timeout_sec + 30)
        else:
            await _consume()
        return {
            "token_usage": token_usage,
            "num_turns": num_turns,
            "result_text": result_text,
            "session_id": session_id,
            "is_error": is_error,
            "cancelled": cancelled,
            "hit_max_turns": hit_max_turns,
            "error": error_msg,
        }
