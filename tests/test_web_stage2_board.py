import json
import os

import django
import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.contrib.auth.models import User
from django.test import Client, override_settings

from app.web.models import CodingTask, TaskStatus


@override_settings(ALLOWED_HOSTS=["*"])
def test_stage2_board_endpoints_and_rendering(monkeypatch):
    user, _ = User.objects.get_or_create(username="dev1")
    admin, _ = User.objects.get_or_create(username="admin1", defaults={"is_staff": True})
    if not admin.is_staff:
        admin.is_staff = True
        admin.save()

    t_queued = CodingTask.objects.create(
        user=user,
        title="排队任务",
        project_id=1,
        project_name="team/app",
        base_branch="dev",
        task_markdown="# 任务",
        status=TaskStatus.QUEUED,
        gitlab_issue_iid=55,
    )
    t_human = CodingTask.objects.create(
        user=user,
        title="待人工任务",
        project_id=1,
        project_name="team/app",
        base_branch="dev",
        task_markdown="# 任务",
        status=TaskStatus.NEEDS_HUMAN,
        gitlab_issue_iid=56,
        error_message="请确认 API 路径",
    )
    t_failed = CodingTask.objects.create(
        user=user,
        title="中断失败任务",
        project_id=1,
        project_name="team/app",
        base_branch="dev",
        task_markdown="# 任务",
        status=TaskStatus.FAILED,
        gitlab_issue_iid=57,
        error_message="验证失败",
    )
    t_done = CodingTask.objects.create(
        user=user,
        title="完成任务",
        project_id=1,
        project_name="team/app",
        base_branch="dev",
        task_markdown="# 任务",
        status=TaskStatus.SUCCESS,
        token_usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        coder_preview={"diff_patch": "--- a/x.py\n+++ b/x.py", "review_report": "PASS", "loop_count": 0},
    )

    submitted = []

    class _DummyDispatcher:
        def submit_task(self, task_id, human_guidance="", async_exec=True):
            submitted.append((task_id, human_guidance))

        def request_cancel(self, task_id):
            CodingTask.objects.filter(id=task_id).update(cancel_requested=True)
            return True

        def recover_stale_tasks(self):
            return 0

    monkeypatch.setattr("app.pipeline.orchestrator.get_dispatcher", lambda: _DummyDispatcher())

    client = Client()
    client.force_login(user)

    # 1. 看板页面渲染
    resp = client.get("/tasks/")
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert "开始编码" in html
    assert "重试编码" in html
    assert "重新编码" in html
    assert "deleteCleanupCheckbox" in html
    assert "补充说明重试" not in html
    assert "retryGuidanceModal" not in html
    assert "查看 Diff &amp; Review" not in html
    assert "coderPreviewModal" not in html
    assert "debug-log-viewer.js" in html
    assert "debugFlowGraph" in html
    assert "tasks-board.js" in html

    # 2. 启动任务 API
    r_start = client.post(f"/api/tasks/{t_queued.id}/start/", data="{}", content_type="application/json")
    assert r_start.status_code == 200
    assert submitted[-1] == (str(t_queued.id), "")

    # 3. 中止任务 API
    r_cancel = client.post(f"/api/tasks/{t_queued.id}/cancel/", data="{}", content_type="application/json")
    assert r_cancel.status_code == 200
    t_queued.refresh_from_db()
    assert t_queued.cancel_requested is True

    # 4. FAILED / NEEDS_HUMAN 一键重试 API（保留原 Issue #57，直接置为 RUNNING）
    r_retry_failed = client.post(
        f"/api/tasks/{t_failed.id}/retry/",
        data="{}",
        content_type="application/json",
    )
    assert r_retry_failed.status_code == 200
    t_failed.refresh_from_db()
    assert t_failed.gitlab_issue_iid == 57
    assert t_failed.status == TaskStatus.RUNNING
    assert t_failed.retry_count == 1
    assert submitted[-1] == (str(t_failed.id), "")

    # 5. 任务详情含 coder_preview 与 execution_logs
    r_det = client.get(f"/api/tasks/{t_done.id}/detail/")
    assert r_det.status_code == 200
    det_json = r_det.json()["task"]
    assert det_json["coder_preview"]["review_report"] == "PASS"
    assert "execution_logs" in det_json

    # 6. 管理员详情含 execution_logs 与 retry_count，且管理员看板渲染诊断指标容器
    client.force_login(admin)
    admin_resp = client.get("/tasks/")
    assert admin_resp.status_code == 200
    assert "debugEvalMetricsGrid" in admin_resp.content.decode("utf-8")
    r_admin_det = client.get(f"/api/tasks/{t_done.id}/detail/")
    assert r_admin_det.status_code == 200
    assert "execution_logs" in r_admin_det.json()["task"]
    assert "retry_count" in r_admin_det.json()["task"]
    assert "execution_flow" in r_admin_det.json()["task"]


def test_build_task_execution_flow_parses_stage1_and_stage2_loops():
    from app.web.flow_parser import build_task_execution_flow

    user, _ = User.objects.get_or_create(username="flow_tester")
    t = CodingTask.objects.create(
        user=user,
        title="流程图解析测试",
        project_id=5,
        project_name="team/app",
        base_branch="dev",
        target_branch="5-feat-flow",
        task_markdown="# 任务",
        status=TaskStatus.SUCCESS,
        gitlab_issue_iid=5,
        evaluation_result={"can_proceed_to_issue": True, "risk_level_name": "LEVEL_1_LOW"},
        coder_preview={
            "changed_files": ["a.py"],
            "review_report": "PASS",
            "merge_check": {"merge_ready": True, "summary": "合并前审查通过"},
        },
        execution_logs=(
            "[STAGE 1] 前置检查通过\n"
            "[AGENT INIT] 模型=qwen3.6-27b\n"
            "[STAGE 4: ISSUE CREATED] #5\n"
            "[ContextLoader] 已扫描隔离工作区\n"
            "[Planner] 难度=2/5\n"
            "[Coder] 第 1/10 轮编码开始\n"
            "[TestRunner] 测试失败 (exit_code=1): pytest -q\n"
            "[Reflector] 第 1 轮归因完成 (action=retry)\n"
            "[Coder] 第 2/10 轮编码开始\n"
            "[TestRunner] 全部 1 项沙箱测试通过 (exit_code=0)\n"
            "[ReviewerAgent] 审批通过\n"
        ),
    )
    flow = build_task_execution_flow(t)
    s1 = {n["id"]: n for n in flow["stage1"]}
    s2 = {n["id"]: n for n in flow["stage2"]}
    assert s1["precheck"]["state"] == "done"
    assert s1["architect"]["state"] == "done"
    assert s1["issue"]["summary"] == "Issue #5"
    assert s2["coder"]["count"] == 2
    assert s2["test_runner"]["count"] == 2
    assert s2["reflector"]["count"] == 1
    assert s2["reflector"]["state"] == "warn"
    assert s2["push"]["state"] == "done"

    # 多轮重试拆分 + PASS 识别（即使前一次被打回，最后一次 PASS 应为 done）
    t_multi = CodingTask.objects.create(
        user=user,
        title="多次重试拆分测试",
        project_id=6,
        project_name="team/app",
        base_branch="dev",
        target_branch="6-feat-multi",
        task_markdown="# 任务",
        status=TaskStatus.SUCCESS,
        gitlab_issue_iid=6,
        execution_logs=(
            "[ContextLoader] 第1次扫描\n"
            "[Coder] 第 1/10 轮编码开始\n"
            "[ReviewerAgent] 打回: 缺少测试\n"
            "=== 第 1 次重新编码 ===\n"
            "[ContextLoader] 第2次扫描\n"
            "[Coder] 第 1/10 轮编码开始\n"
            "[ReviewerAgent] 打回: 仍需修复\n"
            "[Coder] 第 2/10 轮编码开始\n"
            "[ReviewerAgent] 走查结论: PASS | 完美\n"
        ),
    )
    flow_m = build_task_execution_flow(t_multi)
    assert flow_m["total_runs"] == 2
    assert len(flow_m["stage2_runs"]) == 2
    assert [r["label"] for r in flow_m["stage2_runs"]] == ["Run 1", "Run 2"]
    assert len(flow_m["stage1_runs"]) == 1
    assert flow_m["stage1_runs"][0]["label"] == "Run 1"
    r1 = {n["id"]: n for n in flow_m["stage2_runs"][0]["nodes"]}
    r2 = {n["id"]: n for n in flow_m["stage2_runs"][1]["nodes"]}
    assert r1["context_loader"]["count"] == 1
    assert r1["reviewer"]["state"] == "failed"
    assert r2["context_loader"]["count"] == 1
    assert r2["coder"]["count"] == 2
    assert r2["reviewer"]["state"] == "done"
    assert r2["push"]["state"] == "done"


@override_settings(ALLOWED_HOSTS=["*"])
def test_delete_task_closes_unfinished_gitlab_issue(monkeypatch):
    from app.gitlab.issues import GitLabIssueService

    user, _ = User.objects.get_or_create(username="dev_del_issue")
    t_failed = CodingTask.objects.create(
        user=user,
        title="待删失败任务",
        project_id=12,
        project_name="team/app",
        base_branch="dev",
        task_markdown="# 任务",
        status=TaskStatus.FAILED,
        gitlab_issue_iid=99,
    )
    t_done = CodingTask.objects.create(
        user=user,
        title="已完成任务",
        project_id=12,
        project_name="team/app",
        base_branch="dev",
        task_markdown="# 任务",
        status=TaskStatus.SUCCESS,
        gitlab_issue_iid=100,
    )

    closed_calls = []
    monkeypatch.setattr(
        GitLabIssueService,
        "close_issue",
        classmethod(lambda cls, project_id, issue_iid: closed_calls.append((project_id, issue_iid)) or True),
    )

    client = Client()
    client.force_login(user)

    r1 = client.post(f"/api/tasks/{t_failed.id}/delete/")
    assert r1.status_code == 200
    assert closed_calls == [(12, 99)]

    # SUCCESS 默认未传 cleanup_remote 时不关闭 Issue
    r2 = client.post(f"/api/tasks/{t_done.id}/delete/")
    assert r2.status_code == 200
    assert closed_calls == [(12, 99)]


@override_settings(ALLOWED_HOSTS=["*"])
def test_delete_cleans_unmerged_remote_branch_and_success_retry(monkeypatch):
    from app.gitlab.issues import GitLabIssueService

    user, _ = User.objects.get_or_create(username="dev_branch_cleanup")
    t_failed = CodingTask.objects.create(
        user=user,
        title="失败清理分支",
        project_id=33,
        project_name="team/app",
        base_branch="dev",
        target_branch="31-fix-bug",
        task_markdown="# 任务",
        status=TaskStatus.FAILED,
        gitlab_issue_iid=31,
    )
    t_done_unmerged = CodingTask.objects.create(
        user=user,
        title="完成但未合并",
        project_id=33,
        project_name="team/app",
        base_branch="dev",
        target_branch="32-feat-unmerged",
        task_markdown="# 任务",
        status=TaskStatus.SUCCESS,
        gitlab_issue_iid=32,
    )
    t_done_merged = CodingTask.objects.create(
        user=user,
        title="完成且已合并",
        project_id=33,
        project_name="team/app",
        base_branch="dev",
        target_branch="33-feat-merged",
        task_markdown="# 任务",
        status=TaskStatus.SUCCESS,
        gitlab_issue_iid=33,
    )

    closed_issues = []
    deleted_branches = []
    submitted = []

    monkeypatch.setattr(
        GitLabIssueService,
        "is_branch_merged",
        classmethod(lambda cls, project_id, branch_name, target_branch="": branch_name == "33-feat-merged"),
    )
    monkeypatch.setattr(
        GitLabIssueService,
        "close_issue",
        classmethod(lambda cls, project_id, issue_iid: closed_issues.append(issue_iid) or True),
    )
    monkeypatch.setattr(
        GitLabIssueService,
        "delete_remote_branch_if_unmerged",
        classmethod(lambda cls, project_id, branch_name, target_branch="": deleted_branches.append(branch_name) or True),
    )

    class _DummyDispatcher:
        def submit_task(self, task_id, human_guidance="", async_exec=True):
            submitted.append(task_id)

    monkeypatch.setattr("app.pipeline.orchestrator.get_dispatcher", lambda: _DummyDispatcher())

    client = Client()
    client.force_login(user)

    # 1. SUCCESS 未合入分支支持重新编码（先删远端分支再重跑）
    r_retry_ok = client.post(f"/api/tasks/{t_done_unmerged.id}/retry/", data="{}", content_type="application/json")
    assert r_retry_ok.status_code == 200
    assert "32-feat-unmerged" in deleted_branches
    assert str(t_done_unmerged.id) in submitted

    # 2. SUCCESS 已合入分支禁止重新编码覆盖
    r_retry_merged = client.post(f"/api/tasks/{t_done_merged.id}/retry/", data="{}", content_type="application/json")
    assert r_retry_merged.status_code == 400

    # 3. 非 SUCCESS 删除自动关 Issue + 删未合并远端分支
    r_del_fail = client.post(f"/api/tasks/{t_failed.id}/delete/")
    assert r_del_fail.status_code == 200
    assert 31 in closed_issues
    assert "31-fix-bug" in deleted_branches

    # 4. SUCCESS 带 cleanup_remote=True 时，已合入任务绝不关 Issue 也不删远端分支
    r_del_merged = client.post(
        f"/api/tasks/{t_done_merged.id}/delete/",
        data=json.dumps({"cleanup_remote": True}),
        content_type="application/json",
    )
    assert r_del_merged.status_code == 200
    assert 33 not in closed_issues
    assert "33-feat-merged" not in deleted_branches


def test_merge_issue_labels_strictly_respects_user_selection():
    from app.gitlab.issues import GitLabIssueService

    assert GitLabIssueService._merge_issue_labels(
        priority="p1",
        selected_labels=["doing", "doing"],
        extra_labels=["enhancement", "todo"],
    ) == ["doing"]

    assert GitLabIssueService._merge_issue_labels(
        priority="p1",
        selected_labels=[],
        extra_labels=["enhancement"],
    ) == ["todo"]


@override_settings(ALLOWED_HOSTS=["*"])
def test_create_task_mr_api_updates_task(monkeypatch):
    from app.gitlab.merge_requests import GitLabMergeRequestService

    user, _ = User.objects.get_or_create(username="dev_mr_btn")
    task = CodingTask.objects.create(
        user=user,
        title="一键创建 MR 测试",
        project_id=22,
        project_name="team/app",
        base_branch="dev",
        target_branch="15-feat-mr-btn",
        task_markdown="# 任务",
        status=TaskStatus.SUCCESS,
        gitlab_issue_iid=15,
        coder_preview={"diff_patch": "--- a/x.py\n+++ b/x.py", "summary": "ok", "target_branch": "15-feat-mr-btn"},
    )

    monkeypatch.setattr(
        GitLabMergeRequestService,
        "create_or_update_merge_request",
        classmethod(lambda cls, **kwargs: {
            "iid": 205,
            "web_url": "https://gitlab.example.com/team/app/-/merge_requests/205",
            "title": kwargs["title"],
            "is_draft": False,
        }),
    )

    client = Client()
    client.force_login(user)
    resp = client.post(f"/api/tasks/{task.id}/create-mr/", data="{}", content_type="application/json")
    assert resp.status_code == 200
    assert resp.json()["mr_iid"] == 205
    task.refresh_from_db()
    assert task.gitlab_mr_iid == 205
    assert task.gitlab_mr_url.endswith("/205")


def test_flow_parser_supports_claude_code_gate1_and_gate2():
    from types import SimpleNamespace
    from app.web.flow_parser import build_task_execution_flow

    logs = "\n".join([
        "[STAGE 1] 前置检查开始",
        "[STAGE 2: PRECHECK] PASS",
        "[ClaudeCode Gate1] 调用工具: list_repo_files",
        "[ClaudeCode Gate1] 调用工具: read_repo_file",
        "[ClaudeCode Gate1] 智能体结束探索，原始返回: {}",
        "[STAGE 4] ISSUE #18 created",
        "[ClaudeCode] 启动编码引擎 | model=qwen4-35b | max_turns=30 | endpoint=http://127.0.0.1:11000/v1",
        "[ClaudeCode] 工具调用: Read | app/web/views.py",
        "[ClaudeCode] 工具调用: Edit | app/web/views.py",
        "[ClaudeCode] 编码完成 | 改动文件 2 个 | turns=5 | tokens=1200",
    ])
    task = SimpleNamespace(
        execution_logs=logs,
        evaluation_result={"precheck": {"passed": True}, "can_proceed_to_issue": True},
        coder_preview={"changed_files": ["app/web/views.py", "tests/test_views.py"]},
        status=TaskStatus.SUCCESS,
        target_branch="18-feat-claude-logs",
        error_message="",
        gitlab_issue_iid=18,
    )

    flow = build_task_execution_flow(task)
    arch_node = next(n for n in flow["stage1"] if n["id"] == "architect")
    assert arch_node["state"] == "done"
    assert arch_node["count"] == 2

    assert flow["total_runs"] == 1
    assert [n["id"] for n in flow["stage2"]] == ["claude_init", "coder", "verify", "push"]
    assert all(n["state"] == "done" for n in flow["stage2"])
    coder_node = next(n for n in flow["stage2"] if n["id"] == "coder")
    assert coder_node["count"] == 2
    assert "2 个改动文件" in coder_node["summary"]


def test_flow_parser_splits_multiple_claude_code_runs_and_failed_state():
    from types import SimpleNamespace
    from app.web.flow_parser import build_task_execution_flow

    logs = "\n".join([
        "[STAGE 2: PRECHECK] PASS",
        "[ClaudeCode] 启动编码引擎 | model=qwen4-35b | max_turns=30",
        "[ClaudeCode] 工具调用: Read | app/a.py",
        "[ClaudeCode] 执行异常: timeout",
        "=== 第 2 次重试编码 ===",
        "[ClaudeCode] 启动编码引擎 | model=qwen4-35b | max_turns=30",
        "[ClaudeCode] 工具调用: Edit | app/a.py",
        "[ClaudeCode] 编码完成 | 改动文件 1 个 | turns=3 | tokens=800",
    ])
    task = SimpleNamespace(
        execution_logs=logs,
        evaluation_result={"precheck": {"passed": True}, "can_proceed_to_issue": True},
        coder_preview={"changed_files": ["app/a.py"]},
        status=TaskStatus.SUCCESS,
        target_branch="19-feat-retry",
        error_message="",
        gitlab_issue_iid=19,
    )

    flow = build_task_execution_flow(task)
    assert flow["total_runs"] == 2
    run1_nodes = {n["id"]: n for n in flow["stage2_runs"][0]["nodes"]}
    run2_nodes = {n["id"]: n for n in flow["stage2_runs"][1]["nodes"]}
    assert run1_nodes["coder"]["state"] == "failed"
    assert run1_nodes["verify"]["state"] == "failed"
    assert run1_nodes["push"]["state"] == "failed"
    assert all(n["state"] == "done" for n in run2_nodes.values())


@override_settings(ALLOWED_HOSTS=["*"])
def test_retry_success_task_clears_old_mr_and_branch(monkeypatch):
    from types import SimpleNamespace
    from app.gitlab.issues import GitLabIssueService

    user, _ = User.objects.get_or_create(username="dev_retry_clear_mr")
    task = CodingTask.objects.create(
        user=user,
        title="已交付重跑清理旧MR",
        project_id=12,
        project_name="demo/repo",
        base_branch="dev",
        task_markdown="## 背景\nok\n## 方案\nok\n## 验证\nok\n## 验收\nok",
        status=TaskStatus.SUCCESS,
        gitlab_issue_iid=8,
        gitlab_issue_url="https://gitlab.example.com/demo/repo/-/issues/8",
        gitlab_mr_iid=1,
        gitlab_mr_url="https://gitlab.example.com/demo/repo/-/merge_requests/1",
        target_branch="8-feat-test",
        coder_preview={"diff_patch": "diff --git a/a.py b/a.py"},
    )

    monkeypatch.setattr(GitLabIssueService, "is_branch_merged", classmethod(lambda cls, *a, **kw: False))
    monkeypatch.setattr(GitLabIssueService, "delete_remote_branch_if_unmerged", classmethod(lambda cls, *a, **kw: True))
    monkeypatch.setattr("app.pipeline.orchestrator.get_dispatcher", lambda: SimpleNamespace(submit_task=lambda *a, **kw: None))

    client = Client()
    client.force_login(user)
    resp = client.post(f"/api/tasks/{task.id}/retry/", data="{}", content_type="application/json")
    assert resp.status_code == 200
    task.refresh_from_db()
    assert task.gitlab_mr_iid is None
    assert task.gitlab_mr_url == ""
    assert task.target_branch == ""
    assert task.coder_preview == {}


def test_flow_parser_caps_displayed_runs_to_latest_three():
    from types import SimpleNamespace
    from app.web.flow_parser import build_task_execution_flow

    chunks = ["[STAGE 2: PRECHECK] PASS"]
    for i in range(1, 9):
        if i > 1:
            chunks.append(f"=== 第 {i} 次重试编码 ===")
        chunks.append(f"[ClaudeCode] 启动编码引擎 | model=qwen4-35b | max_turns=30")
        chunks.append(f"[ClaudeCode] 编码完成 | 改动文件 1 个 | turns=2 | tokens=100")

    task = SimpleNamespace(
        execution_logs="\n".join(chunks),
        evaluation_result={"precheck": {"passed": True}, "can_proceed_to_issue": True},
        coder_preview={"changed_files": ["app/a.py"]},
        status=TaskStatus.SUCCESS,
        target_branch="20-feat-ring-runs",
        error_message="",
        gitlab_issue_iid=20,
    )

    flow = build_task_execution_flow(task)
    assert flow["total_runs"] == 8
    assert [r["label"] for r in flow["stage2_runs"]] == ["Run 6", "Run 7", "Run 8"]


def test_flow_parser_supports_claude_code_5stage_pipeline_logs():
    from types import SimpleNamespace
    from app.web.flow_parser import build_task_execution_flow

    logs = "\n".join([
        "[STAGE 2: PRECHECK] PASS",
        "[ClaudeCode Gate1] 调用工具: list_repo_files",
        "[ClaudeCode] [Stage 1/5 Plan] 启动 | model=qwen4-35b | max_turns=20",
        "[ClaudeCode] 工具调用: Read | app/web/views.py",
        "[ClaudeCode] [Stage 2/5 Code] 启动 | model=qwen4-35b | max_turns=20 | resume=sess-1",
        "[ClaudeCode] 工具调用: Edit | app/web/views.py",
        "[ClaudeCode] [Stage 3/5 Test] 启动 | model=qwen4-35b | max_turns=15 | resume=sess-1",
        "[ClaudeCode] Bash结果 (exit=0): uv run pytest | 10 passed",
        "[ClaudeCode] [Stage 4/5 Compare] 启动 | model=qwen4-35b | max_turns=15 | resume=sess-1",
        "[ClaudeCode] [Stage 5/5 Done] 验收通过 | 改动文件 2 个 | turns=12 | tokens=5000",
    ])
    task = SimpleNamespace(
        execution_logs=logs,
        evaluation_result={"precheck": {"passed": True}, "can_proceed_to_issue": True},
        coder_preview={"changed_files": ["app/web/views.py", "tests/test_views.py"]},
        status=TaskStatus.SUCCESS,
        target_branch="21-feat-5stage",
        error_message="",
        gitlab_issue_iid=21,
    )

    flow = build_task_execution_flow(task)
    assert flow["total_runs"] == 1
    assert [n["id"] for n in flow["stage2"]] == ["plan", "coder", "test_runner", "reviewer", "push"]
    assert all(n["state"] == "done" for n in flow["stage2"])
    assert next(n for n in flow["stage2"] if n["id"] == "coder")["count"] == 1
    assert next(n for n in flow["stage2"] if n["id"] == "test_runner")["count"] == 1
    assert flow["stage2_runs"][0]["stats"] == {"turns": 12, "tokens": 5000, "is_running": False}
