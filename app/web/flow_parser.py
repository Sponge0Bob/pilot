"""
flow_parser.py - 从任务日志与状态实时解析 Stage 1 + Stage 2 结构化运转流程图数据
"""
from __future__ import annotations

import re
from typing import Any

_RETRY_SEP_RE = re.compile(r"^===\s*第\s*\d+\s*次(?:重试编码|重新编码)\s*===$")
_MAX_DISPLAY_RUNS = 3


def _split_stage_lines(execution_logs: str) -> tuple[list[str], list[str]]:
    """按 Stage 2 边界将全链路日志切分为 Stage 1 与 Stage 2"""
    lines = (execution_logs or "").splitlines()
    split_idx = None
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if (
            _RETRY_SEP_RE.match(s)
            or "[ContextLoader]" in ln
            or "[Coder]" in ln
            or "[Planner]" in ln
            or "[ClaudeCode] 启动编码引擎" in ln
            or "[ClaudeCode] [Stage " in ln
        ):
            split_idx = idx
            break
    if split_idx is None:
        return lines, []
    return lines[:split_idx], lines[split_idx:]


def _split_stage2_runs(s2_lines: list[str]) -> list[list[str]]:
    """将 Stage 2 日志按重试分割线或 [ContextLoader] 边界切分为多次独立运行"""
    if not s2_lines:
        return []
    runs: list[list[str]] = []
    current: list[str] = []
    for ln in s2_lines:
        s = ln.strip()
        is_explicit_sep = bool(_RETRY_SEP_RE.match(s))
        is_claude_start = "[ClaudeCode] 启动编码引擎" in ln or "[ClaudeCode] [Stage 1/5 Plan] 启动" in ln
        is_ctx_start = ("[ContextLoader]" in ln or is_claude_start) and bool(current) and not _RETRY_SEP_RE.match(current[-1].strip())
        if (is_explicit_sep or is_ctx_start) and current:
            runs.append(current)
            current = [ln]
        else:
            current.append(ln)
    if current:
        runs.append(current)
    return runs


def _build_claude_code_5stage_nodes(
    claude_logs: list[str],
    *,
    is_latest: bool,
    status: str,
    target_branch: str,
    error_message: str,
    preview: dict[str, Any],
) -> list[dict[str, Any]]:
    stage_buckets: dict[str, list[str]] = {
        "plan": [],
        "code": [],
        "test": [],
        "compare": [],
    }
    cur_bucket = "plan"
    for ln in claude_logs:
        if "[Stage 1/5 Plan]" in ln:
            cur_bucket = "plan"
        elif "[Stage 2/5 Code]" in ln:
            cur_bucket = "code"
        elif "[Stage 3/5 Test]" in ln:
            cur_bucket = "test"
        elif "[Stage 4/5 Compare" in ln or "[Stage 5/5 Done]" in ln or "独立 Reviewer 驳回" in ln:
            cur_bucket = "compare"
        stage_buckets[cur_bucket].append(ln)

    done_ln = next((ln for ln in reversed(claude_logs) if "[Stage 5/5 Done]" in ln), "")
    error_logs = [
        ln for ln in claude_logs
        if any(k in ln for k in ("执行异常", "超时", "已中止", "未配置有效的", "未产生任何有效代码变更"))
    ]
    reject_logs = [ln for ln in claude_logs if "独立 Reviewer 驳回" in ln]

    def _stage_state(bucket_key: str, next_started: bool) -> str:
        logs = stage_buckets[bucket_key]
        if any(ln in error_logs for ln in logs):
            return "failed"
        if is_latest and status == "SUCCESS":
            return "done"
        if logs and (next_started or bool(done_ln)):
            return "done"
        if logs and is_latest and status in ("RUNNING", "TESTING"):
            return "running"
        if logs and (not is_latest or status in ("FAILED", "NEEDS_HUMAN")):
            return "failed"
        return "pending"

    plan_logs = stage_buckets["plan"]
    code_logs = stage_buckets["code"]
    test_logs = stage_buckets["test"]
    compare_logs = stage_buckets["compare"]

    plan_reused = not plan_logs and bool(code_logs)
    plan_state = "done" if plan_reused else _stage_state("plan", bool(code_logs))
    code_state = _stage_state("code", bool(test_logs))
    test_state = _stage_state("test", bool(compare_logs))

    if is_latest and status == "SUCCESS":
        compare_state = "done"
    elif done_ln and not error_logs:
        compare_state = "done"
    elif any(ln in error_logs for ln in compare_logs):
        compare_state = "failed"
    elif reject_logs and (not is_latest or status in ("FAILED", "NEEDS_HUMAN")):
        compare_state = "failed"
    elif reject_logs and is_latest and status in ("RUNNING", "TESTING"):
        compare_state = "warn"
    elif compare_logs and is_latest and status in ("RUNNING", "TESTING"):
        compare_state = "running"
    elif compare_logs and (not is_latest or status in ("FAILED", "NEEDS_HUMAN")):
        compare_state = "failed"
    else:
        compare_state = "pending"

    code_tools = [ln for ln in code_logs if "工具调用:" in ln]
    test_bash = [ln for ln in test_logs if "Bash结果" in ln]
    if is_latest and preview.get("changed_files"):
        code_sum = f"{len(preview.get('changed_files') or [])} 个改动文件"
    elif done_ln:
        m_files = re.search(r"改动文件\s*(\d+)\s*个", done_ln)
        code_sum = f"{m_files.group(1)} 个改动文件" if m_files else "编码完成"
    elif code_tools:
        code_sum = f"工具 {len(code_tools)} 次"
    else:
        code_sum = "待编码"

    merge_check = (preview.get("merge_check") if isinstance(preview.get("merge_check"), dict) else {}) if is_latest else {}
    run_passed = bool(done_ln) and not error_logs
    if is_latest and status == "SUCCESS" and target_branch:
        push_state = "done"
        push_sum = f"已推 {target_branch}"
    elif merge_check and merge_check.get("merge_ready") is False:
        push_state = "failed"
        push_sum = str(merge_check.get("summary") or "合并审查拦截")[:40]
    elif (is_latest and status == "FAILED" and error_message) or (not is_latest and not run_passed):
        push_state = "failed"
        push_sum = "未推送"
    elif not is_latest and run_passed:
        push_state = "done"
        push_sum = "该次已完成"
    else:
        push_state = "pending"
        push_sum = "待推送"

    return [
        {
            "id": "plan",
            "title": "方案规划",
            "state": plan_state,
            "count": len([ln for ln in plan_logs if "工具调用:" in ln]) or (1 if plan_logs else 0),
            "summary": "沿用上轮" if plan_reused else ("已规划" if plan_state == "done" else ("进行中" if plan_state == "running" else "待规划")),
            "logs": plan_logs or (["续跑模式跳过 Stage 1/5，沿用上一轮规划"] if plan_reused else ["待执行"]),
        },
        {
            "id": "coder",
            "title": "自主编码",
            "state": code_state,
            "count": len(code_tools),
            "summary": code_sum,
            "logs": code_logs or ["待执行"],
        },
        {
            "id": "test_runner",
            "title": "单测验证",
            "state": test_state,
            "count": len(test_bash) or len([ln for ln in test_logs if "工具调用:" in ln]),
            "summary": "已通过" if test_state == "done" else ("未通过" if test_state == "failed" else "待测试"),
            "logs": test_logs or ["待执行"],
        },
        {
            "id": "reviewer",
            "title": "验收审查",
            "state": compare_state,
            "count": len(reject_logs) or (1 if compare_state == "done" else 0),
            "summary": "验收通过" if compare_state == "done" else (f"驳回 {len(reject_logs)} 次" if reject_logs else "待验收"),
            "logs": compare_logs or ([str(preview.get("review_report"))] if (is_latest and preview.get("review_report")) else ["待验收"]),
        },
        {
            "id": "push",
            "title": "推送分支",
            "state": push_state,
            "count": 1 if push_state == "done" else 0,
            "summary": push_sum,
            "logs": [merge_check.get("summary") or push_sum] if (merge_check or push_state != "pending") else ["待推送"],
        },
    ]


def _build_claude_code_stage2_nodes(
    run_lines: list[str],
    *,
    is_latest: bool,
    status: str,
    target_branch: str,
    error_message: str,
    preview: dict[str, Any],
) -> list[dict[str, Any]]:
    claude_logs = [ln for ln in run_lines if "[ClaudeCode]" in ln]
    if any(re.search(r"\[Stage\s+[1-5]/5\b", ln) for ln in claude_logs):
        return _build_claude_code_5stage_nodes(
            claude_logs,
            is_latest=is_latest,
            status=status,
            target_branch=target_branch,
            error_message=error_message,
            preview=preview,
        )
    start_logs = [ln for ln in claude_logs if "启动编码引擎" in ln]
    tool_call_logs = [ln for ln in claude_logs if "工具调用:" in ln]
    done_ln = next((ln for ln in reversed(claude_logs) if "编码完成" in ln), "")
    error_logs = [
        ln for ln in claude_logs
        if any(k in ln for k in ("执行异常", "超时", "已中止", "未配置有效的", "未产生文件改动"))
    ]

    init_state = "done" if start_logs else ("running" if is_latest and status == "RUNNING" else "pending")

    if is_latest and status == "SUCCESS":
        coder_state = "done"
    elif done_ln and not error_logs:
        coder_state = "done"
    elif is_latest and status in ("RUNNING", "TESTING"):
        coder_state = "running"
    elif error_logs or (not is_latest and not done_ln) or (is_latest and status in ("FAILED", "NEEDS_HUMAN")):
        coder_state = "failed"
    else:
        coder_state = "pending"

    if is_latest and preview.get("changed_files"):
        coder_sum = f"{len(preview.get('changed_files') or [])} 个改动文件"
    elif done_ln:
        m_files = re.search(r"改动文件\s*(\d+)\s*个", done_ln)
        m_turns = re.search(r"turns=(\d+)", done_ln)
        if m_files:
            coder_sum = f"{m_files.group(1)} 个改动文件"
        elif m_turns:
            coder_sum = f"共 {m_turns.group(1)} 轮"
        else:
            coder_sum = "编码完成"
    elif tool_call_logs:
        coder_sum = f"调用工具 {len(tool_call_logs)} 次"
    else:
        coder_sum = "待编码"

    if is_latest and status == "SUCCESS":
        verify_state = "done"
    elif error_logs and (not is_latest or status in ("FAILED", "NEEDS_HUMAN")):
        verify_state = "failed"
    elif done_ln:
        verify_state = "done"
    elif is_latest and status in ("RUNNING", "TESTING"):
        verify_state = "running"
    else:
        verify_state = "pending"

    verify_sum = "已通过" if verify_state == "done" else ("未通过" if verify_state == "failed" else "待校验")
    verify_logs = [ln for ln in claude_logs if "编码完成" in ln or ln in error_logs]

    merge_check = (preview.get("merge_check") if isinstance(preview.get("merge_check"), dict) else {}) if is_latest else {}
    run_passed = bool(done_ln) and not error_logs
    if is_latest and status == "SUCCESS" and target_branch:
        push_state = "done"
        push_sum = f"已推 {target_branch}"
    elif merge_check and merge_check.get("merge_ready") is False:
        push_state = "failed"
        push_sum = str(merge_check.get("summary") or "合并审查拦截")[:40]
    elif (is_latest and status == "FAILED" and error_message) or (not is_latest and not run_passed):
        push_state = "failed"
        push_sum = "未推送"
    elif not is_latest and run_passed:
        push_state = "done"
        push_sum = "该次已完成"
    else:
        push_state = "pending"
        push_sum = "待推送"

    return [
        {
            "id": "claude_init",
            "title": "启动引擎",
            "state": init_state,
            "count": 1 if start_logs else 0,
            "summary": "Claude Code" if start_logs else "待启动",
            "logs": start_logs or ["待启动"],
        },
        {
            "id": "coder",
            "title": "自主编码与自测",
            "state": coder_state,
            "count": len(tool_call_logs),
            "summary": coder_sum,
            "logs": [ln for ln in claude_logs if ln not in start_logs] or claude_logs or ["待执行"],
        },
        {
            "id": "verify",
            "title": "改动校验",
            "state": verify_state,
            "count": len(verify_logs),
            "summary": verify_sum,
            "logs": verify_logs or [verify_sum],
        },
        {
            "id": "push",
            "title": "推送分支",
            "state": push_state,
            "count": 1 if push_state == "done" else 0,
            "summary": push_sum,
            "logs": [merge_check.get("summary") or push_sum] if (merge_check or push_state != "pending") else ["待推送"],
        },
    ]


def _extract_run_stats(
    run_lines: list[str],
    *,
    is_latest: bool,
    status: str,
    preview: dict[str, Any],
    token_usage: dict[str, Any],
) -> dict[str, Any]:
    """从单次 Stage 2 运行日志提炼该轮独立的 turns 与 tokens（避免跨 Run 串值）"""
    tokens = 0
    turns = 0
    for ln in reversed(run_lines):
        if not tokens:
            m_tok = re.search(r"\btokens=(\d+)\b", ln) or re.search(r"\[STAGE 2 TOKEN USAGE\][^\n]*\btotal=(\d+)\b", ln)
            if m_tok:
                tokens = int(m_tok.group(1))
        if not turns:
            m_turn = re.search(r"\bturns=(\d+)\b", ln) or re.search(r"\[Coder\]\s*第\s*(\d+)/\d+\s*轮", ln)
            if m_turn:
                turns = int(m_turn.group(1))
        if tokens and turns:
            break

    is_running = bool(is_latest and status in ("RUNNING", "TESTING"))
    if not is_running and is_latest:
        if not tokens:
            s2_tok = token_usage.get("stage2") if isinstance(token_usage.get("stage2"), dict) else {}
            tokens = int(s2_tok.get("total_tokens") or token_usage.get("total_tokens") or 0)
        if not turns:
            turns = int(preview.get("loop_count") or 0)

    return {
        "turns": turns,
        "tokens": tokens,
        "is_running": is_running,
    }


def _build_stage2_nodes(
    run_lines: list[str],
    *,
    is_latest: bool,
    status: str,
    target_branch: str,
    error_message: str,
    preview: dict[str, Any],
) -> list[dict[str, Any]]:
    if any("[ClaudeCode]" in ln for ln in run_lines):
        return _build_claude_code_stage2_nodes(
            run_lines,
            is_latest=is_latest,
            status=status,
            target_branch=target_branch,
            error_message=error_message,
            preview=preview,
        )
    ctx_logs = [ln for ln in run_lines if "[ContextLoader]" in ln]
    plan_logs = [ln for ln in run_lines if "[Planner]" in ln]
    coder_logs = [
        ln for ln in run_lines
        if any(k in ln for k in ("[Coder]", "[Agent->", "[Tool<-", "[Agent思考]"))
    ]
    test_logs = [ln for ln in run_lines if "[TestRunner]" in ln]
    review_logs = [ln for ln in run_lines if "[ReviewerAgent]" in ln]
    reflect_logs = [ln for ln in run_lines if "[Reflector]" in ln or "[RECOVERY]" in ln]

    coder_rounds = len([ln for ln in run_lines if re.search(r"\[Coder\]\s*第\s*\d+", ln)]) or (1 if coder_logs else 0)
    test_count = len(test_logs)
    review_count = len(review_logs)
    reflect_count = len(reflect_logs)

    stage2_started = bool(run_lines) or (is_latest and status in ("RUNNING", "TESTING", "SUCCESS", "FAILED", "NEEDS_HUMAN"))
    ctx_state = "done" if ctx_logs else ("running" if is_latest and status == "RUNNING" and not run_lines else "pending")

    if any("NEEDS_HUMAN" in ln for ln in plan_logs):
        plan_state = "failed"
    elif plan_logs:
        plan_state = "done"
    elif ctx_logs and is_latest and status in ("RUNNING", "TESTING"):
        plan_state = "running"
    else:
        plan_state = "pending"

    last_test = test_logs[-1] if test_logs else ""
    if any(k in last_test for k in ("测试通过", "passed=True")):
        test_state = "done"
    elif any(k in last_test for k in ("失败", "passed=False", "受阻")):
        test_state = "warn" if (is_latest and status in ("RUNNING", "TESTING")) else "failed"
    elif test_logs:
        test_state = "done"
    elif is_latest and status == "TESTING":
        test_state = "running"
    else:
        test_state = "pending"

    last_review = review_logs[-1] if review_logs else ""
    if any(k in last_review for k in ("PASS", "通过")):
        review_state = "done"
    elif any(k in last_review for k in ("打回", "REJECT")):
        review_state = "warn" if (is_latest and status in ("RUNNING", "TESTING")) else "failed"
    elif is_latest and status == "SUCCESS" and preview.get("review_report"):
        review_state = "done"
    else:
        review_state = "pending"

    if any(k in ln for ln in reflect_logs for k in ("熔断", "升级", "耗尽")) and (not is_latest or status == "FAILED"):
        reflect_state = "failed"
    elif reflect_logs:
        reflect_state = "warn"
    else:
        reflect_state = "pending"

    if is_latest and status == "SUCCESS":
        coder_state = "done"
    elif not is_latest and review_state == "done":
        coder_state = "done"
    elif is_latest and status in ("RUNNING", "TESTING") and stage2_started:
        coder_state = "running"
    elif coder_logs and (not is_latest or status in ("FAILED", "NEEDS_HUMAN")):
        coder_state = "failed"
    else:
        coder_state = "pending"

    merge_check = (preview.get("merge_check") if isinstance(preview.get("merge_check"), dict) else {}) if is_latest else {}
    if is_latest and status == "SUCCESS" and target_branch:
        push_state = "done"
        push_sum = f"已推 {target_branch}"
    elif merge_check and merge_check.get("merge_ready") is False:
        push_state = "failed"
        push_sum = str(merge_check.get("summary") or "合并审查拦截")[:40]
    elif (is_latest and status == "FAILED" and error_message) or (not is_latest and review_state != "done"):
        push_state = "failed"
        push_sum = "未推送"
    elif not is_latest and review_state == "done":
        push_state = "done"
        push_sum = "该次已完成"
    else:
        push_state = "pending"
        push_sum = "待推送"

    return [
        {
            "id": "context_loader",
            "title": "目录扫描",
            "state": ctx_state,
            "count": len(ctx_logs),
            "summary": "已索引工作区" if ctx_logs else "待扫描",
            "logs": ctx_logs or ["待执行"],
        },
        {
            "id": "planner",
            "title": "难度规划",
            "state": plan_state,
            "count": len(plan_logs),
            "summary": (plan_logs[-1].split("]", 1)[-1].strip()[:24] if plan_logs else "待规划"),
            "logs": plan_logs or ["待执行"],
        },
        {
            "id": "coder",
            "title": "自主编码",
            "state": coder_state,
            "count": coder_rounds,
            "summary": (
                f"{len(preview.get('changed_files') or [])} 个改动文件"
                if (is_latest and preview.get("changed_files"))
                else (f"第 {coder_rounds} 轮" if coder_rounds else "待编码")
            ),
            "logs": coder_logs or ["待执行"],
        },
        {
            "id": "test_runner",
            "title": "沙箱测试",
            "state": test_state,
            "count": test_count,
            "summary": "已通过" if test_state == "done" else ("未通过" if test_count else "待测试"),
            "logs": test_logs or ["待执行"],
        },
        {
            "id": "reviewer",
            "title": "MR 审批",
            "state": review_state,
            "count": review_count or (1 if review_state == "done" else 0),
            "summary": "审批通过" if review_state == "done" else ("审批打回" if review_count else "待审批"),
            "logs": review_logs or ([str(preview.get("review_report"))] if (is_latest and preview.get("review_report")) else ["待审批"]),
        },
        {
            "id": "reflector",
            "title": "反思换路",
            "state": reflect_state,
            "count": reflect_count,
            "summary": f"触发 {reflect_count} 次" if reflect_count else "未触发",
            "logs": reflect_logs or ["未触发（一次通过）"],
        },
        {
            "id": "push",
            "title": "推送分支",
            "state": push_state,
            "count": 1 if push_state == "done" else 0,
            "summary": push_sum,
            "logs": [merge_check.get("summary") or push_sum] if (merge_check or push_state != "pending") else ["待推送"],
        },
    ]


def _split_stage1_runs(s1_lines: list[str]) -> list[list[str]]:
    """按轮次边界将 Stage 1 日志切分为多次独立评估运行"""
    if not s1_lines:
        return []
    runs: list[list[str]] = []
    cur: list[str] = []
    for ln in s1_lines:
        if re.search(r"第\s*\d+\s*轮", ln) and cur:
            runs.append(cur)
            cur = [ln]
        else:
            cur.append(ln)
    if cur:
        runs.append(cur)
    return runs


def _build_stage1_nodes(
    s1_lines: list[str],
    *,
    is_latest: bool,
    task: Any,
    eval_res: dict[str, Any],
    status: str,
    has_stage2: bool,
) -> list[dict[str, Any]]:
    """构建单次 Stage 1 评估的节点列表"""
    precheck_logs = [
        ln for ln in s1_lines
        if any(k in ln for k in ("[STAGE 1", "[STAGE 2: PRECHECK", "[STAGE 2: BLOCKED", "] branch:", "] input:", "] env:"))
    ]
    arch_logs = [
        ln for ln in s1_lines
        if any(
            k in ln
            for k in (
                "[STAGE 3", "[AGENT INIT]", "[ROUND ", "-> CALL ", "<- RESULT ",
                "[GATE 1", "[ENV GATE", "[TOKEN USAGE]", "[DECISION]",
                "[Agent->", "[Tool<-", "[Agent思考]", "[ClaudeCode Gate1]",
            )
        )
    ]
    issue_logs = [ln for ln in s1_lines if "[STAGE 4" in ln or "ISSUE" in ln.upper()]

    if not is_latest:
        precheck_ok = any("PASS" in ln or "通过" in ln for ln in precheck_logs) or bool(arch_logs)
        precheck_state = "done" if precheck_ok else "failed"
        precheck_sum = "分支与格式校验通过" if precheck_ok else "前置检查未通过"
        arch_state = "failed" if arch_logs else "pending"
        arch_sum = "准入评估驳回" if arch_logs else "未执行"
        issue_state = "failed" if arch_logs else "pending"
        issue_sum = "未立项"
    else:
        precheck_info = eval_res.get("precheck") if isinstance(eval_res.get("precheck"), dict) else {}
        precheck_passed = precheck_info.get("passed")
        if precheck_passed is False or (status == "REJECTED" and not arch_logs):
            precheck_state = "failed"
            precheck_sum = "前置检查未通过"
        elif precheck_passed is True or arch_logs or task.gitlab_issue_iid or has_stage2:
            precheck_state = "done"
            precheck_sum = "分支与格式校验通过"
        elif status in ("PENDING", "EVALUATING"):
            precheck_state = "running"
            precheck_sum = "检查中"
        else:
            precheck_state = "pending"
            precheck_sum = "等待执行"

        dec = eval_res.get("decision") if isinstance(eval_res.get("decision"), dict) else {}
        risk_name = str(
            eval_res.get("risk_level_name")
            or dec.get("risk_level_name")
            or eval_res.get("risk_level")
            or dec.get("risk_level")
            or ""
        ).strip()
        can_issue = (
            eval_res.get("can_proceed_to_issue")
            if "can_proceed_to_issue" in eval_res
            else dec.get("can_proceed_to_issue")
        )
        if status == "REJECTED" and (arch_logs or can_issue is False):
            arch_state = "failed"
            arch_sum = risk_name or "准入评估驳回"
        elif can_issue is True or status == "CONFIRMING" or task.gitlab_issue_iid or has_stage2:
            arch_state = "done"
            arch_sum = risk_name or "评估通过"
        elif status == "EVALUATING" and arch_logs:
            arch_state = "running"
            arch_sum = "审查中"
        else:
            arch_state = "pending"
            arch_sum = "未执行"

        if task.gitlab_issue_iid:
            issue_state = "done"
            issue_sum = f"Issue #{task.gitlab_issue_iid}"
        elif status == "CONFIRMING":
            issue_state = "running"
            issue_sum = "待确认立项"
        elif status == "REJECTED":
            issue_state = "failed"
            issue_sum = "未立项"
        else:
            issue_state = "pending"
            issue_sum = "待立项"

    return [
        {
            "id": "precheck",
            "title": "前置检查",
            "state": precheck_state,
            "count": 1 if precheck_state != "pending" else 0,
            "summary": precheck_sum,
            "logs": precheck_logs or [precheck_sum],
        },
        {
            "id": "architect",
            "title": "架构师审查",
            "state": arch_state,
            "count": len([ln for ln in arch_logs if "[Agent->" in ln or "-> CALL " in ln or "[ClaudeCode Gate1] 调用工具:" in ln]) or (1 if arch_state != "pending" else 0),
            "summary": arch_sum,
            "logs": arch_logs or [arch_sum],
        },
        {
            "id": "issue",
            "title": "立项建单",
            "state": issue_state,
            "count": 1 if task.gitlab_issue_iid else 0,
            "summary": issue_sum,
            "logs": issue_logs or [issue_sum],
        },
    ]


def build_task_execution_flow(task: Any) -> dict[str, Any]:
    """实时构建 Stage 1 与 Stage 2（均按执行次数拆分）的流程图节点列表（零数据库迁移）"""
    raw_logs = getattr(task, "execution_logs", "") or ""
    s1_lines, s2_lines = _split_stage_lines(raw_logs)
    eval_res = task.evaluation_result if isinstance(task.evaluation_result, dict) else {}
    preview = task.coder_preview if isinstance(task.coder_preview, dict) else {}
    status = str(getattr(task, "status", "") or "")
    target_branch = str(getattr(task, "target_branch", "") or "")
    error_message = str(getattr(task, "error_message", "") or "")

    # --- Stage 1 按执行次数拆分 ---
    raw_s1_runs = _split_stage1_runs(s1_lines) or [[]]
    stage1_runs: list[dict[str, Any]] = []
    total_s1_runs = len(raw_s1_runs)
    for idx, run_lines in enumerate(raw_s1_runs):
        nodes = _build_stage1_nodes(
            run_lines,
            is_latest=(idx == total_s1_runs - 1),
            task=task,
            eval_res=eval_res,
            status=status,
            has_stage2=bool(s2_lines),
        )
        stage1_runs.append({
            "run_index": idx + 1,
            "label": f"Run {idx + 1}",
            "nodes": nodes,
        })

    # --- Stage 2 按执行次数拆分 ---
    raw_runs = _split_stage2_runs(s2_lines) or [[]]
    stage2_runs: list[dict[str, Any]] = []
    total_runs = len(raw_runs)
    token_usage = task.token_usage if isinstance(getattr(task, "token_usage", None), dict) else {}
    for idx, run_lines in enumerate(raw_runs):
        is_latest = idx == total_runs - 1
        nodes = _build_stage2_nodes(
            run_lines,
            is_latest=is_latest,
            status=status,
            target_branch=target_branch,
            error_message=error_message,
            preview=preview,
        )
        stage2_runs.append({
            "run_index": idx + 1,
            "label": f"Run {idx + 1}",
            "nodes": nodes,
            "raw_logs": "\n".join(run_lines),
            "stats": _extract_run_stats(
                run_lines,
                is_latest=is_latest,
                status=status,
                preview=preview,
                token_usage=token_usage,
            ),
        })

    stage1_runs = stage1_runs[-_MAX_DISPLAY_RUNS:]
    stage2_runs = stage2_runs[-_MAX_DISPLAY_RUNS:]

    return {
        "stage1": stage1_runs[-1]["nodes"],
        "stage1_runs": stage1_runs,
        "stage2": stage2_runs[-1]["nodes"],
        "stage2_runs": stage2_runs,
        "total_runs": total_runs if s2_lines else 0,
    }


_ACTIVE_TASK_STATUSES = {"PENDING", "EVALUATING", "QUEUED", "RUNNING", "TESTING"}
_AI_SUMMARY_INTERVAL_SECONDS = 300


def _detect_current_stage(status: str, s1_lines: list[str], s2_lines: list[str]) -> str:
    if status == "SUCCESS":
        return "已完成"
    if status == "FAILED":
        return "执行失败"
    if status == "NEEDS_HUMAN":
        return "待人工处理"
    if status == "REJECTED":
        return "准入驳回"
    if status == "CONFIRMING":
        return "待确认立项"
    if not s2_lines:
        return "Stage 1 评估" if s1_lines or status == "EVALUATING" else "排队中"

    for ln in reversed(s2_lines):
        if "[Stage 5/5 Done]" in ln:
            return "Stage 5/5 验收通过"
        if "[Stage 4/5 Compare" in ln or "[ReviewerAgent]" in ln:
            return "Stage 4 验收审查"
        if "[Stage 3/5 Test]" in ln or "[TestRunner]" in ln:
            return "Stage 3 单测验证"
        if "[Stage 2/5 Code]" in ln or "[Coder]" in ln or "[Agent->" in ln:
            return "Stage 2 自主编码"
        if "[Stage 1/5 Plan]" in ln or "[Planner]" in ln or "[ContextLoader]" in ln:
            return "Stage 1 方案规划"
    return "Stage 2 编码中"


def summarize_live_progress(task: Any) -> dict[str, Any]:
    """零成本提炼任务当前进展、最近关键动作、活跃心跳与缓存的 AI 播报"""
    from datetime import datetime
    from django.utils import timezone

    raw_logs = getattr(task, "execution_logs", "") or ""
    status = str(getattr(task, "status", "") or "")
    s1_lines, s2_lines = _split_stage_lines(raw_logs)
    current_stage = _detect_current_stage(status, s1_lines, s2_lines)

    non_empty = [ln.strip() for ln in raw_logs.splitlines() if ln.strip()]
    key_lines = [
        ln for ln in non_empty
        if "工具调用:" not in ln
        and "[Agent->" not in ln
        and "[Tool<-" not in ln
        and any(
            k in ln
            for k in (
                "[ClaudeCode]", "[ClaudeCode Gate1]", "[Coder]", "[Planner]",
                "[TestRunner]", "[ReviewerAgent]", "[Reflector]",
                "[STAGE ", "[DECISION]", "[RECOVERY]",
            )
        )
    ]
    recent_actions = [ln[:140] for ln in key_lines[-3:]]
    headline = recent_actions[-1] if recent_actions else (
        "任务运行中，等待日志输出" if status in _ACTIVE_TASK_STATUSES else f"当前状态：{status or '未知'}"
    )

    now = timezone.now()
    updated_at = getattr(task, "updated_at", None)
    seconds_since_update: int | None = None
    if updated_at is not None:
        try:
            if timezone.is_naive(updated_at):
                updated_at = timezone.make_aware(updated_at, timezone.get_current_timezone())
            seconds_since_update = max(0, int((now - updated_at).total_seconds()))
        except Exception:
            seconds_since_update = None

    is_active = status in _ACTIVE_TASK_STATUSES
    is_stalled = bool(is_active and seconds_since_update is not None and seconds_since_update >= 360)

    preview = task.coder_preview if isinstance(getattr(task, "coder_preview", None), dict) else {}
    ai_summary = str(preview.get("ai_progress_summary") or "").strip()
    ai_updated_raw = str(preview.get("ai_progress_updated_at") or "").strip()
    ai_age_seconds: int | None = None
    if ai_updated_raw:
        try:
            ai_dt = datetime.fromisoformat(ai_updated_raw.replace("Z", "+00:00"))
            if timezone.is_naive(ai_dt):
                ai_dt = timezone.make_aware(ai_dt, timezone.get_current_timezone())
            ai_age_seconds = max(0, int((now - ai_dt).total_seconds()))
        except ValueError:
            ai_age_seconds = None

    ai_summary_due = bool(
        is_active and non_empty and (ai_age_seconds is None or ai_age_seconds >= _AI_SUMMARY_INTERVAL_SECONDS)
    )

    return {
        "is_active": is_active,
        "current_stage": current_stage,
        "headline": headline,
        "recent_actions": recent_actions,
        "seconds_since_update": seconds_since_update,
        "is_stalled": is_stalled,
        "ai_summary": ai_summary,
        "ai_summary_updated_at": ai_updated_raw,
        "ai_summary_age_seconds": ai_age_seconds,
        "ai_summary_due": ai_summary_due,
    }
