"""
security.py - Worktree 沙箱安全边界、环境变量脱敏与受控命令执行
"""
from __future__ import annotations

import logging
import os
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from app.core.config import BASE_DIR, settings

logger = logging.getLogger(__name__)


class SandboxViolationError(Exception):
    """当智能体试图越界访问路径、敏感文件或执行高危命令时抛出"""


@dataclass
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    truncated: bool = False


# 仅允许透传给沙箱子进程的安全环境变量白名单（不透传宿主机 HOME，防 ~/.ssh 等泄露）
_SAFE_ENV_KEYS = {
    "PATH",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TMPDIR",
    "TEMP",
    "TMP",
    "VIRTUAL_ENV",
    "UV_PROJECT_ENVIRONMENT",
    "CONDA_EXE",
    "CONDA_PREFIX",
    "CONDA_DEFAULT_ENV",
    "CONDA_PYTHON_EXE",
    "MAMBA_ROOT_PREFIX",
    "PYENV_ROOT",
    "POETRY_HOME",
    "PYTHONPATH",
    "UV_CACHE_DIR",
    "CARGO_HOME",
    "RUSTUP_HOME",
    "GOPATH",
    "GOMODCACHE",
    "NODE_ENV",
    "NVM_DIR",
    "NPM_CONFIG_CACHE",
    "JAVA_HOME",
    "MAVEN_HOME",
    "DOCKER_HOST",
    "PYTHONDONTWRITEBYTECODE",
}

# 绝对禁止透传的敏感环境变量键名（即使通过 extra_env 传入也剔除）
_FORBIDDEN_ENV_KEYS = {
    "GITLAB_PRIVATE_TOKEN",
    "LLM_API_KEY",
    "DJANGO_SECRET_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_ACCESS_KEY_ID",
    "DATABASE_URL",
}

# 统一忽略目录与敏感文件规则（单一数据源）
IGNORED_DIRS = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache", ".mypy_cache"}
_SENSITIVE_FILENAMES = {".env", ".env.local", ".env.production", ".env.development"}
_SENSITIVE_EXTENSIONS = {".pem", ".key", ".p12", ".pfx"}

# 高危命令拦截规则（全局单一数据源，供 Sandbox 与 ClaudeCodeRunner 共享）
_DANGEROUS_CMD_PATTERNS = [
    (re.compile(r"\bgit\s+push\b", re.IGNORECASE), "禁止在沙箱内执行 git push"),
    (re.compile(r"\bgit\s+commit\b", re.IGNORECASE), "禁止在沙箱内执行 git commit"),
    (re.compile(r"\bgit\s+reset\s+--hard\b", re.IGNORECASE), "禁止在沙箱内执行 git reset --hard"),
    (re.compile(r"\bgit\s+remote\b", re.IGNORECASE), "禁止在沙箱内修改或查看 git remote"),
    (re.compile(r"\bsudo\b", re.IGNORECASE), "禁止在沙箱内使用 sudo"),
    (re.compile(r"(?:^|[;&|]\s*)cd\s+(?:\.\.|/)", re.IGNORECASE), "禁止使用 cd 跳出工作区"),
    (re.compile(r"(?:^|\s)\.\./", re.IGNORECASE), "禁止在命令中使用 ../ 路径穿越"),
    (re.compile(r"\brm\s+-[^\s]*r[^\s]*\s+(?:/|\.\.|~)", re.IGNORECASE), "禁止高危递归删除操作"),
    (re.compile(r"\brm\s+-[^\s]*f[^\s]*\s+/(?:\s|$|\*)", re.IGNORECASE), "禁止根目录强制删除"),
    (re.compile(r"\b(?:mkfs|fdisk|dd\s+if=|shutdown|reboot)\b", re.IGNORECASE), "禁止系统级破坏命令"),
    (re.compile(r"(?:^|\s|/)\.git(?:/|\s|$)", re.IGNORECASE), "禁止在命令中直接访问 .git 元数据目录"),
    (re.compile(r"\b(?:cat|head|tail|less|more|sed|awk|grep|python3?)\b[^\n]*\.env(?:\.\w+)?\b", re.IGNORECASE), "禁止通过命令读取 .env 敏感文件"),
]


def find_dangerous_command_reason(cmd: str) -> str | None:
    """匹配共享高危命令规则，命中时返回拦截原因，否则返回 None"""
    for pattern, reason in _DANGEROUS_CMD_PATTERNS:
        if pattern.search(cmd or ""):
            return reason
    return None

# 日志脱敏正则
_SECRET_PATTERNS = [
    (re.compile(r"(https?://[^:\s/]+:)([^@\s/]+)(@)", re.IGNORECASE), r"\1***\3"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), r"\1***"),
    (re.compile(r"\b(glpat-[A-Za-z0-9\-_]{6,})\b"), "***"),
    (re.compile(r"\b(sk-[A-Za-z0-9\-_]{10,})\b"), "***"),
]


def redact_secrets(text: str) -> str:
    """对日志、命令输出与异常信息中的敏感凭据进行脱敏"""
    if not text:
        return text
    cleaned = text
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)

    for secret_val in (
        getattr(settings, "GITLAB_PRIVATE_TOKEN", ""),
        getattr(settings, "LLM_API_KEY", ""),
        getattr(settings, "DJANGO_SECRET_KEY", ""),
    ):
        if secret_val and len(secret_val) > 6 and "placeholder" not in secret_val and "change-me" not in secret_val:
            cleaned = cleaned.replace(secret_val, "***")
    return cleaned


def _is_sensitive_filename(name: str) -> bool:
    """判断文件名本身是否属于密钥、证书或环境变量文件"""
    lower = name.lower()
    if lower in _SENSITIVE_FILENAMES or lower.startswith(".env."):
        return True
    if lower.startswith("id_rsa") or lower.startswith("id_ed25519"):
        return True
    return any(lower.endswith(ext) for ext in _SENSITIVE_EXTENSIONS)


def is_hidden_or_sensitive_name(name: str) -> bool:
    """统一判断目录/文件名是否属于忽略或敏感受保护对象"""
    return name.lower() in IGNORED_DIRS or _is_sensitive_filename(name)


def _is_sensitive_path(rel_parts: tuple[str, ...], filename: str) -> bool:
    """检查路径是否指向 .git 内部或敏感密钥/环境文件"""
    return ".git" in rel_parts or _is_sensitive_filename(filename)


def resolve_safe_path(worktree_root: Path, rel_path: str) -> Path:
    """
    将相对路径安全解析为 worktree_root 内的绝对路径。
    拒绝空路径、绝对路径、.. 路径穿越（含符号链接逃逸）、.git/ 内部文件及敏感密钥文件。
    """
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise SandboxViolationError("路径不能为空")

    raw_path = Path(rel_path.strip())
    if raw_path.is_absolute():
        raise SandboxViolationError(f"禁止使用绝对路径: {rel_path}")

    root_resolved = Path(worktree_root).resolve()
    target = (root_resolved / raw_path).resolve()

    if not target.is_relative_to(root_resolved):
        raise SandboxViolationError(f"路径越界逃逸沙箱: {rel_path}")

    rel_to_root = target.relative_to(root_resolved)
    if _is_sensitive_path(rel_to_root.parts, target.name):
        raise SandboxViolationError(f"禁止访问受保护或敏感路径: {rel_path}")

    return target


def scrub_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    """构造仅含安全白名单变量的沙箱环境变量字典，彻底剔除密钥"""
    clean: dict[str, str] = {}
    for key in _SAFE_ENV_KEYS:
        if key in os.environ and key not in _FORBIDDEN_ENV_KEYS:
            clean[key] = os.environ[key]

    # 隔离 HOME 到临时目录，避免泄露宿主机 ~/.ssh / ~/.gitconfig
    import tempfile
    clean.setdefault("HOME", tempfile.gettempdir())

    # 避免短时间内连续两轮测试因相同秒级 mtime 与文件大小命中陈旧 .pyc 缓存
    clean.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    if clean.get("VIRTUAL_ENV") and "UV_PROJECT_ENVIRONMENT" not in clean:
        clean["UV_PROJECT_ENVIRONMENT"] = clean["VIRTUAL_ENV"]

    if extra_env:
        for k, v in extra_env.items():
            if k not in _FORBIDDEN_ENV_KEYS:
                clean[k] = str(v)
    return clean


_REDIRECT_TARGET_RE = re.compile(
    r"(?:^|[\s;|&])(?:[0-9]*>>?|&>>?)\s*([^\s;|&]+)"
    r"|\btee\s+(?:-[ai]+\s+)*([^\s;|&]+)"
    r"|\b(?:cp|mv|install)\b[^\n;|&]*?\s+([^\s;|&]+)(?=\s*(?:$|[;|&]))",
    re.IGNORECASE,
)


def _is_outside_write_target(
    target: str,
    root_resolved: Path | None,
    allow_tmp: bool = False,
) -> bool:
    clean = target.strip().strip("'\"")
    if not clean or clean.startswith("&") or clean == "/dev/null":
        return False
    if clean.startswith("~") or ".." in Path(clean).parts:
        return True
    if clean.startswith("/") or re.match(r"^[A-Za-z]:[/\\]", clean):
        if allow_tmp and (clean == "/tmp" or clean.startswith("/tmp/")):
            try:
                tmp_root = Path("/tmp").resolve()
                resolved_target = Path(clean).resolve()
                if resolved_target != tmp_root and resolved_target.is_relative_to(tmp_root):
                    return False
            except OSError:
                return True
        if root_resolved is None:
            return True
        try:
            return not Path(clean).resolve().is_relative_to(root_resolved)
        except OSError:
            return True
    return False


def validate_command_policy(
    cmd: str,
    worktree_root: Path | None = None,
    allow_tmp: bool = False,
) -> None:
    """校验沙箱命令策略，拦截高危越界操作与工作区外写入"""
    if not isinstance(cmd, str) or not cmd.strip():
        raise SandboxViolationError("执行命令不能为空")

    danger_reason = find_dangerous_command_reason(cmd)
    if danger_reason:
        raise SandboxViolationError(f"命令被沙箱安全策略拦截: {danger_reason}")

    root_resolved = Path(worktree_root).resolve() if worktree_root is not None else None
    base_dir_str = str(BASE_DIR.resolve())
    if base_dir_str in cmd:
        if root_resolved is None or not root_resolved.is_relative_to(BASE_DIR.resolve()):
            raise SandboxViolationError("禁止在沙箱命令中引用或写入宿主机主仓目录")
        for token in re.findall(r"[^\s'\"=;|&]+", cmd):
            if base_dir_str in token:
                try:
                    if not Path(token).resolve().is_relative_to(root_resolved):
                        raise SandboxViolationError("禁止在沙箱命令中越界访问主仓目录")
                except OSError as exc:
                    raise SandboxViolationError("禁止在沙箱命令中越界访问主仓目录") from exc

    for match in _REDIRECT_TARGET_RE.finditer(cmd):
        target = next((g for g in match.groups() if g), "")
        if _is_outside_write_target(target, root_resolved, allow_tmp=allow_tmp):
            raise SandboxViolationError(f"禁止向沙箱工作区外路径写入文件: {target}")


def _truncate_output(text: str, head_chars: int = 2000, tail_chars: int = 4000) -> tuple[str, bool]:
    """截断超长输出，保留头部与尾部关键诊断信息"""
    limit = head_chars + tail_chars
    if len(text) <= limit:
        return text, False
    omitted = len(text) - limit
    truncated_text = f"{text[:head_chars]}\n\n... [已截断 {omitted} 字符] ...\n\n{text[-tail_chars:]}"
    return truncated_text, True


def run_sandboxed_command(
    worktree_root: Path,
    cmd: str,
    timeout: int | None = None,
    backend: str = "local",
    extra_env: dict[str, str] | None = None,
    idle_timeout: int | None = None,
    allow_tmp: bool = False,
) -> CommandResult:
    """
    在隔离的 worktree_root 目录内执行受控命令。
    预留 backend="bwrap" / "docker" 分支接口，默认 "local" 保证零依赖跨平台可用。
    """
    root_resolved = Path(worktree_root).resolve()
    validate_command_policy(cmd, worktree_root=root_resolved, allow_tmp=allow_tmp)
    if not root_resolved.is_dir():
        raise SandboxViolationError(f"沙箱工作目录不存在: {root_resolved}")

    if backend in ("bwrap", "docker"):
        raise NotImplementedError(f"沙箱后端 '{backend}' 为预留扩展接口，当前请使用 'local'")
    if backend != "local":
        raise ValueError(f"未知沙箱后端: {backend}")

    effective_timeout = timeout if timeout is not None else settings.TEST_TIMEOUT_SECONDS
    effective_idle_timeout = (
        idle_timeout
        if idle_timeout is not None
        else min(int(effective_timeout), 300)
    )
    env = scrub_env(extra_env)

    if os.name == "nt":
        popen_cmd = ["cmd", "/c", cmd]
        popen_kwargs: dict = {
            "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        }
    else:
        bash_bin = "/bin/bash" if Path("/bin/bash").exists() else "sh"
        popen_cmd = [bash_bin, "-c", cmd]
        popen_kwargs = {"start_new_session": True}

    proc = subprocess.Popen(
        popen_cmd,
        cwd=str(root_resolved),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        **popen_kwargs,
    )

    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    io_lock = threading.Lock()
    start_at = time.monotonic()
    last_output_at = [start_at]
    last_heartbeat_at = [start_at]

    def _drain(stream, sink: list[str]) -> None:
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                with io_lock:
                    sink.append(chunk)
                    last_output_at[0] = time.monotonic()
        except Exception:
            pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, stdout_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks), daemon=True)
    t_out.start()
    t_err.start()

    timed_out = False
    idle_timed_out = False
    while proc.poll() is None:
        now = time.monotonic()
        if (now - start_at) >= effective_timeout:
            timed_out = True
            break
        with io_lock:
            silent_sec = now - last_output_at[0]
        if silent_sec >= effective_idle_timeout:
            timed_out = True
            idle_timed_out = True
            break
        if silent_sec >= 60 and (now - last_heartbeat_at[0]) >= 60:
            last_heartbeat_at[0] = now
            logger.info(f"[Sandbox] 命令已连续 {int(silent_sec)}s 无新输出，持续监控中: {cmd[:100]}")
        time.sleep(0.2)

    if timed_out:
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    check=False,
                )
            else:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            proc.kill()
        try:
            proc.wait(timeout=2)
        except Exception:
            pass
        exit_code = 124
    else:
        exit_code = proc.returncode

    t_out.join(timeout=1.0)
    t_err.join(timeout=1.0)
    raw_stdout = "".join(stdout_chunks)
    raw_stderr = "".join(stderr_chunks)

    stdout_redacted = redact_secrets(raw_stdout or "")
    stderr_redacted = redact_secrets(raw_stderr or "")
    if timed_out:
        if idle_timed_out:
            timeout_hint = (
                f"[IDLE TIMEOUT] 命令连续 {int(effective_idle_timeout)}s 无任何输出"
                "（疑似死锁、等待交互输入或扫描百 GB 大目录卡死），已自动中止。"
            )
        else:
            timeout_hint = (
                f"[TIMEOUT] 命令执行超过 {effective_timeout}s 已自动中止，"
                "请结合已输出日志排查是否出现死锁、等待交互输入或资源耗尽。"
            )
        stderr_redacted = f"{timeout_hint}\n{stderr_redacted}".strip()
    stdout_final, out_trunc = _truncate_output(stdout_redacted)
    stderr_final, err_trunc = _truncate_output(stderr_redacted)

    return CommandResult(
        exit_code=exit_code,
        stdout=stdout_final,
        stderr=stderr_final,
        timed_out=timed_out,
        truncated=out_trunc or err_trunc,
    )
