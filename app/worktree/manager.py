"""
manager.py - Bare 缓存池分发与 Git Worktree 物理隔离生命周期管理
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, urlparse, urlunparse

from filelock import FileLock

from app.core.config import BASE_DIR, settings
from app.worktree.security import redact_secrets

logger = logging.getLogger(__name__)

SENSITIVE_PATHSPEC = [
    ":!.env",
    ":!.env.*",
    ":!*.pem",
    ":!*.key",
    ":!id_rsa*",
    ":!id_ed25519*",
    ":!*__pycache__*",
    ":!*.pyc",
    ":!*.pyo",
    ":!*.pytest_cache*",
]


def capture_worktree_diff(worktree_path: Path, *, redact: bool = False) -> tuple[str, list[str]]:
    """
    捕获工作区所有未提交变更（含新建文件），自动排除敏感文件，返回 (diff_patch, changed_files)。
    """
    wt = str(Path(worktree_path))
    subprocess.run(
        ["git", "-C", wt, "add", "-N", "--", ".", *SENSITIVE_PATHSPEC],
        capture_output=True,
        text=True,
        check=True,
    )
    diff_proc = subprocess.run(
        ["git", "-C", wt, "diff", "HEAD", "--", ".", *SENSITIVE_PATHSPEC],
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
    )
    names_proc = subprocess.run(
        ["git", "-C", wt, "diff", "--name-only", "HEAD", "--", ".", *SENSITIVE_PATHSPEC],
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
    )
    changed_files = [line.strip() for line in names_proc.stdout.splitlines() if line.strip()]
    diff_out = redact_secrets(diff_proc.stdout) if redact else diff_proc.stdout
    return diff_out, changed_files


def build_authenticated_clone_url(http_url: str) -> str:
    """
    使用 oauth2:{GITLAB_PRIVATE_TOKEN}@ 拼装内网 HTTP(S) 拉取地址。
    本地路径或 file:// 地址原样返回；严禁将返回值直接写入日志或异常堆栈。
    """
    if not http_url:
        raise ValueError("clone_url 不能为空")

    parsed = urlparse(http_url)
    if parsed.scheme not in ("http", "https"):
        return http_url

    token = (getattr(settings, "GITLAB_PRIVATE_TOKEN", "") or "").strip()
    if not token or "placeholder" in token:
        return http_url

    hostname = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    safe_token = quote(token, safe="")
    netloc = f"oauth2:{safe_token}@{hostname}{port}"
    return urlunparse(parsed._replace(netloc=netloc))


class WorktreeError(Exception):
    """Worktree 创建、同步或清理失败异常（错误信息已脱敏）"""


class WorktreeManager:
    """管理 .worktrees/repos/project_{id}.git 与 .worktrees/tasks/task_{id}/"""

    def __init__(self, base_dir: Path | str | None = None):
        if base_dir is not None:
            self.base_dir = Path(base_dir)
        else:
            cfg_dir = Path(settings.WORKTREE_BASE_DIR)
            self.base_dir = cfg_dir if cfg_dir.is_absolute() else (BASE_DIR / cfg_dir)

        self.repos_dir = self.base_dir / "repos"
        self.tasks_dir = self.base_dir / "tasks"
        self.repos_dir.mkdir(parents=True, exist_ok=True)
        self.tasks_dir.mkdir(parents=True, exist_ok=True)

    _thread_locks_guard = threading.Lock()
    _thread_locks: dict[int, threading.Lock] = {}
    _sub_worktree_lock = threading.Lock()

    @classmethod
    def _get_thread_lock(cls, project_id: int) -> threading.Lock:
        with cls._thread_locks_guard:
            if project_id not in cls._thread_locks:
                cls._thread_locks[project_id] = threading.Lock()
            return cls._thread_locks[project_id]

    @contextmanager
    def _project_lock(self, project_id: int):
        lock_path = self.repos_dir / f"project_{project_id}.lock"
        thread_lock = self._get_thread_lock(project_id)
        with thread_lock:
            with FileLock(str(lock_path), timeout=120):
                yield

    def _run_git(self, args: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
        cmd = ["git"] + args
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            errors="replace",
        )
        if check and proc.returncode != 0:
            err_msg = redact_secrets(proc.stderr.strip() or proc.stdout.strip() or "git command failed")
            safe_args = redact_secrets(" ".join(args))
            raise WorktreeError(f"git {safe_args} 失败 (code={proc.returncode}): {err_msg}")
        return proc

    def get_bare_repo_path(self, project_id: int) -> Path:
        return self.repos_dir / f"project_{project_id}.git"

    def ensure_bare_repo(self, project_id: int, clone_url: str) -> Path:
        """
        确保 project_{id}.git Bare 缓存池存在且与远端同步。
        使用 fcntl.flock 项目级互斥锁防止并发 fetch 冲突，并清理残留锁文件。
        """
        bare_path = self.get_bare_repo_path(project_id)
        auth_url = build_authenticated_clone_url(clone_url)

        with self._project_lock(project_id):
            if not (bare_path / "HEAD").exists():
                if bare_path.exists():
                    shutil.rmtree(bare_path, ignore_errors=True)
                self._run_git(["clone", "--bare", auth_url, str(bare_path)])
                self._run_git(["-C", str(bare_path), "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"])
            else:
                # 更新 origin URL 以应对 token 轮换，并清理可能残留的锁文件
                self._run_git(["-C", str(bare_path), "remote", "set-url", "origin", auth_url])
                for lock_name in ("index.lock", "FETCH_HEAD.lock", "packed-refs.lock"):
                    stale_lock = bare_path / lock_name
                    if stale_lock.exists():
                        stale_lock.unlink(missing_ok=True)
                self._run_git(["-C", str(bare_path), "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"])

            self._run_git(["-C", str(bare_path), "fetch", "origin", "--prune"])

        return bare_path

    def create_worktree(
        self,
        task_id: str,
        project_id: int,
        clone_url: str,
        base_branch: str,
        branch_name: str,
    ) -> Path:
        """
        基于 origin/{base_branch} 创建任务独占隔离 Worktree，并配置局部机器人提交者信息。
        """
        bare_path = self.ensure_bare_repo(project_id, clone_url)
        worktree_path = self.tasks_dir / f"task_{task_id}"

        with self._project_lock(project_id):
            # 幂等清理同 task_id 残留目录与元数据
            if worktree_path.exists():
                self._run_git(["-C", str(bare_path), "worktree", "remove", "--force", str(worktree_path)], check=False)
                if worktree_path.exists():
                    shutil.rmtree(worktree_path, ignore_errors=True)

            self._run_git(["-C", str(bare_path), "worktree", "prune"], check=False)
            self._run_git(["-C", str(bare_path), "branch", "-D", branch_name], check=False)

            start_point = f"origin/{base_branch}"
            self._run_git([
                "-C",
                str(bare_path),
                "worktree",
                "add",
                "-b",
                branch_name,
                str(worktree_path),
                start_point,
            ])

        # 在 worktree 局部配置机器人提交身份
        self._run_git(["-C", str(worktree_path), "config", "user.name", settings.GIT_BOT_AUTHOR_NAME])
        self._run_git(["-C", str(worktree_path), "config", "user.email", settings.GIT_BOT_AUTHOR_EMAIL])

        return worktree_path

    def get_diff(self, worktree_path: Path) -> tuple[str, list[str]]:
        """
        捕获工作区所有未提交变更（含新建文件），自动排除敏感文件，返回 (diff_patch, changed_files)。
        """
        try:
            return capture_worktree_diff(worktree_path, redact=False)
        except subprocess.CalledProcessError as exc:
            err_msg = redact_secrets((exc.stderr or exc.stdout or "git diff failed").strip())
            raise WorktreeError(f"git diff 失败 (code={exc.returncode}): {err_msg}") from exc

    def commit_local(self, worktree_path: Path, message: str) -> str:
        """校验 diff 非空后在隔离 worktree 内执行本地提交，返回 commit SHA"""
        wt = Path(worktree_path)
        diff_patch, changed_files = self.get_diff(wt)
        if not changed_files and not diff_patch.strip():
            raise WorktreeError("工作区没有任何可提交的代码变更")

        self._run_git(["-C", str(wt), "add", "-A", "--", ".", *SENSITIVE_PATHSPEC])
        self._run_git(["-C", str(wt), "commit", "-m", message])
        sha_proc = self._run_git(["-C", str(wt), "rev-parse", "HEAD"])
        return sha_proc.stdout.strip()

    def push_branch(self, worktree_path: Path, branch_name: str) -> None:
        """将已本地提交的分支推送到 origin"""
        wt = Path(worktree_path)
        self._run_git(["-C", str(wt), "push", "-u", "origin", branch_name])

    def check_merge_conflicts(self, worktree_path: Path, base_branch: str) -> tuple[bool, list[str]]:
        """使用 git merge-tree 预演与目标基准分支的合入冲突（不修改工作区）"""
        wt = Path(worktree_path)
        target_ref = f"origin/{base_branch}"
        ref_check = self._run_git(["-C", str(wt), "rev-parse", "--verify", target_ref], check=False)
        if ref_check.returncode != 0:
            target_ref = base_branch
        proc = self._run_git(["-C", str(wt), "merge-tree", "--write-tree", target_ref, "HEAD"], check=False)
        if proc.returncode == 0:
            return False, []
        conflict_files = [
            line.split("CONFLICT", 1)[-1].strip()
            for line in (proc.stdout + "\n" + proc.stderr).splitlines()
            if "CONFLICT" in line
        ]
        return True, conflict_files or ["存在合并冲突，请人工解决"]

    def cleanup_worktree(self, worktree_path: Path, project_id: int, branch_name: str | None = None) -> None:
        """
        标准四步清理：worktree remove --force -> worktree prune -> branch -D -> 校验残留。
        """
        bare_path = self.get_bare_repo_path(project_id)
        wt = Path(worktree_path)
        if not bare_path.exists():
            if wt.exists():
                shutil.rmtree(wt, ignore_errors=True)
            return

        with self._project_lock(project_id):
            if wt.exists():
                self._run_git(["-C", str(bare_path), "worktree", "remove", "--force", str(wt)], check=False)
                if wt.exists():
                    shutil.rmtree(wt, ignore_errors=True)

            self._run_git(["-C", str(bare_path), "worktree", "prune"], check=False)

            if branch_name:
                self._run_git(["-C", str(bare_path), "branch", "-D", branch_name], check=False)

            list_proc = self._run_git(["-C", str(bare_path), "worktree", "list"], check=False)
            if str(wt.resolve()) in list_proc.stdout:
                logger.warning(f"Worktree {wt} 在清理后仍出现在 worktree list 中")

    def create_sub_worktree(
        self,
        parent_worktree_path: Path,
        sub_id: str,
        branch_prefix: str = "sub",
    ) -> tuple[Path, str]:
        """基于当前任务 Worktree 的 HEAD 创建并隔离一个子 Worktree（用于并行军团 Worker）"""
        parent_wt = Path(parent_worktree_path).resolve()
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "-", str(sub_id or "worker")).strip("-") or "worker"
        sub_wt = parent_wt.parent / f"{parent_wt.name}__{safe_id}"
        sub_branch = f"{branch_prefix}/{parent_wt.name}-{safe_id}-{uuid.uuid4().hex[:6]}"

        with self._sub_worktree_lock:
            if sub_wt.exists():
                self._cleanup_sub_worktree_unlocked(parent_wt, sub_wt, None)

            self._run_git(["-C", str(parent_wt), "worktree", "add", "-b", sub_branch, str(sub_wt), "HEAD"])
        return sub_wt, sub_branch

    def merge_sub_worktree_branch(
        self,
        parent_worktree_path: Path,
        sub_branch: str,
        commit_message: str,
    ) -> tuple[bool, list[str]]:
        """
        将子 Worktree 分支以 --no-ff 合入主任务 Worktree。
        若发生冲突，保留冲突标记以便后续单兵节点自动修复，并返回冲突文件列表。
        """
        parent_wt = Path(parent_worktree_path).resolve()
        proc = self._run_git(
            ["-C", str(parent_wt), "merge", "--no-ff", "-m", commit_message, sub_branch],
            check=False,
        )
        if proc.returncode == 0:
            return True, []

        conflict_proc = self._run_git(
            ["-C", str(parent_wt), "diff", "--name-only", "--diff-filter=U"],
            check=False,
        )
        conflict_files = [line.strip() for line in conflict_proc.stdout.splitlines() if line.strip()]
        if not conflict_files:
            err_detail = redact_secrets((proc.stderr or proc.stdout or "").strip())
            conflict_files = [err_detail or f"合并子分支 {sub_branch} 失败"]
        return False, conflict_files

    def _cleanup_sub_worktree_unlocked(
        self,
        parent_wt: Path,
        sub_wt: Path,
        sub_branch: str | None = None,
    ) -> None:
        if sub_wt.exists():
            if parent_wt.exists():
                self._run_git(["-C", str(parent_wt), "worktree", "remove", "--force", str(sub_wt)], check=False)
            if sub_wt.exists():
                shutil.rmtree(sub_wt, ignore_errors=True)
        if parent_wt.exists():
            self._run_git(["-C", str(parent_wt), "worktree", "prune"], check=False)
            if sub_branch:
                self._run_git(["-C", str(parent_wt), "branch", "-D", sub_branch], check=False)

    def cleanup_sub_worktree(
        self,
        parent_worktree_path: Path,
        sub_worktree_path: Path,
        sub_branch: str | None = None,
    ) -> None:
        """安全清理并行子 Worktree 与临时子分支"""
        parent_wt = Path(parent_worktree_path).resolve()
        sub_wt = Path(sub_worktree_path)
        with self._sub_worktree_lock:
            self._cleanup_sub_worktree_unlocked(parent_wt, sub_wt, sub_branch)
