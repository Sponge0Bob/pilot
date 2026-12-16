import json
import os
import subprocess
from pathlib import Path

import django
import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.contrib.auth.models import User
from django.test import override_settings
from langchain_core.messages import AIMessage

from app.agents.coder.runner import DeepAgentsLangGraphRunner
from app.pipeline.orchestrator import PipelineDispatcher
from app.web.models import CodingTask, TaskStatus
from app.worktree.manager import WorktreeManager


def _init_remote_bare_repo(tmp_path: Path) -> Path:
    remote_bare = tmp_path / "remote_origin.git"
    subprocess.run(["git", "init", "--bare", str(remote_bare)], check=True, capture_output=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", str(remote_bare), str(seed)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(seed), "config", "user.name", "Seed"], check=True)
    subprocess.run(["git", "-C", str(seed), "config", "user.email", "seed@example.com"], check=True)
    subprocess.run(["git", "-C", str(seed), "checkout", "-b", "dev"], check=True, capture_output=True)
    (seed / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (seed / "test_calc.py").write_text("from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(seed), "add", "."], check=True)
    subprocess.run(["git", "-C", str(seed), "commit", "-m", "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(seed), "push", "-u", "origin", "dev"], check=True, capture_output=True)
    return remote_bare


def test_orchestrator_end_to_end_local_preview(tmp_path: Path, monkeypatch):
    remote_bare = _init_remote_bare_repo(tmp_path)
    user, _ = User.objects.get_or_create(username="orch_user", defaults={"password": "pw"})
    task = CodingTask.objects.create(
        user=user,
        title="修复 add",
        project_id=77,
        project_name="team/demo",
        base_branch="dev",
        task_markdown="# 修复\n## 3. 测试运行与验证路径\n```bash\npytest -q\n```\n",
        status=TaskStatus.QUEUED,
        gitlab_issue_iid=12,
        evaluation_result={"clone_url": str(remote_bare)},
    )

    class _MockLLM:
        def __init__(self):
            self.i = 0

        def invoke(self, msgs, **kwargs):
            self.i += 1
            if self.i == 1:
                return AIMessage(content=json.dumps({"complexity": "simple", "needs_human": False}))
            return AIMessage(content=json.dumps({"passed": True, "report": "PASS: 完美修复"}))

    def _agent_factory(model=None, tools=None, system_prompt=None, backend=None):
        class _A:
            def invoke(self, inp, config=None):
                backend.edit("calc.py", "return a - b", "return a + b")
                return {"messages": [AIMessage(content="ok", usage_metadata={"input_tokens": 50, "output_tokens": 20, "total_tokens": 70})]}

        return _A()

    wt_mgr = WorktreeManager(base_dir=tmp_path / "wt")
    monkeypatch.setattr(wt_mgr, "push_branch", lambda *args, **kwargs: None)
    runner = DeepAgentsLangGraphRunner(llm=_MockLLM(), agent_factory=_agent_factory)
    dispatcher = PipelineDispatcher(max_workers=1)

    dispatcher.submit_task(str(task.id), async_exec=False, runner=runner, worktree_manager=wt_mgr)

    task.refresh_from_db()
    assert task.status == TaskStatus.SUCCESS
    assert task.gitlab_mr_iid is None
    assert task.gitlab_mr_url == ""
    assert task.coder_preview["merge_check"]["merge_ready"] is True
    assert len(task.coder_preview.get("commit_sha", "")) == 40
    assert "return a + b" in task.coder_preview["diff_patch"]
    assert "calc.py" in task.coder_preview["changed_files"]
    assert task.coder_preview["review_report"] == "PASS: 完美修复"
    assert task.token_usage["total_tokens"] > 0
    assert not (tmp_path / "wt" / "tasks" / f"task_{task.id}").exists()


def test_orchestrator_needs_human_and_recover_stale(tmp_path: Path):
    remote_bare = _init_remote_bare_repo(tmp_path)
    user, _ = User.objects.get_or_create(username="orch_user2", defaults={"password": "pw"})

    t1 = CodingTask.objects.create(
        user=user,
        title="歧义需求",
        project_id=78,
        project_name="team/demo",
        base_branch="dev",
        task_markdown="# 歧义",
        status=TaskStatus.QUEUED,
        evaluation_result={"clone_url": str(remote_bare)},
    )

    class _NeedHumanLLM:
        def invoke(self, msgs, **kwargs):
            return AIMessage(content=json.dumps({
                "complexity": "complex",
                "needs_human": True,
                "escalation_reason": "缺少关键接口字段定义",
            }))

    dispatcher = PipelineDispatcher(max_workers=1)
    dispatcher.submit_task(
        str(t1.id),
        async_exec=False,
        runner=DeepAgentsLangGraphRunner(llm=_NeedHumanLLM()),
        worktree_manager=WorktreeManager(base_dir=tmp_path / "wt2"),
    )
    t1.refresh_from_db()
    assert t1.status == TaskStatus.FAILED
    assert "缺少关键接口字段" in t1.error_message

    # 僵尸任务恢复测试
    t2 = CodingTask.objects.create(
        user=user,
        title="僵尸任务",
        project_id=78,
        project_name="team/demo",
        base_branch="dev",
        task_markdown="# 僵尸",
        status=TaskStatus.RUNNING,
    )
    recovered = dispatcher.recover_stale_tasks()
    assert recovered >= 1
    t2.refresh_from_db()
    assert t2.status == TaskStatus.FAILED


def test_build_target_branch_issue_prefix_and_recommended(monkeypatch):
    from app.pipeline.orchestrator import build_target_branch

    monkeypatch.setattr("app.pipeline.orchestrator.settings.LLM_API_KEY", "placeholder_key")
    user, _ = User.objects.get_or_create(username="branch_tester")

    t1 = CodingTask(
        user=user,
        title="修复 add 计算",
        project_id=1,
        project_name="team/demo",
        base_branch="dev",
        task_markdown="# 任务",
        gitlab_issue_iid=12,
        revision_round=1,
    )
    assert build_target_branch(t1) == "12-fix-add"

    t2 = CodingTask(
        user=user,
        title="新增重试",
        project_id=1,
        project_name="team/demo",
        base_branch="dev",
        task_markdown="# 任务\n推荐分支: `feat/retry-button`\n",
        gitlab_issue_iid=7,
        revision_round=1,
    )
    assert build_target_branch(t2) == "7-feat-retry-button"

    t3 = CodingTask(
        user=user,
        title="重构路由",
        project_id=1,
        project_name="team/demo",
        base_branch="dev",
        task_markdown="# 任务\n推荐分支: 3-refactor-router\n",
        gitlab_issue_iid=3,
        revision_round=2,
    )
    assert build_target_branch(t3) == "3-refactor-router-r2"


def test_verify_merge_readiness_catches_hollow_tests_and_conflicts(tmp_path: Path):
    from app.pipeline.orchestrator import verify_merge_readiness

    class _MockWT:
        def check_merge_conflicts(self, wt_path, base_branch):
            return False, []

    hollow_diff = (
        "+++ b/tests/test_hollow.py\n"
        "+def test_build_coder_graph_still_works():\n"
        '+    """空壳测试没有实际断言"""\n'
    )
    res_bad = verify_merge_readiness(_MockWT(), tmp_path, "dev", hollow_diff, ["tests/test_hollow.py"])
    assert res_bad["merge_ready"] is False
    assert "test_build_coder_graph_still_works" in res_bad["hollow_tests"]

    real_diff = (
        "+++ b/tests/test_ok.py\n"
        "+def test_real_add():\n"
        "+    assert 1 + 1 == 2\n"
    )
    res_ok = verify_merge_readiness(_MockWT(), tmp_path, "dev", real_diff, ["tests/test_ok.py"])
    assert res_ok["merge_ready"] is True
    assert res_ok["hollow_tests"] == []


def test_orchestrator_pushes_and_creates_mr_to_selected_base_branch(tmp_path: Path, monkeypatch):
    """验证 Stage 2 推送分支后自动向用户选择的 base_branch 发起/更新 MR 并落库"""
    from app.agents.coder.schemas import CoderResult, CoderStatus
    from app.core.config import settings
    from app.gitlab.issues import GitLabIssueService
    from app.gitlab.merge_requests import GitLabMergeRequestService
    from app.pipeline.orchestrator import PipelineDispatcher

    seed = tmp_path / "seed_mr"
    seed.mkdir()
    subprocess.run(["git", "init", "-b", "dev", str(seed)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(seed), "config", "user.name", "T"], check=True)
    subprocess.run(["git", "-C", str(seed), "config", "user.email", "t@e.com"], check=True)
    (seed / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(seed), "add", "."], check=True)
    subprocess.run(["git", "-C", str(seed), "commit", "-m", "init"], check=True, capture_output=True)
    bare = tmp_path / "remote_mr.git"
    subprocess.run(["git", "clone", "--bare", str(seed), str(bare)], check=True, capture_output=True)

    wt_base = tmp_path / "wt_mr"
    monkeypatch.setattr(settings, "WORKTREE_BASE_DIR", str(wt_base))
    monkeypatch.setattr(settings, "GITLAB_PRIVATE_TOKEN", "real-test-token")

    captured_mr: dict = {}

    def _fake_mr(**kwargs):
        captured_mr.update(kwargs)
        return {"iid": 88, "web_url": "https://gitlab.example.com/team/demo/-/merge_requests/88", "title": kwargs["title"]}

    monkeypatch.setattr(GitLabMergeRequestService, "create_or_update_merge_request", staticmethod(_fake_mr))

    class _EditRunner:
        def run(self, worktree_path, task_markdown, **kwargs):
            (Path(worktree_path) / "app.py").write_text("x = 2\n", encoding="utf-8")
            return CoderResult(
                status=CoderStatus.SUCCESS,
                diff_patch="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n",
                changed_files=["app.py"],
                summary="更新 x = 2",
                review_report="PASS",
                test_output="Ran 5 tests OK",
            )

    user = User.objects.get_or_create(username="mr_owner", defaults={"password": "pw"})[0]
    task = CodingTask.objects.create(
        user=user,
        title="支持自动发起 MR",
        project_id=77,
        project_name="team/demo",
        base_branch="dev",
        task_markdown="# 需求",
        gitlab_issue_iid=15,
        evaluation_result={"clone_url": str(bare)},
    )

    PipelineDispatcher(max_workers=1).submit_task(
        str(task.id),
        async_exec=False,
        runner=_EditRunner(),
        worktree_manager=WorktreeManager(base_dir=wt_base),
    )

    task.refresh_from_db()
    assert task.status == TaskStatus.SUCCESS
    assert task.gitlab_mr_iid == 88
    assert "merge_requests/88" in task.gitlab_mr_url
    assert captured_mr["target_branch"] == "dev"
    assert captured_mr["issue_iid"] == 15
    assert captured_mr["reviewer_username"] == "mr_owner"
    assert "# 需求" in captured_mr["task_markdown"]
    assert "Ran 5 tests OK" in captured_mr["test_output"]

    mr_desc = GitLabMergeRequestService.build_mr_description(
        issue_iid=15,
        summary="更新 x = 2",
        review_report="PASS",
        changed_files=["app.py"],
        task_markdown="# 需求 Spec",
        test_output="Ran 5 tests OK",
    )
    assert "## 需求 Spec 摘要" in mr_desc
    assert "## 沙箱测试验证输出" in mr_desc


def test_orchestrator_persists_and_restores_verified_tools_memory_on_retry(tmp_path: Path, monkeypatch):
    """验证编排器在失败时将 verified_tools_memory 落盘，重试时恢复注入 runner.run，成功后清理快照"""
    from app.agents.coder.schemas import CoderResult, CoderStatus
    from app.agents.coder.snapshot import load_snapshot_tools
    from app.core.config import settings

    remote_bare = _init_remote_bare_repo(tmp_path)
    wt_base = tmp_path / "wt-tools-retry"
    monkeypatch.setattr(settings, "WORKTREE_BASE_DIR", str(wt_base))

    user, _ = User.objects.get_or_create(username="tools_retry_user", defaults={"password": "pw"})
    task = CodingTask.objects.create(
        user=user,
        title="fix: 重试恢复已验证工具链",
        project_id=88,
        project_name="team/demo",
        base_branch="dev",
        task_markdown="# 修复",
        status=TaskStatus.QUEUED,
        evaluation_result={"clone_url": str(remote_bare)},
    )

    observed_kwargs: list[dict] = []

    class _FailThenPassRunner:
        def __init__(self):
            self.calls = 0

        def run(self, worktree_path, task_markdown, **kwargs):
            self.calls += 1
            observed_kwargs.append(dict(kwargs))
            if self.calls == 1:
                return CoderResult(
                    status=CoderStatus.FAILED,
                    summary="第 1 次失败",
                    compacted_memory="已定位 calc.py",
                    verified_tools_memory=["uv run pytest -q", "docker run --rm app-img"],
                )
            (Path(worktree_path) / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            return CoderResult(
                status=CoderStatus.SUCCESS,
                diff_patch="--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n",
                changed_files=["calc.py"],
                summary="重试修复成功",
                review_report="PASS",
                test_output="1 passed",
                verified_tools_memory=list(kwargs.get("verified_tools_memory") or []),
            )

    wt_mgr = WorktreeManager(base_dir=wt_base)
    monkeypatch.setattr(wt_mgr, "push_branch", lambda *args, **kwargs: None)
    runner = _FailThenPassRunner()
    dispatcher = PipelineDispatcher(max_workers=1)

    # 第 1 次执行失败：无 diff 也会持久化 compacted_memory 与 verified_tools_memory
    dispatcher.submit_task(str(task.id), async_exec=False, runner=runner, worktree_manager=wt_mgr)
    task.refresh_from_db()
    assert task.status == TaskStatus.FAILED
    assert load_snapshot_tools(str(task.id)) == ["uv run pytest -q", "docker run --rm app-img"]

    # 第 2 次重试：自动将 saved_verified_tools 注入 runner.run，成功后清理快照
    dispatcher.submit_task(str(task.id), async_exec=False, runner=runner, worktree_manager=wt_mgr)
    task.refresh_from_db()
    assert task.status == TaskStatus.SUCCESS
    assert observed_kwargs[1].get("verified_tools_memory") == ["uv run pytest -q", "docker run --rm app-img"]
    assert observed_kwargs[1].get("compacted_memory") == "已定位 calc.py"
    assert load_snapshot_tools(str(task.id)) == []
