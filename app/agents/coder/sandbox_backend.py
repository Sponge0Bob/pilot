"""
sandbox_backend.py - 对接 deepagents SandboxBackendProtocol 的 Worktree 沙箱后端适配器
所有文件与命令操作均强制经过 resolve_safe_path 与 run_sandboxed_command 边界校验。
"""
from __future__ import annotations

import asyncio
import fnmatch
import os
import re
from pathlib import Path

from deepagents.backends.protocol import (
    DeleteResult,
    EditResult,
    ExecuteResponse,
    FileData,
    FileDownloadResponse,
    FileInfo,
    FileUploadResponse,
    GlobResult,
    GrepMatch,
    GrepResult,
    LsResult,
    ReadResult,
    SandboxBackendProtocol,
    WriteResult,
)

from app.worktree.security import (
    SandboxViolationError,
    is_hidden_or_sensitive_name,
    resolve_safe_path,
    run_sandboxed_command,
)


_ALWAYS_HOST_PREFIXES = (
    "/etc/",
    "/usr/",
    "/proc/",
    "/sys/",
    "/dev/",
    "/root/",
    "/home/",
)

_REPO_AMBIGUOUS_PREFIXES = (
    "/tmp/",
    "/bin/",
    "/lib/",
    "/var/",
    "/opt/",
)

_HOST_SYSTEM_PREFIXES = _ALWAYS_HOST_PREFIXES + _REPO_AMBIGUOUS_PREFIXES


_WIN_ABS_RE = re.compile(r"^[A-Za-z]:[/\\]|^\\\\")


def _is_host_absolute_path(p: str) -> bool:
    return p.startswith(_HOST_SYSTEM_PREFIXES) or bool(_WIN_ABS_RE.match(p))


def _normalize_dir_path(path: str | None) -> str:
    if path is None or path.strip() in ("", "/"):
        return "."
    p = path.strip()
    if p.startswith("/") and not _is_host_absolute_path(p):
        return p.lstrip("/") or "."
    return p


def _normalize_file_path(path: str) -> str:
    p = path.strip() if isinstance(path, str) else ""
    if p.startswith("/") and not _is_host_absolute_path(p):
        return p.lstrip("/")
    return p


class WorktreeSandboxBackend(SandboxBackendProtocol):
    """将 deepagents 的所有文件读写、检索与命令执行严格锁定在 worktree_root 内"""

    def __init__(self, worktree_root: Path | str):
        self.worktree_root = Path(worktree_root).resolve()

    @property
    def id(self) -> str:
        return f"worktree:{self.worktree_root.name}"

    def _is_repo_relative_slash_path(self, p: str) -> bool:
        """deepagents 会把工作区相对路径规范化为 /xxx，若工作区存在同名顶层目录（如 tmp/、lib/、bin/）则视为工作区路径"""
        if not p.startswith(_REPO_AMBIGUOUS_PREFIXES):
            return False
        top_dir = p.lstrip("/").split("/", 1)[0]
        return bool(top_dir) and (self.worktree_root / top_dir).is_dir()

    def _norm_dir(self, path: str | None) -> str:
        if path is not None and isinstance(path, str):
            p = path.strip()
            if self._is_repo_relative_slash_path(p):
                return p.lstrip("/") or "."
        return _normalize_dir_path(path)

    def _norm_file(self, path: str) -> str:
        if isinstance(path, str):
            p = path.strip()
            if self._is_repo_relative_slash_path(p):
                return p.lstrip("/")
        return _normalize_file_path(path)

    def _rel_str(self, target: Path) -> str:
        rel = target.relative_to(self.worktree_root)
        return "." if str(rel) == "." else rel.as_posix()

    def ls(self, path: str = ".") -> LsResult:
        try:
            target = resolve_safe_path(self.worktree_root, self._norm_dir(path))
            if not target.exists():
                return LsResult(error=f"目录不存在: {path}")
            if not target.is_dir():
                return LsResult(error=f"不是目录: {path}")

            entries: list[FileInfo] = []
            for child in sorted(target.iterdir(), key=lambda p: p.name):
                if is_hidden_or_sensitive_name(child.name):
                    continue
                is_dir = child.is_dir()
                info: FileInfo = {
                    "path": self._rel_str(child),
                    "is_dir": is_dir,
                }
                if not is_dir:
                    try:
                        info["size"] = child.stat().st_size
                    except OSError:
                        pass
                entries.append(info)
            return LsResult(entries=entries)
        except SandboxViolationError as exc:
            return LsResult(error=f"沙箱安全拦截: {exc}")
        except Exception as exc:
            return LsResult(error=str(exc))

    def ls_info(self, path: str = ".") -> LsResult:
        return self.ls(path)

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        try:
            target = resolve_safe_path(self.worktree_root, self._norm_file(file_path))
            if not target.exists():
                return ReadResult(error=f"文件不存在: {file_path}")
            if not target.is_file():
                return ReadResult(error=f"不是文件: {file_path}")

            start = max(0, offset)
            max_lines = max(1, limit)
            end_target = start + max_lines
            selected_lines: list[str] = []
            total = 0
            with target.open("r", encoding="utf-8", errors="replace") as fh:
                for idx, raw_line in enumerate(fh):
                    total = idx + 1
                    if start <= idx < end_target:
                        selected_lines.append(raw_line.rstrip("\r\n"))
            end = min(total, end_target)
            selected = "\n".join(selected_lines)
            next_offset = end if end < total else None
            return ReadResult(
                file_data=FileData(content=selected, encoding="utf-8"),
                total_lines=total,
                start_line=start + 1 if total > 0 else 0,
                end_line=end,
                next_offset=next_offset,
            )
        except SandboxViolationError as exc:
            return ReadResult(error=f"沙箱安全拦截: {exc}")
        except Exception as exc:
            return ReadResult(error=str(exc))

    def write(self, file_path: str, content: str) -> WriteResult:
        try:
            target = resolve_safe_path(self.worktree_root, self._norm_file(file_path))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return WriteResult(path=self._rel_str(target))
        except SandboxViolationError as exc:
            return WriteResult(error=f"沙箱安全拦截: {exc}")
        except Exception as exc:
            return WriteResult(error=str(exc))

    def edit(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
    ) -> EditResult:
        try:
            target = resolve_safe_path(self.worktree_root, self._norm_file(file_path))
            if not target.is_file():
                return EditResult(error=f"文件不存在: {file_path}")

            text = target.read_text(encoding="utf-8")
            count = text.count(old_string)
            if count == 0:
                return EditResult(error=f"未找到待替换文本: {old_string[:80]}")
            if count > 1 and not replace_all:
                return EditResult(error=f"匹配到 {count} 处文本，请提供更精确上下文或设置 replace_all=True")

            updated = text.replace(old_string, new_string) if replace_all else text.replace(old_string, new_string, 1)
            target.write_text(updated, encoding="utf-8")
            return EditResult(path=self._rel_str(target), occurrences=count if replace_all else 1)
        except SandboxViolationError as exc:
            return EditResult(error=f"沙箱安全拦截: {exc}")
        except Exception as exc:
            return EditResult(error=str(exc))

    def delete(self, file_path: str) -> DeleteResult:
        try:
            target = resolve_safe_path(self.worktree_root, self._norm_file(file_path))
            if not target.exists():
                return DeleteResult(error=f"文件不存在: {file_path}")
            if target.is_dir():
                return DeleteResult(error=f"禁止直接删除目录: {file_path}")
            target.unlink()
            return DeleteResult(path=self._rel_str(target))
        except SandboxViolationError as exc:
            return DeleteResult(error=f"沙箱安全拦截: {exc}")
        except Exception as exc:
            return DeleteResult(error=str(exc))

    def _iter_safe_files(self, base_dir: Path):
        for root, dirs, files in os.walk(base_dir):
            dirs[:] = sorted(d for d in dirs if not is_hidden_or_sensitive_name(d))
            for fname in sorted(files):
                if is_hidden_or_sensitive_name(fname):
                    continue
                fpath = Path(root) / fname
                try:
                    resolved = fpath.resolve()
                    if resolved.is_relative_to(self.worktree_root):
                        yield resolved
                except OSError:
                    continue

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        try:
            base = resolve_safe_path(self.worktree_root, _normalize_dir_path(path))
            if not base.is_dir():
                return GlobResult(error=f"搜索路径不是目录: {path}")

            matches: list[FileInfo] = []
            for fpath in self._iter_safe_files(base):
                rel = fpath.relative_to(base).as_posix()
                if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(fpath.name, pattern):
                    matches.append({"path": self._rel_str(fpath), "is_dir": False})
                    if len(matches) >= 500:
                        return GlobResult(matches=matches, truncated=True, truncation_reason="budget")
            return GlobResult(matches=matches)
        except SandboxViolationError as exc:
            return GlobResult(error=f"沙箱安全拦截: {exc}")
        except Exception as exc:
            return GlobResult(error=str(exc))

    def glob_info(self, pattern: str, path: str | None = None) -> GlobResult:
        return self.glob(pattern, path=path)

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        max_count: int | None = None,
    ) -> GrepResult:
        try:
            base = resolve_safe_path(self.worktree_root, _normalize_dir_path(path))
            regex = re.compile(pattern)
            limit = max_count or 200
            matches: list[GrepMatch] = []

            files = [base] if base.is_file() else list(self._iter_safe_files(base))
            for fpath in files:
                rel_str = self._rel_str(fpath)
                if glob and not (fnmatch.fnmatch(rel_str, glob) or fnmatch.fnmatch(fpath.name, glob)):
                    continue
                try:
                    content = fpath.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for line_no, line in enumerate(content.splitlines(), start=1):
                    if regex.search(line):
                        matches.append({"path": rel_str, "line": line_no, "text": line[:400]})
                        if len(matches) >= limit:
                            return GrepResult(matches=matches, truncated=True)
            return GrepResult(matches=matches)
        except re.error as exc:
            return GrepResult(error=f"无效正则表达式: {exc}")
        except SandboxViolationError as exc:
            return GrepResult(error=f"沙箱安全拦截: {exc}")
        except Exception as exc:
            return GrepResult(error=str(exc))

    def grep_raw(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        max_count: int | None = None,
    ) -> GrepResult:
        return self.grep(pattern, path=path, glob=glob, max_count=max_count)

    def execute(self, command: str, timeout: int | None = None) -> ExecuteResponse:
        try:
            # 允许命令在系统 /tmp/（如 /tmp/abpilot_eval_*）创建、读写和清理临时脚本与评测输出，
            # 同时保持 worktree_root 之外其他宿主机路径及文件工具的严格沙箱隔离。
            res = run_sandboxed_command(self.worktree_root, command, timeout=timeout, allow_tmp=True)
            combined = res.stdout
            if res.stderr:
                combined = f"{combined}\n[stderr]\n{res.stderr}".strip() if combined else f"[stderr]\n{res.stderr}"
            if res.timed_out:
                combined = f"{combined}\n[TIMEOUT] 命令执行超时被强制终止".strip()
            return ExecuteResponse(
                output=combined,
                exit_code=res.exit_code,
                truncated=res.truncated,
            )
        except SandboxViolationError as exc:
            return ExecuteResponse(output=f"沙箱安全拦截: {exc}", exit_code=126, truncated=False)
        except Exception as exc:
            return ExecuteResponse(output=f"命令执行异常: {exc}", exit_code=1, truncated=False)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        results: list[FileUploadResponse] = []
        for fpath, data in files:
            try:
                target = resolve_safe_path(self.worktree_root, fpath)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                results.append(FileUploadResponse(path=self._rel_str(target)))
            except Exception as exc:
                results.append(FileUploadResponse(path=fpath, error="permission_denied" if isinstance(exc, SandboxViolationError) else "invalid_path"))
        return results

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        results: list[FileDownloadResponse] = []
        for fpath in paths:
            try:
                target = resolve_safe_path(self.worktree_root, fpath)
                if not target.is_file():
                    results.append(FileDownloadResponse(path=fpath, error="file_not_found"))
                else:
                    results.append(FileDownloadResponse(path=self._rel_str(target), content=target.read_bytes()))
            except Exception:
                results.append(FileDownloadResponse(path=fpath, error="permission_denied"))
        return results

    # Async wrappers required by SandboxBackendProtocol
    async def als(self, path: str = ".") -> LsResult:
        return await asyncio.to_thread(self.ls, path)

    async def aread(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return await asyncio.to_thread(self.read, file_path, offset, limit)

    async def awrite(self, file_path: str, content: str) -> WriteResult:
        return await asyncio.to_thread(self.write, file_path, content)

    async def aedit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        return await asyncio.to_thread(self.edit, file_path, old_string, new_string, replace_all)

    async def adelete(self, file_path: str) -> DeleteResult:
        return await asyncio.to_thread(self.delete, file_path)

    async def aglob(self, pattern: str, path: str | None = None) -> GlobResult:
        return await asyncio.to_thread(self.glob, pattern, path)

    async def agrep(self, pattern: str, path: str | None = None, glob: str | None = None, max_count: int | None = None) -> GrepResult:
        return await asyncio.to_thread(self.grep, pattern, path, glob, max_count)

    async def aexecute(self, command: str, timeout: int | None = None) -> ExecuteResponse:
        return await asyncio.to_thread(self.execute, command, timeout)

    async def aupload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return await asyncio.to_thread(self.upload_files, files)

    async def adownload_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return await asyncio.to_thread(self.download_files, paths)
