import subprocess
from pathlib import Path

import pytest

from app.worktree.manager import WorktreeError, WorktreeManager, build_authenticated_clone_url


def _init_remote_bare_repo(tmp_path: Path) -> Path:
    """创建一个带有 dev 分支和初始提交的真实本地 Git 裸仓，模拟内网 GitLab 远端"""
    remote_bare = tmp_path / "remote_origin.git"
    subprocess.run(["git", "init", "--bare", str(remote_bare)], check=True, capture_output=True)

    seed_dir = tmp_path / "seed"
    subprocess.run(["git", "clone", str(remote_bare), str(seed_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(seed_dir), "config", "user.name", "Seed"], check=True)
    subprocess.run(["git", "-C", str(seed_dir), "config", "user.email", "seed@example.com"], check=True)
    subprocess.run(["git", "-C", str(seed_dir), "checkout", "-b", "dev"], check=True, capture_output=True)
    (seed_dir / "README.md").write_text("# Demo Repo\n", encoding="utf-8")
    (seed_dir / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(seed_dir), "add", "."], check=True)
    subprocess.run(["git", "-C", str(seed_dir), "commit", "-m", "init dev"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(seed_dir), "push", "-u", "origin", "dev"], check=True, capture_output=True)
    return remote_bare


def test_build_authenticated_clone_url(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "GITLAB_PRIVATE_TOKEN", "glpat-test-token-123")
    url = build_authenticated_clone_url("https://gitlab.example.com/team/repo.git")
    assert url == "https://oauth2:glpat-test-token-123@gitlab.example.com/team/repo.git"

    # 本地路径不改写
    assert build_authenticated_clone_url("/tmp/repo.git") == "/tmp/repo.git"


def test_worktree_lifecycle_full_flow(tmp_path: Path):
    remote_bare = _init_remote_bare_repo(tmp_path)
    wt_base = tmp_path / "worktrees"
    manager = WorktreeManager(base_dir=wt_base)

    # 1. 创建 worktree (自动初始化 bare 缓存池并拉取 dev)
    wt_path = manager.create_worktree(
        task_id="t001",
        project_id=42,
        clone_url=str(remote_bare),
        base_branch="dev",
        branch_name="feat/issue-1-demo",
    )

    assert wt_path == wt_base / "tasks" / "task_t001"
    assert (wt_base / "repos" / "project_42.git" / "HEAD").exists()
    assert (wt_path / "calc.py").exists()

    # 2. 修改已有文件 + 新增文件 + 放入敏感文件 (.env) 验证 diff 自动排除
    (wt_path / "calc.py").write_text("def add(a, b):\n    return a + b + 0\n", encoding="utf-8")
    (wt_path / "helper.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    (wt_path / ".env").write_text("SECRET=123\n", encoding="utf-8")

    diff_patch, changed_files = manager.get_diff(wt_path)
    assert "calc.py" in changed_files
    assert "helper.py" in changed_files
    assert ".env" not in changed_files
    assert "SECRET=123" not in diff_patch
    assert "def greet" in diff_patch

    # 3. 本地提交
    sha = manager.commit_local(wt_path, "feat: add helper and update calc")
    assert len(sha) == 40

    # 4. 幂等重建同 task_id 不会报错
    wt_path_2 = manager.create_worktree(
        task_id="t001",
        project_id=42,
        clone_url=str(remote_bare),
        base_branch="dev",
        branch_name="feat/issue-1-demo",
    )
    assert wt_path_2.exists()

    # 5. 标准四步清理
    manager.cleanup_worktree(wt_path_2, project_id=42, branch_name="feat/issue-1-demo")
    assert not wt_path_2.exists()

    bare_path = manager.get_bare_repo_path(42)
    branches = subprocess.run(
        ["git", "-C", str(bare_path), "branch"], capture_output=True, text=True, check=True
    ).stdout
    assert "feat/issue-1-demo" not in branches


def test_commit_local_rejects_empty_diff(tmp_path: Path):
    remote_bare = _init_remote_bare_repo(tmp_path)
    manager = WorktreeManager(base_dir=tmp_path / "wt")
    wt_path = manager.create_worktree(
        task_id="t002",
        project_id=99,
        clone_url=str(remote_bare),
        base_branch="dev",
        branch_name="feat/empty",
    )
    with pytest.raises(WorktreeError, match="没有任何可提交"):
        manager.commit_local(wt_path, "chore: empty")
