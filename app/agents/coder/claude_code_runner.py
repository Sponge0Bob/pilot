"""
claude_code_runner.py - 基于 claude-agent-sdk 的 Gate 2 编码引擎实现

支持通过 Anthropic 兼容协议对接云端 Mimo / 本地 Qwen / Anthropic 官方端点，
在隔离 worktree 内完成自主检索、编码、测试与自愈，并输出标准 CoderResult。
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from app.agents.coder.nodes.planner import parse_json_payload
from app.agents.coder.nodes.reviewer import (
    _find_suspect_temp_files,
    _prioritize_source_diff,
    find_hollow_tests_in_diff,
)
from app.agents.coder.runner import CoderRunner
from app.agents.coder.schemas import CoderResult, CoderStatus
from app.core.config import settings
from app.core.llm import is_valid_api_key
from app.worktree.manager import capture_worktree_diff
from app.worktree.security import find_dangerous_command_reason, redact_secrets

logger = logging.getLogger(__name__)

_EXPLORATION_BASH_RE = re.compile(
    r"^(?:(?:cd|mkdir|export)\b[^;&|\n]*[;&]{1,2}\s*)*(ls|find|cat|head|tail|grep|rg|awk|sed|wc)\b",
    re.IGNORECASE,
)

_READONLY_TOOLS = ["Read", "Glob", "Grep"]
_CODING_TOOLS = ["Read", "Edit", "Write", "Glob", "Grep"]
_FULL_TOOLS = ["Read", "Edit", "Write", "Bash", "Glob", "Grep"]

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


def _is_private_or_local_host(host: str) -> bool:
    h = (host or "").strip().lower()
    if not h:
        return False
    if h in ("localhost", "127.0.0.1", "::1") or h.endswith(".local"):
        return True
    try:
        return ipaddress.ip_address(h).is_private
    except ValueError:
        return False


def build_sdk_env(base_url: str, api_key: str, model: str) -> dict[str, str]:
    """构造传递给 Claude Code 子进程的环境变量（内网端点自动加入 NO_PROXY 防宿主机代理拦截）"""
    env: dict[str, str] = {}
    if base_url:
        env["ANTHROPIC_BASE_URL"] = base_url
        host = urlparse(base_url).hostname or ""
        if _is_private_or_local_host(host):
            existing = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
            entries = [x.strip() for x in existing.split(",") if x.strip()]
            for item in ("localhost", "127.0.0.1", host):
                if item and item not in entries:
                    entries.append(item)
            no_proxy_val = ",".join(entries)
            env["NO_PROXY"] = no_proxy_val
            env["no_proxy"] = no_proxy_val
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


def _extract_tool_result_text(content: Any, limit: int = 1800) -> str:
    """提取并脱敏 ToolResultBlock 输出，超长时保留尾部摘要（测试结果与指标通常在末尾）"""
    if content is None:
        raw = ""
    elif isinstance(content, str):
        raw = content
    elif isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
            elif isinstance(item, str):
                parts.append(item)
        raw = "\n".join(parts) if parts else str(content)
    else:
        raw = str(content)

    cleaned = redact_secrets(raw).strip()
    if len(cleaned) <= limit:
        return cleaned
    return f"...[已截断 {len(cleaned) - limit} 字符]\n{cleaned[-limit:]}"


def format_bash_evidence(records: list[dict[str, Any]], max_chars: int = 12000) -> str:
    """将采集到的 Bash 调用命令与真实输出格式化为不可伪造的实测证据包"""
    if not records:
        return ""
    blocks: list[str] = []
    for idx, rec in enumerate(records, start=1):
        status = "ERROR" if rec.get("is_error") else "OK"
        cmd = str(rec.get("command") or "").strip()
        out = str(rec.get("output") or "").strip() or "(无输出)"
        blocks.append(f"### [{idx}] `{cmd}`\n[status: {status}]\n{out}")
    joined = "\n\n".join(blocks)
    if len(joined) <= max_chars:
        return joined
    return f"...[早期命令输出已截断]\n{joined[-max_chars:]}"


def _extract_llm_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [str(b.get("text")) for b in content if isinstance(b, dict) and b.get("text")]
        return "\n".join(parts).strip()
    return str(content or "").strip()


_EVIDENCE_REVIEWER_SYSTEM_PROMPT = (
    "你是 ab-pilot 独立代码与实测证据审查专家（Code & Evidence Reviewer）。\n"
    "你必须同时核查三项证据：1) Task.md 验收标准；2) git diff 代码改动；3) 真实采集到的 Bash 命令与输出记录。\n"
    "严格裁决铁律：\n"
    "1. 不得轻信编码智能体的口头总结，一切以「真实 Bash 执行记录」为准。\n"
    "2. 若 Task.md 明确要求单元测试、编译构建、真实样本运行或与金标准/基线进行量化指标对比，"
    "而在「真实 Bash 执行记录」中找不到对应命令的真实执行与具体量化输出（或命令失败、样本不全），必须判 passed=false。\n"
    "3. 必须亲自核对数值偏差：将「真实 Bash 执行记录」里的实测数值与 Task.md（或对账脚本输出）中的标准答案/基线逐项计算对比；"
    "只要任意核心指标的误差/偏差超出 Task.md 允许范围（例如要求偏差 <= 2%，实测 1 vs 标准 10），必须判 passed=false，并在 report 中写明具体哪项指标实测值、标准值与偏差超标原因。\n"
    "4. 若发现空壳测试、明显逻辑错误或未清理的大体积临时评测目录（如 ./tmp/），判 passed=false 并给出具体修改/补跑指引。\n"
    "5. 仅输出严格 JSON：{\"passed\": true/false, \"report\": \"简洁中文裁决说明与具体缺漏项\"}"
)


def review_claude_code_delivery(
    *,
    task_markdown: str,
    diff_patch: str,
    changed_files: list[str],
    test_output: str,
) -> tuple[bool, str]:
    """基于代码 diff 与真实 Bash 输出证据执行独立验收门禁"""
    if not (diff_patch or "").strip() and not changed_files:
        return False, "REJECT: 工作区没有任何代码变更（空 diff）。"

    hollow_tests = find_hollow_tests_in_diff(diff_patch)
    if hollow_tests:
        return False, f"REJECT: 检测到空壳测试函数: {', '.join(hollow_tests)}，请补全真实断言与测试逻辑。"

    base_url, api_key, model = resolve_anthropic_config()
    has_valid_anth = is_valid_api_key(api_key)
    llm_key = (getattr(settings, "LLM_API_KEY", "") or "").strip()
    has_valid_oai = is_valid_api_key(llm_key)
    if not has_valid_anth and not has_valid_oai:
        return True, "PASS（未配置评审模型 Key，已通过确定性静态检查）"

    if has_valid_anth:
        from langchain_anthropic import ChatAnthropic

        review_llm = ChatAnthropic(
            model=model,
            anthropic_api_key=api_key,
            anthropic_api_url=base_url or None,
            temperature=0.0,
            max_tokens=4096,
            default_request_timeout=getattr(settings, "LLM_TIMEOUT", 600),
            streaming=False,
            max_retries=1,
        )
    else:
        from app.core.llm import create_chat_llm

        review_llm = create_chat_llm(
            api_key=llm_key,
            base_url=getattr(settings, "LLM_BASE_URL", None),
            model=getattr(settings, "LLM_MODEL", None),
            temperature=0.0,
            streaming=False,
            thinking_mode=False,
        )

    suspect_tmp = _find_suspect_temp_files(changed_files, task_markdown)
    suspect_note = (
        f"\n- 疑似未清理临时产物: {', '.join(suspect_tmp[:12])}" if suspect_tmp else ""
    )
    diff_preview, was_truncated = _prioritize_source_diff(diff_patch, limit=14000)
    trunc_note = f"\n... [diff 已截断，原文共 {len(diff_patch)} 字符]" if was_truncated else ""
    evidence_block = (test_output or "").strip() or "(无任何 Bash 测试/评测命令执行记录)"

    prompt = (
        f"### 需求任务书 (Task.md)\n{(task_markdown or '').strip()}\n\n"
        f"### 改动文件列表（共 {len(changed_files)} 个）\n{', '.join(changed_files[:30])}{suspect_note}\n\n"
        f"### git diff 补丁\n```diff\n{diff_preview}{trunc_note}\n```\n\n"
        f"### 真实 Bash 执行记录（不可伪造实测证据）\n{evidence_block}"
    )

    try:
        from langchain_core.messages import HumanMessage, SystemMessage

        resp = review_llm.invoke([
            SystemMessage(content=_EVIDENCE_REVIEWER_SYSTEM_PROMPT),
            HumanMessage(content=prompt),
        ])
        text = _extract_llm_text(getattr(resp, "content", resp))
        parsed = parse_json_payload(text) if text else {}
        if "passed" in parsed:
            passed = bool(parsed["passed"])
            report = str(parsed.get("report") or text or ("PASS" if passed else "REJECT")).strip()
            return passed, report
        return False, f"REJECT: 独立 Reviewer 未返回有效 JSON 裁决: {text[:200]}"
    except Exception as exc:
        logger.warning(f"独立 Reviewer 调用异常，降级放行确定性检查: {exc}")
        return True, f"PASS（独立 Reviewer 调用异常降级: {exc}）"


def _is_dangerous_bash_command(command: str) -> str | None:
    cmd = (command or "").strip()
    reason = find_dangerous_command_reason(cmd)
    if reason:
        return f"安全策略拦截危险命令: {reason} ({cmd[:120]})"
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
        max_review_rounds: int = 2,
        extra_read_roots: tuple[Path | str, ...] = (),
        query_fn: Callable[..., Any] | None = None,
        reviewer_fn: Callable[..., tuple[bool, str]] | None = None,
    ) -> None:
        self._base_url = base_url
        self._api_key = api_key
        self._model = model
        self._max_turns = max_turns
        self._max_duration_seconds = max_duration_seconds
        self._max_review_rounds = max(0, int(max_review_rounds))
        self._extra_read_roots = tuple(Path(p).resolve() for p in extra_read_roots)
        self._query_fn = query_fn
        self._reviewer_fn = reviewer_fn or review_claude_code_delivery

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
        if not is_valid_api_key(api_key):
            err = "未配置有效的 ANTHROPIC_API_KEY 或 LLM_API_KEY，无法启动 ClaudeCodeRunner"
            emit(f"[ClaudeCode] {err}")
            return CoderResult(status=CoderStatus.FAILED, summary=err, logs=logs)

        raw_turns = self._max_turns if self._max_turns is not None else getattr(settings, "CLAUDE_CODE_MAX_TURNS", 0)
        max_turns = int(raw_turns or 0)
        stage_turn_limit: int | None = max_turns if max_turns > 0 else None
        raw_timeout = self._max_duration_seconds if self._max_duration_seconds is not None else getattr(settings, "CLAUDE_CODE_TIMEOUT_SECONDS", 0)
        timeout_sec = int(raw_timeout or 0)
        resume_session_id = extract_claude_session_id(compacted_memory)
        base_prompt = build_coder_prompt(
            task_markdown=task_markdown,
            evaluation_result=evaluation_result,
            human_guidance=human_guidance,
            compacted_memory="" if resume_session_id else compacted_memory,
        )

        is_draft_mr = bool((evaluation_result or {}).get("missing_runtime", False))
        all_bash_evidence: list[dict[str, Any]] = []
        total_usage = _extract_token_usage(None)
        total_turns = 0
        last_result_text = ""
        last_session_id = resume_session_id
        review_report = ""

        def _make_result(
            status: CoderStatus,
            *,
            summary: str,
            diff_patch: str = "",
            changed_files: list[str] | None = None,
            escalation_reason: str = "",
            rev_report: str = "",
        ) -> CoderResult:
            saved_memory = format_compacted_memory(last_result_text, last_session_id)
            eval_metrics = {"claude_session_id": last_session_id} if last_session_id else {}
            return CoderResult(
                status=status,
                diff_patch=diff_patch,
                changed_files=list(changed_files or []),
                is_draft_mr=is_draft_mr,
                summary=summary,
                review_report=rev_report,
                test_output=format_bash_evidence(all_bash_evidence),
                escalation_reason=escalation_reason,
                compacted_memory=saved_memory,
                loop_count=total_turns,
                token_usage=total_usage,
                eval_metrics=eval_metrics,
                logs=logs,
            )

        def _run_stage(
            stage_label: str,
            stage_prompt: str,
            *,
            allowed_tools: list[str],
            stage_max_turns: int | None,
            enforce_read_budget: bool,
        ) -> dict[str, Any] | CoderResult:
            nonlocal last_result_text, last_session_id, total_turns
            resume_hint = f" | resume={last_session_id}" if last_session_id else ""
            turns_hint = f"max_turns={stage_max_turns}" if stage_max_turns else "max_turns=unlimited"
            emit(
                f"[ClaudeCode] [{stage_label}] 启动 | model={model or 'default'} "
                f"| {turns_hint}{resume_hint}"
            )
            try:
                outcome = asyncio.run(
                    self._execute_sdk(
                        wt_path=wt_path,
                        prompt=stage_prompt,
                        base_url=base_url,
                        api_key=api_key,
                        model=model,
                        max_turns=stage_max_turns,
                        timeout_sec=timeout_sec,
                        resume_session_id=last_session_id,
                        allowed_tools=allowed_tools,
                        enforce_read_budget=enforce_read_budget,
                        cancel_checker=cancel_checker,
                        emit=emit,
                    )
                )
            except Exception as exc:
                logger.exception(f"ClaudeCodeRunner [{stage_label}] 执行异常")
                err_msg = f"Claude Code SDK [{stage_label}] 执行异常: {exc}"
                emit(f"[ClaudeCode] {err_msg}")
                diff_patch, changed_files = capture_worktree_diff(wt_path, redact=True)
                return _make_result(
                    CoderStatus.FAILED,
                    summary=err_msg,
                    diff_patch=diff_patch,
                    changed_files=changed_files,
                )

            all_bash_evidence.extend(outcome.get("bash_evidence") or [])
            for k in total_usage:
                total_usage[k] += int((outcome.get("token_usage") or {}).get(k) or 0)
            total_turns += int(outcome.get("num_turns") or 0)
            if outcome.get("result_text"):
                last_result_text = outcome["result_text"]
            if outcome.get("session_id"):
                last_session_id = outcome["session_id"]
            emit(
                f"[ClaudeCode] [{stage_label}] 完成 | turns={total_turns} | tokens={total_usage['total_tokens']}"
            )

            if outcome["cancelled"]:
                diff_patch, changed_files = capture_worktree_diff(wt_path, redact=True)
                return _make_result(
                    CoderStatus.FAILED,
                    summary=outcome["error"] or "任务已取消",
                    diff_patch=diff_patch,
                    changed_files=changed_files,
                )

            if outcome["is_error"]:
                diff_patch, changed_files = capture_worktree_diff(wt_path, redact=True)
                status = CoderStatus.NEEDS_HUMAN if outcome.get("hit_max_turns") else CoderStatus.FAILED
                return _make_result(
                    status,
                    summary=outcome["error"] or last_result_text or f"[{stage_label}] 执行失败",
                    diff_patch=diff_patch,
                    changed_files=changed_files,
                    escalation_reason=outcome["error"] or "",
                )
            return outcome

        # Stage 1/5: Plan（只读分析 Spec 与目标源码，输出修改与验证计划）
        if not resume_session_id:
            plan_prompt = (
                f"{base_prompt}\n\n"
                "### 当前阶段：Stage 1/5 [Plan 规划]\n"
                "仅使用只读工具阅读任务书与相关源码（本阶段禁止改文件与执行命令），"
                "输出简洁明确的修改文件清单、实现方案与测试/对账验证计划。"
            )
            stage1 = _run_stage(
                "Stage 1/5 Plan",
                plan_prompt,
                allowed_tools=_READONLY_TOOLS,
                stage_max_turns=stage_turn_limit,
                enforce_read_budget=False,
            )
            if isinstance(stage1, CoderResult):
                return stage1

        # Stage 2/5: Code（专注编码实现）
        code_prompt = (
            (
                f"{base_prompt}\n\n"
                if resume_session_id and not last_result_text
                else ""
            )
            + "### 当前阶段：Stage 2/5 [Code 编码]\n"
            "严格按计划在当前 worktree 内完成源码与单元测试编写（本阶段专注改代码，暂不跑 Bash 命令）。"
        )
        stage2 = _run_stage(
            "Stage 2/5 Code",
            code_prompt,
            allowed_tools=_CODING_TOOLS,
            stage_max_turns=stage_turn_limit,
            enforce_read_budget=True,
        )
        if isinstance(stage2, CoderResult):
            return stage2

        diff_patch, changed_files = capture_worktree_diff(wt_path, redact=True)
        if not changed_files and not diff_patch.strip():
            reason = "Claude Code 在编码阶段未产生任何有效代码变更"
            emit(f"[ClaudeCode] {reason}")
            return _make_result(
                CoderStatus.NEEDS_HUMAN,
                summary=last_result_text or reason,
                escalation_reason=reason,
            )

        # Stage 3/5: Test（编译与单元测试自愈）
        test_prompt = (
            "### 当前阶段：Stage 3/5 [Test 单测与编译]\n"
            "请运行项目编译与单元测试验证改动；若编译或单测失败，直接定位修复源码并重跑直到全部通过。"
        )
        stage3 = _run_stage(
            "Stage 3/5 Test",
            test_prompt,
            allowed_tools=_FULL_TOOLS,
            stage_max_turns=stage_turn_limit,
            enforce_read_budget=False,
        )
        if isinstance(stage3, CoderResult):
            return stage3

        # Stage 4/5: Compare & Review（真实样本/指标对比 + 独立 Reviewer 门禁与打回闭环）
        current_compare_prompt = (
            "### 当前阶段：Stage 4/5 [Compare & Verify 数据对账与验收]\n"
            "请按任务书第 3/4 节要求运行真实样本/数据对比命令（若任务仅含单测则确认最终测试全部通过），"
            "并清理工作区临时输出目录（如 ./tmp/），最后汇报实际命令与量化结果。"
        )
        for review_round in range(self._max_review_rounds + 1):
            stage4 = _run_stage(
                f"Stage 4/5 Compare (第 {review_round + 1} 轮)" if review_round > 0 else "Stage 4/5 Compare",
                current_compare_prompt,
                allowed_tools=_FULL_TOOLS,
                stage_max_turns=stage_turn_limit,
                enforce_read_budget=False,
            )
            if isinstance(stage4, CoderResult):
                return stage4

            diff_patch, changed_files = capture_worktree_diff(wt_path, redact=True)
            test_output = format_bash_evidence(all_bash_evidence)
            passed, review_report = self._reviewer_fn(
                task_markdown=task_markdown,
                diff_patch=diff_patch,
                changed_files=changed_files,
                test_output=test_output,
            )
            if passed:
                emit(
                    f"[ClaudeCode] [Stage 5/5 Done] 验收通过 | 改动文件 {len(changed_files)} 个 "
                    f"| turns={total_turns} | tokens={total_usage['total_tokens']}"
                )
                return _make_result(
                    CoderStatus.SUCCESS,
                    summary=last_result_text or f"已完成编码并修改 {len(changed_files)} 个文件",
                    diff_patch=diff_patch,
                    changed_files=changed_files,
                    rev_report=review_report,
                )

            emit(f"[ClaudeCode] 独立 Reviewer 驳回 (第 {review_round + 1} 轮): {review_report[:220]}")
            if review_round < self._max_review_rounds and last_session_id:
                current_compare_prompt = (
                    "外层独立代码与实测证据 Reviewer 驳回了本次交付，请严格针对以下缺漏项在当前工作区补改或补跑真实命令验证（必须有真实命令输出）：\n\n"
                    f"{review_report}"
                )
                continue

            return _make_result(
                CoderStatus.NEEDS_HUMAN,
                summary=last_result_text or review_report,
                diff_patch=diff_patch,
                changed_files=changed_files,
                escalation_reason=review_report,
                rev_report=review_report,
            )

        return _make_result(CoderStatus.NEEDS_HUMAN, summary=review_report, rev_report=review_report)

    async def _execute_sdk(
        self,
        *,
        wt_path: Path,
        prompt: str,
        base_url: str,
        api_key: str,
        model: str,
        max_turns: int | None,
        timeout_sec: int,
        resume_session_id: str,
        allowed_tools: list[str],
        enforce_read_budget: bool,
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
            ToolResultBlock,
            ToolUseBlock,
            UserMessage,
            query,
        )

        async def _async_emit(msg: str) -> None:
            await asyncio.to_thread(emit, msg)

        async def _is_cancelled() -> bool:
            return bool(cancel_checker and await asyncio.to_thread(cancel_checker))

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
            if not reason and enforce_read_budget and not has_edited_code:
                if tool_name in ("Edit", "Write", "NotebookEdit"):
                    fp = str(tool_input.get("file_path") or "")
                    if not fp.endswith(".py") or "/tmp/" not in fp:
                        has_edited_code = True
                elif tool_name in ("Read", "Glob", "Grep"):
                    read_ops_before_edit += 1
                    if read_ops_before_edit > 20:
                        reason = "效率策略：你已连续检索/读取超过 20 次且尚未修改任何源码文件，请立即开始使用 Write/Edit 编写目标代码！"
            if reason:
                await _async_emit(f"[ClaudeCode] {reason}")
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
            allowed_tools=allowed_tools,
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
        bash_cmd_by_id: dict[str, str] = {}
        bash_evidence: list[dict[str, Any]] = []

        async def _consume() -> None:
            nonlocal token_usage, num_turns, result_text, session_id, is_error, cancelled, hit_max_turns, error_msg
            try:
                async for msg in run_query(prompt=prompt, options=options):
                    if await _is_cancelled():
                        cancelled = True
                        error_msg = "收到人工取消请求，已中止 Claude Code 执行"
                        await _async_emit(f"[ClaudeCode] {error_msg}")
                        break

                    if timeout_sec > 0 and (time.monotonic() - start_ts) > timeout_sec:
                        is_error = True
                        error_msg = f"Claude Code 执行超时（超过 {timeout_sec} 秒）"
                        await _async_emit(f"[ClaudeCode] {error_msg}")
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
                                tool_input = getattr(block, "input", None) or {}
                                if block.name == "Bash" and getattr(block, "id", None):
                                    bash_cmd_by_id[str(block.id)] = str(tool_input.get("command") or "").strip()
                                await _async_emit(_format_tool_use_log(block.name, tool_input))
                            elif isinstance(block, TextBlock) and block.text.strip():
                                preview = block.text.strip().splitlines()[0][:180]
                                await _async_emit(f"[ClaudeCode] {preview}")
                    elif isinstance(msg, UserMessage):
                        content_blocks = msg.content if isinstance(msg.content, list) else []
                        for block in content_blocks:
                            if isinstance(block, ToolResultBlock) and block.tool_use_id in bash_cmd_by_id:
                                cmd = bash_cmd_by_id.pop(block.tool_use_id)
                                out_text = _extract_tool_result_text(block.content)
                                is_err = bool(block.is_error)
                                bash_evidence.append({
                                    "command": cmd,
                                    "is_error": is_err,
                                    "output": out_text,
                                })
                                tail_line = out_text.splitlines()[-1][:140] if out_text else "(无输出)"
                                status_tag = "失败" if is_err else "成功"
                                await _async_emit(f"[ClaudeCode] Bash结果 ({status_tag}): {cmd[:70]} | {tail_line}")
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
                await _async_emit(f"[ClaudeCode] {error_msg}")

        if timeout_sec > 0:
            await asyncio.wait_for(_consume(), timeout=timeout_sec + 30)
        else:
            await _consume()
        return {
            "token_usage": token_usage,
            "num_turns": num_turns,
            "result_text": result_text,
            "session_id": session_id,
            "bash_evidence": bash_evidence,
            "is_error": is_error,
            "cancelled": cancelled,
            "hit_max_turns": hit_max_turns,
            "error": error_msg,
        }
