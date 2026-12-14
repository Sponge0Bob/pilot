"""
context_loader.py - 加载工作区目录树与基础上下文
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Callable

from app.agents.coder.state import CoderGraphState
from app.worktree.security import IGNORED_DIRS, is_hidden_or_sensitive_name


def _scan_tree(root: Path, max_entries: int = 80) -> str:
    lines: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        rel_dir = Path(dirpath).relative_to(root)
        depth = 0 if str(rel_dir) == "." else len(rel_dir.parts)
        if depth > 3:
            dirnames[:] = []
            continue
        for fname in sorted(filenames):
            if is_hidden_or_sensitive_name(fname):
                continue
            rel_file = fname if str(rel_dir) == "." else (rel_dir / fname).as_posix()
            lines.append(rel_file)
            if len(lines) >= max_entries:
                lines.append("... (更多文件已省略)")
                return "\n".join(lines)
    return "\n".join(lines) if lines else "(空仓库)"


def context_loader_node(
    state: CoderGraphState,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    wt = Path(state["worktree_path"])
    tree = _scan_tree(wt)
    msg = f"[ContextLoader] 已扫描隔离工作区 {wt.name}，共索引 {len(tree.splitlines())} 个条目"
    if log_cb:
        log_cb(msg)
    logs = list(state.get("logs") or [])
    logs.append(msg)
    return {
        "repo_context": tree,
        "start_time": state.get("start_time") or time.time(),
        "max_duration_seconds": state.get("max_duration_seconds") or 3600,
        "loop_count": state.get("loop_count") or 0,
        "stagnant_rounds": state.get("stagnant_rounds") or 0,
        "logs": logs,
    }
