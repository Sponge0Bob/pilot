"""
flow_parser.py - 从任务日志与状态实时解析 Stage 1 + Stage 2 结构化运转流程图数据
"""
from __future__ import annotations

import re
from typing import Any

_RETRY_SEP_RE = re.compile(r"^===\s*第\s*\d+\s*次(?:重试编码|重新编码)\s*===$")


def _split_stage_lines(execution_logs: str) -> tuple[list[str], list[str]]:
    """按 Stage 2 边界将全链路日志切分为 Stage 1 与 Stage 2"""
    lines = (execution_logs or "").splitlines()
    split_idx = None
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if _RETRY_SEP_RE.match(s) or "[ContextLoader]" in ln or "[Coder]" in ln or "[Planner]" in ln:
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
        is_ctx_start = "[ContextLoader]" in ln and bool(current) and not _RETRY_SEP_RE.match(current[-1].strip())
        if (is_explicit_sep or is_ctx_start) and current:
            runs.append(current)
            current = [ln]
        else:
            current.append(ln)
    if current:
        runs.append(current)
    return runs


def _build_stage2_nodes(
    run_lines: list[str],
    *,
    is_latest: bool,
    status: str,
    target_branch: str,
    error_message: str,
    preview: dict[str, Any],
) -> list[dict[str, Any]]:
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
                "[Agent->", "[Tool<-", "[Agent思考]",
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
            "count": len([ln for ln in arch_logs if "[Agent->" in ln or "-> CALL " in ln]) or (1 if arch_state != "pending" else 0),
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
        })

    return {
        "stage1": stage1_runs[-1]["nodes"],
        "stage1_runs": stage1_runs,
        "stage2": stage2_runs[-1]["nodes"],
        "stage2_runs": stage2_runs,
        "total_runs": total_runs if s2_lines else 0,
    }
