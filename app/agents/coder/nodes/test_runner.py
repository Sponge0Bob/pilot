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
    r"^##+\s+(?:[34][\.、\s]*|[三四][\.、\s]*)?[^\n]*(?:测试|验证|验收)[^\n]*\n(.*?)(?=\n##(?!#)\s|\Z)",
    re.DOTALL | re.MULTILINE | re.IGNORECASE,
)
_CODE_BLOCK_RE = re.compile(r"```(?:bash|sh|shell|zsh)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)
_INLINE_CMD_RE = re.compile(
    r"`((?:uv\s+run\s+[^\s`]+|conda\s+run\s+[^\s`]+|mamba\s+run\s+[^\s`]+|poetry\s+run\s+[^\s`]+|docker\s+run\s+[^\s`]+|pytest|python3?\s+-m\s+[^\s`]+|cargo\s+test|npm\s+test|pnpm\s+test|go\s+test|make\s+test|python3?\s+[^\s`]+)[^`]*)`"
)

_COMPILED_NON_PY_EXTS = (".rs", ".go", ".c", ".cc", ".cpp", ".h", ".hpp", ".java", ".kt")
_JS_TS_EXTS = (".ts", ".tsx", ".js", ".jsx")


def _has_non_python_source_changes(changed_files: list[str], worktree_path: Path | None = None) -> bool:
    files = [str(f).lower() for f in (changed_files or [])]
    if any(f.endswith(_COMPILED_NON_PY_EXTS) for f in files):
        return True
    if any(f.endswith(_JS_TS_EXTS) for f in files):
        has_pkg = worktree_path is not None and (worktree_path / "package.json").exists()
        has_py = any(f.endswith(".py") for f in files)
        return has_pkg or not has_py
    return False


def _is_python_only_commands(commands: list[str]) -> bool:
    if not commands:
        return True
    py_prefixes = (
        "python",
        "python3",
        "pytest",
        "uv run pytest",
        "uv run python",
        "conda run ",
        "poetry run ",
    )
    for c in commands:
        low = c.strip().lower()
        if not any(low.startswith(p) for p in py_prefixes):
            return False
        if low.startswith(("conda run ", "poetry run ")) and "pytest" not in low and "python" not in low:
            return False
    return True

_MISSING_ENV_HINTS = (
    "command not found",
    "未找到命令",
    "executable file not found",
)


def extract_test_commands(task_markdown: str, worktree_path: Path) -> list[str]:
    """优先从 Task.md 第 3/4 章提取声明的测试命令，其次自动探测仓库测试框架"""
    commands: list[str] = []
    sec_scopes = [m.group(1) for m in _CHAPTER_3_RE.finditer(task_markdown or "")]
    search_scope = "\n".join(sec_scopes) if sec_scopes else (task_markdown or "")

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
            if cmd and cmd not in commands and not any(cmd in existing for existing in commands):
                commands.append(cmd)

    if commands:
        return commands

    # 自动探测仓库测试框架
    if (worktree_path / "Cargo.toml").exists():
        return ["cargo test"]
    nested_cargo = sorted(worktree_path.glob("*/Cargo.toml")) + sorted(worktree_path.glob("crates/*/Cargo.toml"))
    if nested_cargo:
        rel_manifest = nested_cargo[0].relative_to(worktree_path).as_posix()
        return [f"cargo test --manifest-path {rel_manifest}"]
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


def _sanitize_declared_commands(commands: list[str]) -> list[str]:
    """过滤试图用 || true / ; true 掩盖失败退出码的声明命令"""
    cleaned: list[str] = []
    for raw in commands:
        cmd = str(raw).strip()
        if not cmd:
            continue
        if re.search(r"(?:\|\||;)\s*(?:true|:)\b|\|\|\s*exit\s+0\b", cmd):
            continue
        if cmd not in cleaned:
            cleaned.append(cmd)
    return cleaned


def test_runner_node(
    state: CoderGraphState,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    wt_path = Path(state["worktree_path"])
    logs = list(state.get("logs") or [])
    declared = _sanitize_declared_commands(state.get("declared_test_commands") or [])
    base_commands = extract_test_commands(state.get("task_markdown", ""), wt_path)
    commands: list[str] = []
    for cmd in (*base_commands, *declared):
        if cmd and cmd not in commands:
            commands.append(cmd)

    changed_files = state.get("changed_files") or []
    if _has_non_python_source_changes(changed_files, wt_path) and _is_python_only_commands(commands):
        mismatch_msg = (
            "[TestRunner] 检测到修改了非 Python 源码（如 .rs/.go/.ts），"
            f"但待执行命令仅包含 Python 检查 ({commands})，拒绝跨语言误判放行！"
        )
        logs.append(mismatch_msg)
        if log_cb:
            log_cb(mismatch_msg)
        return {
            "test_passed": False,
            "test_output": mismatch_msg,
            "env_issue": False,
            "is_draft_mr": False,
            "logs": logs,
        }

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
