"""
reviewer.py - 独立 Code Review 节点（支持只读查证工具，核对 Task.md 验收标准 + git diff + 测试结果）
"""
from __future__ import annotations

import re
from typing import Any, Callable

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool

from app.agents.coder.context.token_manager import TokenTracker
from app.agents.coder.nodes.planner import parse_json_payload
from app.agents.coder.prompts import build_reviewer_system_prompt
from app.agents.coder.sandbox_backend import WorktreeSandboxBackend
from app.agents.coder.state import CoderGraphState


def _build_readonly_tools(backend: WorktreeSandboxBackend):
    @tool
    def read_code(
        file_path: str | None = None,
        path: str | None = None,
        offset: int = 0,
        limit: int = 200,
    ) -> str:
        """只读查看仓库中指定文件的指定行区间，核对调用链或接口定义（兼容 file_path / path 参数名）。"""
        target = (file_path or path or "").strip()
        if not target:
            return "Error: 请提供 file_path 或 path 参数"
        res = backend.read(target, offset=offset, limit=limit)
        if res.error:
            return f"Error: {res.error}"
        return (res.file_data or {}).get("content", "")

    @tool
    def grep_code(pattern: str, path: str = ".") -> str:
        """只读正则检索代码符号或调用点。"""
        res = backend.grep(pattern, path=path, max_count=50)
        if res.error:
            return f"Error: {res.error}"
        matches = res.matches or []
        return "\n".join(f"{m['path']}:{m['line']}: {m['text']}" for m in matches) or "(无匹配)"

    @tool
    def glob_files(pattern: str, path: str = ".") -> str:
        """按通配符查找仓库文件。"""
        res = backend.glob(pattern, path=path)
        if res.error:
            return f"Error: {res.error}"
        return "\n".join(m["path"] for m in (res.matches or [])) or "(无匹配)"

    return [read_code, grep_code, glob_files]


def find_hollow_tests_in_diff(diff_patch: str) -> list[str]:
    """检测 diff 中新增的空壳测试函数（仅有 pass / ... / docstring，无实质逻辑或断言）"""
    if not diff_patch:
        return []
    added_lines = [
        line[1:]
        for line in diff_patch.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    hollow: list[str] = []
    i = 0
    while i < len(added_lines):
        m = re.match(r"^\s*(?:async\s+)?def\s+(test_[A-Za-z0-9_]+)\s*\(", added_lines[i])
        if not m:
            i += 1
            continue
        fn_name = m.group(1)
        fn_indent = len(added_lines[i]) - len(added_lines[i].lstrip())
        i += 1
        body_lines: list[str] = []
        while i < len(added_lines):
            cur = added_lines[i]
            if cur.strip() and (len(cur) - len(cur.lstrip())) <= fn_indent:
                break
            if cur.strip() and not cur.strip().startswith("#"):
                body_lines.append(cur.strip())
            i += 1
        stripped_body = [
            b for b in body_lines
            if b not in ("pass", "...")
            and not (b.startswith('"""') and b.endswith('"""'))
            and not (b.startswith("'''") and b.endswith("'''"))
        ]
        if not stripped_body:
            hollow.append(fn_name)
    return hollow


_SOURCE_CODE_EXTS = (".rs", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".c", ".cc", ".cpp", ".h", ".hpp", ".java", ".kt", ".html", ".css")
_DATA_ARTIFACT_EXTS = (".csv", ".tsv", ".json", ".jsonl", ".txt", ".log", ".parquet")
_BATCH_ARTIFACT_THRESHOLD = 5
_TEST_FIXTURE_DIRS = ("tests/", "test/", "fixtures/", "testdata/")


def _find_suspect_temp_files(changed_files: list[str], task_markdown: str) -> list[str]:
    """识别未在 Task.md 中提及的疑似临时调试脚本或大批量临时评测产物，供 Reviewer 对照需求核验"""
    task_lower = (task_markdown or "").lower()
    suspects: list[str] = []
    unrequested_data_files: list[str] = []

    for f in changed_files or []:
        norm = str(f).replace("\\", "/").strip()
        lower = norm.lower()
        basename = lower.rsplit("/", 1)[-1]
        if lower in task_lower or (len(basename) >= 5 and basename in task_lower):
            continue
        is_tmp_or_eval = any(
            seg in lower for seg in ("/tmp/", "tmp/", "eval_out", "eval_tmp", "scratch", "artifacts")
        )
        is_tmp_script = basename == "run_tests.sh" or basename.startswith(
            ("run_test", "debug_", "verify_", "tmp_", "temp_", "scratch_", "repro_")
        )
        if (
            lower.endswith((".log", ".tmp", ".bak", ".orig"))
            or is_tmp_script
            or (is_tmp_or_eval and lower.endswith(_DATA_ARTIFACT_EXTS))
        ):
            suspects.append(norm)
        elif lower.endswith(_DATA_ARTIFACT_EXTS) and not any(
            lower.startswith(d) or f"/{d}" in lower for d in _TEST_FIXTURE_DIRS
        ):
            unrequested_data_files.append(norm)

    if len(unrequested_data_files) >= _BATCH_ARTIFACT_THRESHOLD:
        suspects.extend(unrequested_data_files)
    return suspects


def _prioritize_source_diff(diff_patch: str, limit: int = 16000) -> tuple[str, bool]:
    """优先保留源码文件 diff，避免大体积数据文件把源码 diff 挤出 16KB 窗口"""
    if len(diff_patch) <= limit:
        return diff_patch, False
    chunks = re.split(r"(?=^diff --git )", diff_patch, flags=re.MULTILINE)
    src_chunks: list[str] = []
    other_chunks: list[str] = []
    for ch in chunks:
        if not ch.strip():
            continue
        first_line = ch.splitlines()[0].lower().rstrip('"')
        if any(first_line.endswith(ext) for ext in _SOURCE_CODE_EXTS):
            src_chunks.append(ch)
        else:
            other_chunks.append(ch)
    ordered = "".join(src_chunks + other_chunks)
    return ordered[:limit], len(ordered) > limit


def reviewer_node(
    state: CoderGraphState,
    llm: Any,
    token_tracker: TokenTracker,
    backend: WorktreeSandboxBackend | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    logs = list(state.get("logs") or [])
    diff_patch = (state.get("diff_patch") or "").strip()
    changed_files = state.get("changed_files") or []

    if not diff_patch and not changed_files:
        report = "REJECT: 工作区没有任何代码变更（空 diff），拒绝通过 Review。"
        msg = f"[ReviewerAgent] 打回: {report}"
        logs.append(msg)
        if log_cb:
            log_cb(msg)
        return {
            "review_passed": False,
            "review_report": report,
            "logs": logs,
            "token_usage": token_tracker.to_dict(),
        }

    hollow_tests = find_hollow_tests_in_diff(diff_patch)
    if hollow_tests:
        report = f"REJECT: 检测到空壳测试函数（无实质断言或测试逻辑）: {', '.join(hollow_tests)}，请补全真实有效测试后再提交审批。"
        msg = f"[ReviewerAgent] 打回: {report}"
        logs.append(msg)
        if log_cb:
            log_cb(msg)
        return {
            "review_passed": False,
            "review_report": report,
            "logs": logs,
            "token_usage": token_tracker.to_dict(),
        }

    suspect_tmp = _find_suspect_temp_files(changed_files, state.get("task_markdown", ""))
    suspect_block = (
        "\n- ⚠️ **疑似未要求的临时/日志产物（请对照 Task.md 核实：若 Task.md 明确要求该产物切勿误杀；"
        "若非需求要求请打回，并在 report 中明确提示 Coder 将其迁往系统 `/tmp/` 隔离目录如 `/tmp/abpilot_eval_*` 并从 worktree 移除）**："
        f"{', '.join(suspect_tmp[:12])}"
        if suspect_tmp
        else ""
    )

    diff_preview, was_truncated = _prioritize_source_diff(diff_patch, limit=16000)
    trunc_note = (
        f"\n... [diff 已截断，原文共 {len(diff_patch)} 字符；请务必调用 read_code / glob_files / grep_code 亲自查证完整源码与产物路径] ..."
        if was_truncated
        else ""
    )
    coder_evidence = (state.get("coder_summary") or "").strip()
    evidence_block = f"\n\n### Coder 自测与实测命令记录\n{coder_evidence[-4000:]}" if coder_evidence else ""
    chk_items = state.get("verification_checklist") or []
    chk_block = (
        "\n\n### 必须逐项核验的验证清单\n" + "\n".join(f"- {c}" for c in chk_items)
        if chk_items
        else ""
    )

    prompt = (
        f"### 需求任务书 (Task.md)\n{state['task_markdown']}\n\n"
        f"### 改动文件列表（共 {len(changed_files)} 个）\n{', '.join(changed_files[:30])}{suspect_block}\n\n"
        f"### git diff 补丁（已优先展示源码）\n```diff\n{diff_preview}{trunc_note}\n```"
        f"{chk_block}\n\n"
        f"### 沙箱独立门禁测试输出\n{(state.get('test_output') or '')[-6000:]}"
        f"{evidence_block}"
    )

    messages: list[Any] = [
        SystemMessage(content=build_reviewer_system_prompt()),
        HumanMessage(content=prompt),
    ]

    if backend is not None and hasattr(llm, "bind_tools"):
        ro_tools = _build_readonly_tools(backend)
        tool_map = {t.name: t for t in ro_tools}
        bound_llm = llm.bind_tools(ro_tools)
        resp = None
        for _ in range(6):
            resp = bound_llm.invoke(messages)
            token_tracker.record_usage(resp)
            messages.append(resp)
            tcalls = getattr(resp, "tool_calls", None) or []
            if not tcalls:
                break
            for tc in tcalls:
                t_obj = tool_map.get(tc.get("name"))
                if not t_obj:
                    t_out = f"未知只读工具: {tc.get('name')}"
                else:
                    try:
                        t_out = t_obj.invoke(tc.get("args") or {})
                    except Exception as exc:
                        t_out = f"工具参数或执行错误: {exc}"
                messages.append(ToolMessage(content=str(t_out)[:4000], tool_call_id=tc.get("id", "ro")))
        if resp is None or getattr(resp, "tool_calls", None):
            resp = llm.invoke(messages)
            token_tracker.record_usage(resp)
    else:
        resp = llm.invoke(messages)
        token_tracker.record_usage(resp)

    content = (getattr(resp, "content", None) or "").strip()
    parsed = parse_json_payload(content) if content else {}

    if "passed" not in parsed:
        reasoning_text = str((getattr(resp, "additional_kwargs", None) or {}).get("reasoning_content") or "").strip()
        if reasoning_text:
            r_parsed = parse_json_payload(reasoning_text)
            if "passed" in r_parsed:
                parsed = r_parsed
                content = reasoning_text

    if "passed" not in parsed:
        force_msg = HumanMessage(
            content='请立即停止思考，直接输出最终 JSON 裁决（不要输出任何思考过程或多余文本），格式严格为：{"passed": true, "report": "..."}'
        )
        retry_llm = llm
        try:
            from langchain_openai import ChatOpenAI
            from app.core.llm import create_chat_llm
            if isinstance(llm, ChatOpenAI):
                retry_llm = create_chat_llm(temperature=0.0, streaming=False, thinking_mode=False)
        except Exception:
            retry_llm = llm
        retry_resp = retry_llm.invoke([*messages, force_msg])
        token_tracker.record_usage(retry_resp)
        retry_content = (getattr(retry_resp, "content", None) or "").strip()
        if retry_content:
            content = retry_content
            parsed = parse_json_payload(content)

    passed = bool(parsed.get("passed", False))
    report = str(parsed.get("report") or content).strip() or "ReviewerAgent 未能输出有效裁决报告"

    # 若 Reviewer 返回了结构化 checklist 且任一项未通过，代码层强制判定 REJECT（防 LLM 软放行）
    raw_checklist = parsed.get("checklist")
    if isinstance(raw_checklist, list):
        failed_items = [
            str(item.get("item") or "未命名核验项").strip()
            for item in raw_checklist
            if isinstance(item, dict) and item.get("verified") is False
        ]
        if failed_items and passed:
            passed = False
            report = f"REJECT: 以下核验项未通过或缺少实测证据 ({', '.join(failed_items)})。\n{report}"

    if not passed and suspect_tmp and "/tmp/" not in report:
        report = (
            f"{report}\n[临时文件清理指引] 检测到疑似未要求的临时调试脚本或临时评测产物 "
            f"({', '.join(suspect_tmp[:12])})；若非 Task.md 明确要求提交的正式产物，"
            "请将其迁往系统 /tmp/ 隔离目录（如 /tmp/abpilot_eval_*）并从 worktree 中移除。"
        )

    msg = f"[ReviewerAgent] 走查结论: {'PASS' if passed else 'REJECT'} | {report[:120]}"
    logs.append(msg)
    if log_cb:
        log_cb(msg)

    return {
        "review_passed": passed,
        "review_report": report,
        "logs": logs,
        "token_usage": token_tracker.to_dict(),
    }
