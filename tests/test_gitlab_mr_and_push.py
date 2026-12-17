import json
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.contrib.auth.models import User
from langchain_core.messages import AIMessage

from app.agents.coder.runner import DeepAgentsLangGraphRunner
from app.gitlab.merge_requests import GitLabMergeRequestService
from app.pipeline.orchestrator import PipelineDispatcher
from app.web.models import CodingTask, TaskStatus
from app.worktree.manager import WorktreeManager


def test_mr_service_live_payload_and_draft(monkeypatch):
    fake_mr_draft = MagicMock(iid=87, web_url="https://gitlab.example.com/team/app/-/merge_requests/87", title="WIP: 修复登录超时")
    fake_mr_live = MagicMock(iid=88, web_url="https://gitlab.example.com/team/app/-/merge_requests/88", title="修复登录超时")
    fake_project = MagicMock()
    fake_project.mergerequests.create.side_effect = [fake_mr_draft, fake_mr_live]
    fake_user = MagicMock(id=777)
    fake_gl = MagicMock()
    fake_gl.projects.get.return_value = fake_project
    fake_gl.users.list.return_value = [fake_user]

    monkeypatch.setattr("app.gitlab.merge_requests.GitLabClient.get_client", lambda: fake_gl)

    draft = GitLabMergeRequestService.create_merge_request(
        project_id=10,
        source_branch="feat/issue-9",
        target_branch="dev",
        title="修复登录超时",
        issue_iid=9,
        is_draft=True,
    )
    assert draft["iid"] == 87
    assert draft["is_draft"] is True
    assert draft["title"].startswith("WIP: ")
    draft_payload = fake_project.mergerequests.create.call_args_list[0][0][0]
    assert draft_payload["title"].startswith("WIP: ")
    assert "Closes #9" in draft_payload["description"]
    assert "WIP MR" in draft_payload["description"]

    live = GitLabMergeRequestService.create_merge_request(
        project_id=10,
        source_branch="feat/issue-9",
        target_branch="dev",
        title="修复登录超时",
        issue_iid=9,
        is_draft=False,
        reviewer_username="alice",
    )
    assert live["iid"] == 88
    assert live["is_draft"] is False
    live_payload = fake_project.mergerequests.create.call_args_list[1][0][0]
    assert live_payload["reviewer_ids"] == [777]
    assert "Closes #9" in live_payload["description"]
    assert live_payload["remove_source_branch"] is True


def test_format_mr_title_wip_prefix():
    """验证 _format_mr_title 在 is_draft=True 时正确添加 WIP: 前缀"""
    svc = GitLabMergeRequestService._format_mr_title
    # 普通标题 -> 加 WIP: 前缀
    assert svc("修复登录超时", True) == "WIP: 修复登录超时"
    # 已有 WIP: 前缀 -> 不重复拼接
    assert svc("WIP: 修复登录超时", True) == "WIP: 修复登录超时"
    # Draft: 前缀 -> 归一化为 WIP:
    assert svc("Draft: 修复登录超时", True) == "WIP: 修复登录超时"
    # 大小写混合
    assert svc("wip: 修复", True) == "wip: 修复"
    assert svc("DRAFT: 修复", True) == "WIP: 修复"
    # 首尾空白清理
    assert svc("  修复登录超时  ", True) == "WIP: 修复登录超时"
    # is_draft=False 时不加前缀
    assert svc("修复登录超时", False) == "修复登录超时"
    assert svc("WIP: 修复", False) == "WIP: 修复"


def test_mr_service_create_or_update_idempotent(monkeypatch):
    existing_mr = MagicMock(iid=99, web_url="https://gitlab.example.com/team/app/-/merge_requests/99", title="旧标题")
    fake_project = MagicMock()
    fake_project.mergerequests.list.return_value = [existing_mr]
    fake_gl = MagicMock()
    fake_gl.projects.get.return_value = fake_project
    monkeypatch.setattr("app.gitlab.merge_requests.GitLabClient.get_client", lambda: fake_gl)

    res = GitLabMergeRequestService.create_or_update_merge_request(
        project_id=10,
        source_branch="9-feat-demo",
        target_branch="dev",
        title="新标题",
        issue_iid=9,
    )
    assert res["iid"] == 99
    assert res["updated"] is True
    existing_mr.save.assert_called_once()
    existing_mr.merge.assert_not_called()
    fake_project.mergerequests.create.assert_not_called()


def test_orchestrator_live_push_without_mr(tmp_path: Path, monkeypatch):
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

    from app.core.config import settings
    monkeypatch.setattr(settings, "GITLAB_PRIVATE_TOKEN", "placeholder_token")
    mr_called = []
    monkeypatch.setattr(
        "app.gitlab.merge_requests.GitLabMergeRequestService.create_or_update_merge_request",
        classmethod(lambda cls, **kwargs: mr_called.append(kwargs)),
    )

    user, _ = User.objects.get_or_create(username="mr_tester")
    task = CodingTask.objects.create(
        user=user,
        title="修复 calc",
        project_id=88,
        project_name="team/demo",
        base_branch="dev",
        task_markdown="# 修复\n## 3. 测试运行与验证路径\n```bash\npytest -q\n```\n",
        status=TaskStatus.QUEUED,
        gitlab_issue_iid=19,
        evaluation_result={"clone_url": str(remote_bare)},
    )

    class _MockLLM:
        def __init__(self):
            self.i = 0

        def invoke(self, msgs, **kwargs):
            self.i += 1
            if self.i == 1:
                return AIMessage(content=json.dumps({"complexity": "simple", "needs_human": False}))
            return AIMessage(content=json.dumps({"passed": True, "report": "PASS"}))

    def _agent_factory(model=None, tools=None, system_prompt=None, backend=None):
        class _A:
            def invoke(self, inp, config=None):
                backend.edit("calc.py", "return a - b", "return a + b")
                return {"messages": [AIMessage(content="ok", usage_metadata={"input_tokens": 20, "output_tokens": 10, "total_tokens": 30})]}

        return _A()

    dispatcher = PipelineDispatcher(max_workers=1)
    dispatcher.submit_task(
        str(task.id),
        async_exec=False,
        runner=DeepAgentsLangGraphRunner(llm=_MockLLM(), agent_factory=_agent_factory),
        worktree_manager=WorktreeManager(base_dir=tmp_path / "wt"),
    )

    task.refresh_from_db()
    assert task.status == TaskStatus.SUCCESS
    assert mr_called == []
    assert task.gitlab_mr_iid is None
    assert task.gitlab_mr_url == ""
    assert len(task.coder_preview.get("commit_sha", "")) == 40

    # 验证远端裸仓确实收到了推送的新分支
    remote_branches = subprocess.run(
        ["git", "-C", str(remote_bare), "branch"], capture_output=True, text=True, check=True
    ).stdout
    assert task.target_branch in remote_branches


def test_mr_service_assigns_project_maintainer_and_passes_labels(monkeypatch):
    """验证 GitLab 12.x 下自动指派仓库管理员 assignee_id 并透传 labels"""
    from types import SimpleNamespace
    from app.gitlab.client import GitLabClient
    from app.gitlab.merge_requests import GitLabMergeRequestService

    created_payload: dict = {}

    class _FakeMRs:
        def create(self, payload):
            created_payload.update(payload)
            return SimpleNamespace(iid=12, web_url="https://gitlab.example.com/p/-/merge_requests/12", title=payload["title"])

    class _FakeMembers:
        def list(self, **kwargs):
            return [
                SimpleNamespace(id=1, username="abpilot-bot", access_level=40),
                SimpleNamespace(id=2, username="maintainer_alice", access_level=40),
                SimpleNamespace(id=8, username="dev_guest", access_level=30),
            ]

    fake_project = SimpleNamespace(mergerequests=_FakeMRs(), members_all=_FakeMembers())
    fake_gl = SimpleNamespace(
        user=SimpleNamespace(username="abpilot-bot"),
        projects=SimpleNamespace(get=lambda pid: fake_project),
        users=SimpleNamespace(list=lambda **kw: []),
    )
    monkeypatch.setattr(GitLabClient, "get_client", classmethod(lambda cls: fake_gl))

    res = GitLabMergeRequestService.create_merge_request(
        project_id=29,
        source_branch="1-feat-vdj",
        target_branch="dev",
        title="feat(vdj): directional",
        reviewer_username="admin",
        labels=["feat", "ai-coder"],
    )
    assert res["iid"] == 12
    assert created_payload["assignee_id"] == 2
    assert created_payload["labels"] == "feat,ai-coder"
