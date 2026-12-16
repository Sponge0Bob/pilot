"""
snapshot.py - 基于 Worktree 差异补丁的断点续跑快照存取与清理

复用 app/worktree/manager.py 已有的 capture_worktree_diff(..., redact=True)
提取非空 git diff 文本，落盘到 WORKTREE_BASE_DIR/snapshots 目录；
恢复时在目标 Worktree 先执行 git apply --check 预检再正式应用，
保证人工补充 human_guidance 后「重试编码」能延续上次中断前的改动。
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

from app.core.config import BASE_DIR, settings
from app.worktree.manager import capture_worktree_diff

logger = logging.getLogger(__name__)

SNAPSHOT_DIR_NAME = "snapshots"


def snapshots_dir() -> Path:
    """返回 WORKTREE_BASE_DIR/snapshots 快照根目录（惰性创建）"""
    cfg_dir = Path(settings.WORKTREE_BASE_DIR)
    base_dir = cfg_dir if cfg_dir.is_absolute() else (BASE_DIR / cfg_dir)
    snap_dir = base_dir / SNAPSHOT_DIR_NAME
    snap_dir.mkdir(parents=True, exist_ok=True)
    return snap_dir


def _safe_task_key(task_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", str(task_id or "").strip()).strip("-") or "default"


def _patch_path(task_id: str) -> Path:
    return snapshots_dir() / f"task_{_safe_task_key(task_id)}.patch"


def _meta_path(task_id: str) -> Path:
    return snapshots_dir() / f"task_{_safe_task_key(task_id)}.meta.json"


def _normalize_verified_tools(verified_tools_memory: Sequence[str] | None) -> list[str]:
    """清洗并去重已验证工具链命令列表，保持原始顺序"""
    seen: set[str] = set()
    result: list[str] = []
    for item in verified_tools_memory or ():
        cmd = str(item or "").strip()
        if cmd and cmd not in seen:
            seen.add(cmd)
            result.append(cmd)
    return result


def save_snapshot(
    task_id: str,
    worktree_path: Path | str,
    compacted_memory: str = "",
    verified_tools_memory: Sequence[str] = (),
) -> bool:
    """捕获 worktree 当前全部未提交变更（已脱敏、排除敏感文件）、工作记忆摘要与已验证工具账本，非空时落盘"""
    tid = _safe_task_key(task_id)
    clean_memory = str(compacted_memory or "").strip()
    clean_tools = _normalize_verified_tools(verified_tools_memory)
    try:
        diff_patch, changed_files = capture_worktree_diff(Path(worktree_path), redact=True)
    except Exception as exc:
        logger.warning(f"[Snapshot] 任务 {tid} 捕获 Worktree diff 失败: {exc}")
        diff_patch, changed_files = "", []

    has_diff = bool(diff_patch.strip() and changed_files)
    if not has_diff and not clean_memory and not clean_tools:
        clear_snapshot(task_id)
        return False

    try:
        if has_diff:
            _patch_path(task_id).write_text(diff_patch, encoding="utf-8")
        else:
            _patch_path(task_id).unlink(missing_ok=True)
        _meta_path(task_id).write_text(
            json.dumps(
                {
                    "task_id": tid,
                    "changed_files": changed_files,
                    "compacted_memory": clean_memory,
                    "verified_tools_memory": clean_tools,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        extras: list[str] = []
        if clean_memory:
            extras.append("含跨轮记忆")
        if clean_tools:
            extras.append(f"含 {len(clean_tools)} 条已验证工具")
        extra_str = f", {', '.join(extras)}" if extras else ""
        logger.info(
            f"[Snapshot] 任务 {tid} 已保存断点快照 ({len(changed_files)} 个文件{extra_str})"
        )
        return True
    except Exception as exc:
        logger.warning(f"[Snapshot] 任务 {tid} 写入断点快照失败: {exc}")
        return False


def load_snapshot(task_id: str) -> str:
    """读取已保存的补丁快照文本；无快照或读取失败时返回空字符串"""
    patch_file = _patch_path(task_id)
    if not patch_file.exists():
        return ""
    try:
        return patch_file.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning(f"[Snapshot] 读取补丁快照失败: {exc}")
        return ""


def _load_snapshot_meta(task_id: str) -> dict:
    """读取快照元信息 JSON；不存在或解析失败时返回空字典"""
    meta_file = _meta_path(task_id)
    if not meta_file.exists():
        return {}
    try:
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_snapshot_memory(task_id: str) -> str:
    """读取上次中断保存的工作记忆摘要；无记录或读取失败时返回空字符串"""
    data = _load_snapshot_meta(task_id)
    return str(data.get("compacted_memory") or "").strip()


def load_snapshot_tools(task_id: str) -> list[str]:
    """读取上次中断保存的已验证工具链账本；兼容旧快照格式，无字段或读取失败时返回空列表"""
    data = _load_snapshot_meta(task_id)
    raw = data.get("verified_tools_memory")
    if not isinstance(raw, list):
        return []
    return _normalize_verified_tools(raw)


def has_snapshot(task_id: str) -> bool:
    return _patch_path(task_id).exists()


def apply_snapshot(task_id: str, worktree_path: Path | str, *, apply_changes: bool = True) -> tuple[bool, str]:
    """
    在目标 worktree 内恢复补丁快照：先 git apply --check --3way 预检，
    通过后再以 --3way 正式应用（支持补丁中新增的未跟踪文件），返回 (成功与否, 诊断信息)。
    """
    wt = Path(worktree_path)
    patch_text = load_snapshot(task_id)
    if not patch_text.strip():
        return False, "无补丁快照可恢复"

    check = subprocess.run(
        ["git", "-C", str(wt), "apply", "--check", "--3way", "-"],
        input=patch_text,
        capture_output=True,
        text=True,
        errors="replace",
    )
    if check.returncode != 0:
        err = (check.stderr or check.stdout or "").strip()
        return False, f"补丁预检未通过: {err}"

    if not apply_changes:
        return True, "补丁预检通过"

    applied = subprocess.run(
        ["git", "-C", str(wt), "apply", "--3way", "-"],
        input=patch_text,
        capture_output=True,
        text=True,
        errors="replace",
    )
    if applied.returncode != 0:
        err = (applied.stderr or applied.stdout or "").strip()
        return False, f"补丁应用失败: {err}"
    return True, "补丁已应用到 Worktree"


def clear_snapshot(task_id: str) -> None:
    """清理指定任务的补丁快照与元数据（任务成功后调用）"""
    for path in (_patch_path(task_id), _meta_path(task_id)):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass