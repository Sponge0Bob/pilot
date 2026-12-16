import os
from pathlib import Path

import pytest

from app.worktree.security import (
    SandboxViolationError,
    redact_secrets,
    resolve_safe_path,
    run_sandboxed_command,
    scrub_env,
    validate_command_policy,
)


def test_resolve_safe_path_valid(tmp_path: Path):
    sub = tmp_path / "src"
    sub.mkdir()
    target = resolve_safe_path(tmp_path, "src/app.py")
    assert target == (tmp_path / "src" / "app.py").resolve()


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        "/etc/passwd",
        "../outside.txt",
        "src/../../outside.txt",
        ".git/config",
        ".git/HEAD",
        ".env",
        ".env.production",
        "certs/server.pem",
        "keys/id_rsa",
        "keys/id_rsa.pub",
        "secret.key",
    ],
)
def test_resolve_safe_path_blocks_traversal_and_sensitive(tmp_path: Path, bad_path: str):
    with pytest.raises(SandboxViolationError):
        resolve_safe_path(tmp_path, bad_path)


def test_resolve_safe_path_blocks_symlink_escape(tmp_path: Path):
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    secret_file = outside_dir / "secret.txt"
    secret_file.write_text("secret")

    worktree = tmp_path / "wt"
    worktree.mkdir()
    escape_link = worktree / "escape.txt"
    escape_link.symlink_to(secret_file)

    with pytest.raises(SandboxViolationError):
        resolve_safe_path(worktree, "escape.txt")


def test_scrub_env_strips_secrets(monkeypatch):
    monkeypatch.setenv("GITLAB_PRIVATE_TOKEN", "glpat-super-secret-123")
    monkeypatch.setenv("LLM_API_KEY", "sk-super-secret-456")
    monkeypatch.setenv("DJANGO_SECRET_KEY", "django-secret-789")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("DOCKER_HOST", "unix:///run/user/1237/docker.sock")

    cleaned = scrub_env({"PYTHONPATH": "/app", "LLM_API_KEY": "sneaky"})
    assert "GITLAB_PRIVATE_TOKEN" not in cleaned
    assert "LLM_API_KEY" not in cleaned
    assert "DJANGO_SECRET_KEY" not in cleaned
    assert cleaned["PATH"] == "/usr/bin:/bin"
    assert cleaned["PYTHONPATH"] == "/app"
    assert cleaned["DOCKER_HOST"] == "unix:///run/user/1237/docker.sock"


@pytest.mark.parametrize(
    "bad_cmd",
    [
        "",
        "git push origin dev",
        "git remote -v",
        "cd .. && ls",
        "ls; cd /etc",
        "rm -rf /",
        "rm -rf ..",
        "cat .env",
        "cat .git/config",
    ],
)
def test_validate_command_policy_blocks_dangerous(bad_cmd: str):
    with pytest.raises(SandboxViolationError):
        validate_command_policy(bad_cmd)


def test_run_sandboxed_command_success_and_redaction(tmp_path: Path):
    res = run_sandboxed_command(
        tmp_path,
        "echo 'hello glpat-abcdef123456 https://oauth2:secretpass@gitlab.local/repo.git'",
    )
    assert res.exit_code == 0
    assert not res.timed_out
    assert "glpat-abcdef123456" not in res.stdout
    assert "secretpass" not in res.stdout
    assert "***" in res.stdout


def test_run_sandboxed_command_timeout_kills_process(tmp_path: Path):
    res = run_sandboxed_command(tmp_path, "sleep 5", timeout=1)
    assert res.timed_out is True
    assert res.exit_code == 124


def test_run_sandboxed_command_idle_timeout_kills_silent_hang(tmp_path: Path):
    res = run_sandboxed_command(tmp_path, "sleep 10", timeout=30, idle_timeout=1)
    assert res.timed_out is True
    assert res.exit_code == 124
    assert "IDLE TIMEOUT" in res.stderr


def test_run_sandboxed_command_truncates_long_output(tmp_path: Path):
    res = run_sandboxed_command(tmp_path, "python3 -c \"print('A' * 8000)\"")
    assert res.exit_code == 0
    assert res.truncated is True
    assert "已截断" in res.stdout


def test_redact_secrets_patterns():
    raw = "Error cloning https://oauth2:tok12345@gitlab.com/a/b.git with Bearer mytoken999"
    redacted = redact_secrets(raw)
    assert "tok12345" not in redacted
    assert "mytoken999" not in redacted


def test_validate_command_policy_blocks_outside_writes_and_base_dir(tmp_path: Path):
    from app.core.config import BASE_DIR
    from app.worktree.security import validate_command_policy

    base_target = str(BASE_DIR.resolve() / "tests" / "evil.py")
    for bad_cmd in (
        f"cat > {base_target}",
        "echo hi > /tmp/outside_evil.txt",
        "echo hi | tee /etc/evil.conf",
        "echo hi >> ../escape.txt",
        "cp foo.py /tmp/bar.py",
    ):
        with pytest.raises(SandboxViolationError):
            validate_command_policy(bad_cmd, worktree_root=tmp_path)

    # 合法命令应正常放行
    validate_command_policy("uv run pytest -q 2>&1", worktree_root=tmp_path)
    validate_command_policy("echo ok > /dev/null", worktree_root=tmp_path)
    validate_command_policy("echo ok > local_report.txt", worktree_root=tmp_path)
    validate_command_policy("which uv", worktree_root=tmp_path)
