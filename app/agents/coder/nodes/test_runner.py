"""
test_runner.py - 沙箱真实测试执行与无环境降级静态编译走查节点
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from app.agents.coder.state import CoderGraphState
from app.worktree.security import run_sandboxed_command

_CHAPTER_3_RE = re.compile(
    r"##+\s*(?:3[\.、\s]*|三[\.、\s]*)?.*?(?:测试|验证).*?\n(.*?)(?=\n##+\s|\Z)",
    re.DOTALL | re.IGNORECASE,
)
_CODE_BLOCK_RE = re.compile(r"```(?:bash|sh|shell|zsh)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)
_INLINE_CMD_RE = re.compile(
    r"`((?:uv\s+run\s+[^\s`]+|conda\s+run\s+[^\s`]+|mamba\s+run\s+[^\s`]+|poetry\s+run\s+[^\s`]+|pytest|python3?\s+-m\s+[^\s`]+|cargo\s+test|npm\s+test|pnpm\s+test|go\s+test|make\s+test|python3?\s+[^\s`]+)[^`]*)`"
)

_MISSING_ENV_HINTS = (
    "command not found",
    "未找到命令",
    "executable file not found",
)


def extract_test_commands(task_markdown: str, worktree_path: Path) -> list[str]:
    """优先从 Task.md 第 3 章提取声明的测试命令，其次自动探测仓库测试框架"""
    commands: list[str] = []
    sec_match = _CHAPTER_3_RE.search(task_markdown or "")
    search_scope = sec_match.group(1) if sec_match else (task_markdown or "")

    for block in _CODE_BLOCK_RE.findall(search_scope):
        for line in block.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("$ "):
                stripped = stripped[2:].strip()
            commands.append(stripped)

    if not commands:
        for inline in _INLINE_CMD_RE.findall(search_scope):
            cmd = inline.strip()
            if cmd and cmd not in commands:
                commands.append(cmd)

    if commands:
        return commands

    # 自动探测仓库测试框架
    if (worktree_path / "Cargo.toml").exists():
        return ["cargo test"]
    if (worktree_path / "go.mod").exists():
        return ["go test ./..."]
    if (worktree_path / "package.json").exists():
        return ["npm test"]
    if (worktree_path / "tests").is_dir() or (worktree_path / "pytest.ini").exists() or list(worktree_path.glob("test_*.py")):
        return ["pytest -q"]
    if list(worktree_path.rglob("*.py")):
        return ["python3 -m compileall -q ."]
    return []


def _probe_fallback_runner(worktree_path: Path, failed_cmd: str) -> str | None:
    """当声明的命令因环境路径差异缺失时，探测宿主机可用的替代运行器 (conda/uv/python3 -m)"""
    import os
    import shutil

    stripped = failed_cmd.strip()
    conda_prefix = os.environ.get("CONDA_PREFIX", "").strip()
    if conda_prefix and Path(conda_prefix, "bin", "python").exists():
        if stripped.startswith("pytest"):
            return f"{conda_prefix}/bin/python -m {stripped}"
        if stripped.startswith("python "):
            return f"{conda_prefix}/bin/{stripped}"

    if shutil.which("uv") and not stripped.startswith("uv "):
        if stripped.startswith(("pytest", "python ", "python3 ")):
            return f"uv run {stripped}"

    if stripped.startswith("pytest") and shutil.which("python3"):
        return f"python3 -m {stripped}"

    return None


def _is_missing_runtime(exit_code: int, output: str) -> bool:
    if exit_code == 127:
        return True
    lower = output.lower()
    return any(hint in lower for hint in _MISSING_ENV_HINTS)


def _run_static_fallback(worktree_path: Path) -> tuple[bool, str]:
    py_files = list(worktree_path.rglob("*.py"))
    if py_files:
        res = run_sandboxed_command(worktree_path, "python3 -m compileall -q .")
        combined = f"{res.stdout}\n{res.stderr}".strip()
        return res.exit_code == 0, f"[静态编译降级校验: python3 -m compileall]\nexit_code={res.exit_code}\n{combined}"
    return True, "[静态降级校验] 未检测到目标运行时且无 Python 源码，已标记为 Draft 人工走查。"


def test_runner_node(
    state: CoderGraphState,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    wt_path = Path(state["worktree_path"])
    logs = list(state.get("logs") or [])
    declared = [str(c).strip() for c in (state.get("declared_test_commands") or []) if str(c).strip()]
    base_commands = extract_test_commands(state.get("task_markdown", ""), wt_path)
    commands: list[str] = []
    for cmd in (*base_commands, *declared):
        if cmd and cmd not in commands:
            commands.append(cmd)

    if not commands:
        ok, static_out = _run_static_fallback(wt_path)
        msg = f"[TestRunner] 未探测到可执行测试命令，降级静态检查: passed={ok} (is_draft_mr=True)"
        logs.append(msg)
        if log_cb:
            log_cb(msg)
        return {
            "test_passed": ok,
            "test_output": static_out,
            "env_issue": False,
            "is_draft_mr": True,
            "logs": logs,
        }

    all_outputs: list[str] = []
    migrated_once = False
    for cmd in commands:
        res = run_sandboxed_command(wt_path, cmd)
        combined = f"$ {cmd}\nexit_code={res.exit_code}\n{res.stdout}\n{res.stderr}".strip()

        if (
            res.exit_code != 0
            and not migrated_once
            and "pytest" in cmd.lower()
            and "no such table:" in combined.lower()
            and (wt_path / "manage.py").exists()
        ):
            migrated_once = True
            mig_cmd = "uv run python manage.py migrate --noinput" if cmd.strip().startswith("uv ") else "python3 manage.py migrate --noinput"
            mig_res = run_sandboxed_command(wt_path, mig_cmd)
            if mig_res.exit_code == 0:
                res = run_sandboxed_command(wt_path, cmd)
                combined = f"$ {mig_cmd} (自动初始化测试库)\n$ {cmd}\nexit_code={res.exit_code}\n{res.stdout}\n{res.stderr}".strip()

        all_outputs.append(combined)

        if res.exit_code != 0:
            if _is_missing_runtime(res.exit_code, combined):
                # 首次遇到环境/版本问题时，先交由 AI 自主探测其他工具链 (uv/conda/nvm/rustup/go 等) 尝试自愈
                if not state.get("env_probe_attempted", False):
                    msg = f"[TestRunner] 运行环境/版本受阻 ({cmd})，交由 AI 自主探测替代环境与工具链"
                    logs.append(msg)
                    if log_cb:
                        log_cb(msg)
                    return {
                        "test_passed": False,
                        "test_output": "\n\n".join(all_outputs),
                        "env_issue": True,
                        "env_probe_attempted": True,
                        "is_draft_mr": False,
                        "logs": logs,
                    }

                alt_cmd = _probe_fallback_runner(wt_path, cmd)
                if alt_cmd:
                    alt_res = run_sandboxed_command(wt_path, alt_cmd)
                    alt_combined = f"$ {alt_cmd} (环境自动回退探测)\nexit_code={alt_res.exit_code}\n{alt_res.stdout}\n{alt_res.stderr}".strip()
                    all_outputs.append(alt_combined)
                    if alt_res.exit_code == 0:
                        continue

                ok, static_out = _run_static_fallback(wt_path)
                full_out = "\n\n".join(all_outputs + [static_out])
                msg = f"[TestRunner] 经 AI 自主探测后仍缺目标运行环境 ({cmd})，降级静态编译: passed={ok} (is_draft_mr=True)"
                logs.append(msg)
                if log_cb:
                    log_cb(msg)
                return {
                    "test_passed": ok,
                    "test_output": full_out,
                    "env_issue": False,
                    "is_draft_mr": True,
                    "logs": logs,
                }

            msg = f"[TestRunner] 测试失败 (exit_code={res.exit_code}): {cmd}"
            logs.append(msg)
            if log_cb:
                log_cb(msg)
            return {
                "test_passed": False,
                "test_output": "\n\n".join(all_outputs),
                "env_issue": False,
                "is_draft_mr": False,
                "logs": logs,
            }

    msg = f"[TestRunner] 全部 {len(commands)} 项沙箱测试通过 (exit_code=0)"
    logs.append(msg)
    if log_cb:
        log_cb(msg)
    return {
        "test_passed": True,
        "test_output": "\n\n".join(all_outputs),
        "env_issue": False,
        "is_draft_mr": False,
        "logs": logs,
    }
