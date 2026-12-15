"""
env_tools.py - 跨语言宿主机编译/运行时环境、显式指定环境与 Git Worktree 可迁移性探查工具
支持 Python / TypeScript / JS / HTML / Rust / C++ / Go 等多技术栈：
由 AI 架构师读取用户自然语言与仓库清单决定所需校验项，再由本确定性脚本核验宿主机及指定环境真实状态。
"""
import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from langchain_core.tools import tool

from app.core.runtime_env import format_runtime_env_label, normalize_runtime_env

_SHELL_BUILTINS = {
    "cd", "pwd", "echo", "printf", "export", "unset", "set", "source", ".",
    "mkdir", "rmdir", "rm", "cp", "mv", "touch", "cat", "ls", "chmod", "chown",
    "true", "false", "test", "[", "[[", "sleep", "head", "tail", "grep", "awk", "sed",
    "which", "command", "type", "exit", "return", "pushd", "popd",
}

_WRAPPER_COMMANDS = {"env", "sudo", "time", "nohup", "timeout", "xvfb-run", "nice"}

_BUILD_COMMANDS = {
    "cmake", "make", "ninja", "meson", "cargo", "rustc",
    "gcc", "g++", "clang", "clang++", "cc", "c++", "go",
    "npm", "pnpm", "yarn", "bun", "mvn", "gradle", "javac",
}

_DEP_INSTALL_COMMANDS = {"npm", "pnpm", "yarn", "bun"}

_LOCAL_ENV_DIRS = {".venv", "venv", ".env", "env", "node_modules", ".conda", "conda-env"}
_BUILD_ARTIFACT_DIRS = {"build", "target", "dist", "out", "cmake-build-debug", "cmake-build-release"}

_PYTHON_ENV_SCOPED_TOOLS = {
    "python", "python3", "pytest", "pip", "pip3", "uvicorn",
    "gunicorn", "celery", "ruff", "mypy", "flake8", "black", "django-admin",
}

_SCRIPT_OR_SOURCE_EXTS = {
    ".py", ".sh", ".bash", ".zsh", ".js", ".ts", ".jsx", ".tsx",
    ".rs", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".go", ".rb", ".pl",
    ".java", ".kt", ".html", ".htm", ".css", ".json", ".yaml", ".yml", ".toml", ".ini", ".md", ".txt",
}

_HOST_DISCOVERY_TOOLCHAINS = (
    "uv", "python3", "node", "npm", "pnpm", "bun", "tsc",
    "cargo", "rustc", "cmake", "g++", "make", "go", "java", "docker",
)

_SAFE_BIN_RE = re.compile(r"^[A-Za-z0-9_.\-+]+$")
_SAFE_MOD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


def _coerce_str_list(val: Any) -> List[str]:
    """兼容模型传入列表、逗号/换行分隔字符串或空值"""
    if not val:
        return []
    if isinstance(val, str):
        parts = re.split(r"[\n,]+", val)
        return [p.strip().strip("`\"'") for p in parts if p.strip().strip("`\"'")]
    if isinstance(val, (list, tuple, set)):
        items: List[str] = []
        for item in val:
            s = str(item or "").strip().strip("`\"'")
            if s:
                items.append(s)
        return items
    return [str(val).strip()]


def _extra_host_bin_dirs() -> List[Path]:
    """补充常见非默认 PATH 工具链目录（Rust cargo / Node nvm / bun / uv / usr-local）"""
    candidates = [
        Path.home() / ".cargo" / "bin",
        Path.home() / ".bun" / "bin",
        Path.home() / ".local" / "bin",
        Path("/usr/local/bin"),
    ]
    nvm_versions = Path.home() / ".nvm" / "versions" / "node"
    if nvm_versions.is_dir():
        try:
            node_bins = sorted([p / "bin" for p in nvm_versions.iterdir() if (p / "bin").is_dir()], reverse=True)
            candidates.extend(node_bins[:2])
        except Exception:
            pass
    return [p for p in candidates if p.is_dir()]


def _probe_tool_version(resolved_bin: str) -> str:
    """安全探测可执行文件版本（短超时、禁用 shell=True，仅取首行）"""
    base = Path(resolved_bin).name.lower()
    flag = "version" if base == "go" else "--version"
    try:
        proc = subprocess.run(
            [resolved_bin, flag],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        output = (proc.stdout or proc.stderr or "").strip()
        if not output and flag == "--version":
            proc2 = subprocess.run(
                [resolved_bin, "-v"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            output = (proc2.stdout or proc2.stderr or "").strip()
        if output:
            return output.splitlines()[0].strip()[:120]
    except Exception:
        pass
    return ""


def _find_conda_executable() -> Optional[str]:
    """查找宿主机 Conda / Mamba 可执行文件路径"""
    for candidate in ("conda", "mamba"):
        found = shutil.which(candidate)
        if found:
            return found
    common_paths = [
        Path.home() / "miniconda3" / "bin" / "conda",
        Path.home() / "anaconda3" / "bin" / "conda",
        Path.home() / "miniforge3" / "bin" / "conda",
        Path.home() / "mambaforge" / "bin" / "conda",
        Path("/opt/conda/bin/conda"),
        Path("/usr/local/conda/bin/conda"),
    ]
    for p in common_paths:
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def _list_conda_envs() -> Tuple[Optional[str], Dict[str, str]]:
    """枚举宿主机已有 Conda 环境名到路径的映射"""
    conda_bin = _find_conda_executable()
    env_map: Dict[str, str] = {}
    if conda_bin:
        try:
            proc = subprocess.run(
                [conda_bin, "env", "list", "--json"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                data = json.loads(proc.stdout)
                envs = data.get("envs") or []
                for idx, env_dir in enumerate(envs):
                    p = Path(env_dir)
                    if idx == 0 and p.name in ("miniconda3", "anaconda3", "miniforge3", "mambaforge", "conda"):
                        env_map["base"] = str(p)
                    else:
                        env_map[p.name] = str(p)
        except Exception:
            pass

    envs_root = Path.home() / ".conda" / "envs"
    if envs_root.is_dir():
        try:
            for child in envs_root.iterdir():
                if child.is_dir() and child.name not in env_map:
                    env_map[child.name] = str(child)
        except Exception:
            pass
    return conda_bin, env_map


def _resolve_in_bin_dirs(tool_name: str, bin_dirs: List[Path]) -> Optional[str]:
    """在指定目录列表中查找可执行二进制"""
    for bdir in bin_dirs:
        cand = bdir / tool_name
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def _resolve_host_binary(tool_name: str) -> Optional[str]:
    """在宿主机 PATH 及常见工具链目录中解析可执行程序"""
    resolved = shutil.which(tool_name)
    if resolved:
        return resolved
    if tool_name in ("conda", "mamba"):
        conda_bin = _find_conda_executable()
        if conda_bin:
            return conda_bin
    return _resolve_in_bin_dirs(tool_name, _extra_host_bin_dirs())


# 规范化与展示函数已收敛至 app.core.runtime_env（此处保留导出以兼容既有导入路径）


def discover_host_environments() -> Dict[str, Any]:
    """枚举当前服务器宿主机可用的 Conda 环境与多语言基础工具链（供提单下拉与门禁校验共用）"""
    _, env_map = _list_conda_envs()
    conda_envs: List[Dict[str, str]] = []
    for name in sorted(env_map.keys()):
        env_path = Path(env_map[name])
        py_ver = ""
        for py_name in ("python", "python3"):
            py_bin = env_path / "bin" / py_name
            if py_bin.is_file() and os.access(py_bin, os.X_OK):
                py_ver = _probe_tool_version(str(py_bin))
                break
        conda_envs.append({
            "name": name,
            "path": str(env_path),
            "version": py_ver,
        })

    toolchains: List[Dict[str, str]] = []
    for tool_name in _HOST_DISCOVERY_TOOLCHAINS:
        resolved = _resolve_host_binary(tool_name)
        if resolved:
            toolchains.append({
                "name": tool_name,
                "path": resolved,
                "version": _probe_tool_version(resolved),
            })

    return {
        "conda_envs": conda_envs,
        "toolchains": toolchains,
    }


def _resolve_dir_bin_dirs(env_root: Path) -> Tuple[List[Path], Optional[str]]:
    """从环境目录或工程根目录中解析可执行 bin 目录与 Python 解释器（支持 bin/、.venv/bin/、venv/bin/）"""
    candidates = [
        env_root / "bin",
        env_root / ".venv" / "bin",
        env_root / "venv" / "bin",
        env_root,
    ]
    for cand in candidates:
        if not cand.is_dir():
            continue
        py_bin = _resolve_in_bin_dirs("python", [cand]) or _resolve_in_bin_dirs("python3", [cand])
        if py_bin:
            return [cand], py_bin
        try:
            has_exec = any(
                child.is_file() and os.access(child, os.X_OK)
                for child in cand.iterdir()
            )
            if has_exec and cand != env_root:
                return [cand], None
        except Exception:
            pass
    return [], None


def _list_docker_images() -> List[str]:
    """枚举宿主机本地已预置的 Docker 镜像列表"""
    docker_bin = _resolve_host_binary("docker")
    if not docker_bin:
        return []
    try:
        proc = subprocess.run(
            [docker_bin, "images", "--format", "{{.Repository}}:{{.Tag}}"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return []
        images: List[str] = []
        for line in proc.stdout.splitlines():
            img = line.strip()
            if img and "<none>" not in img and img not in images:
                images.append(img)
        return images[:20]
    except Exception:
        return []


def _extract_docker_run_image(commands: List[str]) -> Optional[str]:
    """从 docker run 命令行中提取目标镜像名"""
    value_flags = {
        "-v", "--volume", "-w", "--workdir", "-e", "--env", "--env-file",
        "-p", "--publish", "-u", "--user", "--name", "--entrypoint",
        "--network", "--net", "-m", "--memory", "--cpus", "--platform",
        "--mount", "-l", "--label", "--add-host", "-h", "--hostname",
    }
    for cmd in commands:
        for tokens in _parse_shell_segments(cmd):
            idx = 0
            while idx < len(tokens) and (
                re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[idx]) or tokens[idx] in _WRAPPER_COMMANDS
            ):
                idx += 1
            if idx + 1 >= len(tokens):
                continue
            if Path(tokens[idx]).name.lower() != "docker" or tokens[idx + 1] != "run":
                continue
            sub_idx = idx + 2
            while sub_idx < len(tokens):
                tok = tokens[sub_idx]
                if tok in value_flags and sub_idx + 1 < len(tokens):
                    sub_idx += 2
                elif any(tok.startswith(f"{vf}=") for vf in value_flags if vf.startswith("--")):
                    sub_idx += 1
                elif tok.startswith("-"):
                    sub_idx += 1
                else:
                    return tok.strip("\"'")
    return None


@tool
def list_host_environments(project_dir: Optional[str] = None) -> str:
    """
    动态枚举当前宿主机真实存在的运行环境与多语言工具链（Conda 环境、基础编译器/运行时、以及可选工程目录内的 .venv/venv）。
    在任务书未显式给出完整环境路径、或需要核实宿主机有哪些可用环境时调用此工具，再将匹配到的环境传入 check_runtime_environment(target_env=...) 进行确定性核验。

    参数:
        project_dir: 可选，任务书中提到的宿主机工程或环境根目录绝对路径（如 /home/user/my-project），将顺带探测其下的 .venv / venv / bin。
    """
    discovered = discover_host_environments()
    lines = ["【宿主机可用运行环境与工具链清单】"]

    conda_envs = discovered.get("conda_envs") or []
    if conda_envs:
        lines.append("1. Conda 环境:")
        for item in conda_envs:
            ver = f" ({item['version']})" if item.get("version") else ""
            lines.append(f"  - conda:{item['name']} -> {item['path']}{ver}")
    else:
        lines.append("1. Conda 环境: (宿主机未检测到 Conda 环境)")

    toolchains = discovered.get("toolchains") or []
    if toolchains:
        lines.append("2. 宿主机全局工具链:")
        for item in toolchains:
            ver = f" | {item['version']}" if item.get("version") else ""
            lines.append(f"  - tool:{item['name']} -> {item['path']}{ver}")
    else:
        lines.append("2. 宿主机全局工具链: (未检测到常见工具链)")

    docker_images = _list_docker_images()
    if docker_images:
        lines.append("3. 宿主机本地 Docker 镜像:")
        for img in docker_images:
            lines.append(f"  - docker:{img}")

    if project_dir and str(project_dir).strip():
        expanded = os.path.expanduser(str(project_dir).strip())
        p = Path(expanded)
        if p.is_dir():
            bin_dirs, py_bin = _resolve_dir_bin_dirs(p)
            if bin_dirs:
                ver = _probe_tool_version(py_bin) if py_bin else ""
                ver_note = f" ({ver})" if ver else ""
                lines.append(f"4. 指定目录 `{project_dir}` 探测结果:")
                lines.append(f"  - path:{bin_dirs[0].parent if bin_dirs[0].name == 'bin' else bin_dirs[0]} (python={py_bin or '无'}{ver_note})")
            else:
                lines.append(f"4. 指定目录 `{project_dir}` 探测结果: 未发现 bin/、.venv/bin/ 或 venv/bin/ 可执行环境")
        else:
            lines.append(f"4. 指定目录 `{project_dir}` 探测结果: 目录不存在")

    return "\n".join(lines)


def verify_explicit_runtime_env(runtime_env: Any) -> Tuple[bool, Optional[str], Dict[str, Any]]:
    """
    确定性校验用户显式指定的运行环境是否真实存在且可执行。
    返回: (valid, error_message, resolved_meta)
    """
    norm = normalize_runtime_env(runtime_env)
    mode = norm["mode"]
    val = norm["value"]

    if mode == "auto":
        return True, None, {"mode": "auto", "value": "", "bin_dirs": [], "python_bin": None}

    if not val:
        return False, "已选择指定运行环境，但未填写或选择具体环境名称/路径，请重新选择或更换环境。", {}

    if mode == "conda":
        conda_bin, env_map = _list_conda_envs()
        if val in env_map:
            env_dir = Path(env_map[val])
            bin_dir = env_dir / "bin"
            bin_dirs = [bin_dir] if bin_dir.is_dir() else [env_dir]
            py_bin = _resolve_in_bin_dirs("python", bin_dirs) or _resolve_in_bin_dirs("python3", bin_dirs)
            return True, None, {
                "mode": "conda",
                "value": val,
                "env_dir": str(env_dir),
                "bin_dirs": bin_dirs,
                "python_bin": py_bin,
            }
        avail = ", ".join(sorted(env_map.keys())[:10]) if env_map else "无"
        if not conda_bin and not env_map:
            return False, f"指定的 Conda 环境 `{val}` 不可用：宿主机未检测到 conda/mamba 工具链，请更换其他环境。", {}
        return False, f"指定的 Conda 环境 `{val}` 在宿主机不存在（当前可用: {avail}），请更换正确环境后重提。", {}

    if mode == "path":
        expanded = os.path.expanduser(val) if (val.startswith("~/") or val == "~") else val
        p = Path(expanded)
        if not p.is_absolute():
            return (
                False,
                f"自定义环境路径 [{val}] 必须为宿主机绝对路径（相对路径在 Git Worktree 隔离工作区中不可用），请更换为绝对路径或切换环境。",
                {},
            )
        if not p.exists():
            return False, f"指定的自定义环境路径不存在: [{val}]，请更换为有效环境路径。", {}
        if p.is_dir():
            bin_dirs, py_bin = _resolve_dir_bin_dirs(p)
            if not bin_dirs:
                return (
                    False,
                    f"指定的环境目录 [{val}] 中未找到可用运行环境（bin/、.venv/bin/ 或 venv/bin/），请检查路径或更换环境。",
                    {},
                )
            resolved_env_dir = bin_dirs[0].parent if bin_dirs[0].name == "bin" else bin_dirs[0]
            return True, None, {
                "mode": "path",
                "value": val,
                "env_dir": str(resolved_env_dir),
                "bin_dirs": bin_dirs,
                "python_bin": py_bin,
            }
        if not os.access(p, os.X_OK):
            return False, f"指定的环境可执行文件 [{val}] 缺少执行权限 (+x)，请检查或更换环境。", {}
        py_bin = str(p) if p.name.lower().startswith("python") else None
        return True, None, {
            "mode": "path",
            "value": val,
            "env_dir": str(p.parent),
            "bin_dirs": [p.parent],
            "python_bin": py_bin,
        }

    if mode == "tool":
        resolved = _resolve_host_binary(val)
        if not resolved:
            return False, f"指定的宿主机工具链 `{val}` 未安装或不在可执行路径中，请更换运行环境。", {}
        res_path = Path(resolved)
        return True, None, {
            "mode": "tool",
            "value": val,
            "bin_dirs": [res_path.parent],
            "python_bin": str(res_path) if res_path.name.lower().startswith("python") else None,
        }

    if mode == "docker":
        docker_bin = _resolve_host_binary("docker")
        if not docker_bin:
            return False, f"指定了 Docker 镜像 `{val}`，但宿主机未安装 docker，请更换为本地运行环境。", {}
        try:
            proc = subprocess.run(
                [docker_bin, "image", "inspect", val],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode != 0:
                return False, f"宿主机本地未找到 Docker 镜像 `{val}`，请先拉取镜像或更换运行环境。", {}
            return True, None, {"mode": "docker", "value": val, "bin_dirs": [], "python_bin": None}
        except Exception as e:
            return False, f"Docker 镜像 `{val}` 检查异常: {e}", {}

    return True, None, {"mode": "auto", "value": "", "bin_dirs": [], "python_bin": None}


def _classify_relative_path_risk(
    path_str: str,
    built_prior: bool = False,
    dep_installed_prior: bool = False,
) -> Optional[str]:
    """检测相对路径是否触及 Git Worktree 无法随行的本地未入库环境或预编译产物"""
    normalized = path_str.replace("\\", "/").lstrip("./")
    parts = [p for p in normalized.split("/") if p]
    if not parts:
        return None

    head = parts[0]
    if head == "node_modules" or "node_modules" in parts[:-1]:
        if dep_installed_prior:
            return None
        return (
            f"[WORKTREE_RISK] 相对路径 [{path_str}] 依赖 node_modules，但前置命令未包含 npm/pnpm/yarn/bun install。"
            f"Git Worktree 切换出的干净目录默认不含未追踪的 node_modules，请在【执行运行命令】前置补充安装命令（如 npm ci），或改用全局工具。"
        )

    if head in _LOCAL_ENV_DIRS or any(seg in _LOCAL_ENV_DIRS for seg in parts[:-1]):
        return (
            f"[WORKTREE_RISK] 相对路径 [{path_str}] 指向常见未入库本地虚拟环境/依赖目录（如 .venv/venv/.conda）。"
            f"Git Worktree 隔离分支仅同步纳入 Git 追踪的源码文件，新工作区将不存在该目录！请改用宿主机全局工具、在运行环境选择 Conda/绝对路径，或改用 uv run。"
        )

    if head in _BUILD_ARTIFACT_DIRS or any(seg in _BUILD_ARTIFACT_DIRS for seg in parts[:-1]):
        if not built_prior:
            return (
                f"[WORKTREE_RISK] 相对可执行/产物路径 [{path_str}] 位于构建目录，且前置命令未包含 cmake/make/cargo/g++/npm 等构建步骤。"
                f"Git Worktree 切换出的干净源码目录不包含未追踪构建产物，请在【执行运行命令】中补充编译构建步骤，或改用绝对路径工具。"
            )
    return None


def _check_single_env_path(
    path_str: str,
    built_prior: bool = False,
    dep_installed_prior: bool = False,
) -> Tuple[str, str]:
    """校验环境目录或可执行文件路径（返回 (status_tag, detail_line)）"""
    cleaned = path_str.strip().strip("`\"'")
    if not cleaned:
        return "SKIP", ""

    is_home = cleaned.startswith("~/") or cleaned == "~"
    expanded = os.path.expanduser(cleaned) if is_home else cleaned
    p = Path(expanded)

    if not p.is_absolute():
        risk_msg = _classify_relative_path_risk(
            cleaned,
            built_prior=built_prior,
            dep_installed_prior=dep_installed_prior,
        )
        if risk_msg:
            return "WORKTREE_RISK", risk_msg
        return (
            "RELATIVE",
            f"[RELATIVE] 相对路径命令/脚本 [{cleaned}] 非宿主机绝对环境路径；若属于仓库自带脚本，请结合 list_repository_tree/get_file_contents 核对，若前面已包含编译命令则按构建产物处理。"
        )

    if not p.exists():
        return "MISSING", f"[MISSING] 宿主机指定环境或可执行路径不存在: [{cleaned}]"

    if p.is_dir():
        py_candidate = p / "bin" / "python"
        if not py_candidate.exists():
            py_candidate = p / "bin" / "python3"
        extra = f"（内含解释器 {py_candidate}）" if py_candidate.exists() else ""
        return "OK", f"[OK] 环境目录存在且可用: [{cleaned}]{extra}"

    if not os.access(p, os.X_OK):
        return "WARN", f"[WARN] 文件 [{cleaned}] 存在但缺少可执行权限 (+x)"

    ver = _probe_tool_version(str(p))
    ver_note = f" | {ver}" if ver else ""
    return "OK", f"[OK] 可执行程序 [{cleaned}] 存在且可执行{ver_note}"


def _check_single_tool(
    tool_name: str,
    built_prior: bool = False,
    dep_installed_prior: bool = False,
    target_meta: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str]:
    """校验单个 CLI 命令或编译器是否可用（优先检查用户显式选定的 target_env）"""
    cleaned = tool_name.strip().strip("`\"'")
    if not cleaned:
        return "SKIP", ""

    if "/" in cleaned or cleaned.startswith("~"):
        return _check_single_env_path(
            cleaned,
            built_prior=built_prior,
            dep_installed_prior=dep_installed_prior,
        )

    if Path(cleaned).suffix.lower() in _SCRIPT_OR_SOURCE_EXTS:
        return (
            "RELATIVE",
            f"[RELATIVE] `{cleaned}` 属于仓库脚本或源码文件而非全局 CLI 工具/编译器，应由 `list_repository_tree` / `get_file_contents` 核实是否在仓库内。"
        )

    if not _SAFE_BIN_RE.match(cleaned):
        return "WARN", f"[WARN] 跳过非标准命令名格式: [{cleaned}]"

    target_bin_dirs: List[Path] = (target_meta or {}).get("bin_dirs") or []
    target_mode = (target_meta or {}).get("mode", "auto")
    target_val = (target_meta or {}).get("value", "")

    if target_bin_dirs and target_mode in ("conda", "path"):
        in_target = _resolve_in_bin_dirs(cleaned, target_bin_dirs)
        if in_target:
            ver = _probe_tool_version(in_target)
            ver_note = f" | {ver}" if ver else ""
            return "OK", f"[OK] 目标环境 `{target_val}` 内工具 `{cleaned}` 已就绪 -> {in_target}{ver_note}"

        if cleaned.lower() in _PYTHON_ENV_SCOPED_TOOLS:
            return (
                "ENV_MISMATCH",
                f"[ENV_MISMATCH] 用户指定的环境 `{target_val}` 内未安装 Python 工具 `{cleaned}`（禁止回退混用外部全局环境），请更换为包含 `{cleaned}` 的环境或安装依赖后重提。"
            )

        host_fallback = _resolve_host_binary(cleaned)
        if not host_fallback:
            target_py = (target_meta or {}).get("python_bin")
            if target_py and _SAFE_MOD_RE.match(cleaned):
                mod_res = _check_python_modules_in_interpreter(target_py, [cleaned], target_val)
                if mod_res and mod_res[0][0] == "OK":
                    return mod_res[0]
            return (
                "MISSING",
                f"[MISSING] 无论在指定环境 `{target_val}` 还是宿主机全局 PATH 中，均未找到工具/编译器 `{cleaned}`，请更换环境。"
            )
        ver = _probe_tool_version(host_fallback)
        ver_note = f" | {ver}" if ver else ""
        return (
            "HOST_FALLBACK",
            f"[HOST_FALLBACK] 指定环境 `{target_val}` 目录内不含 `{cleaned}`，但在宿主机系统路径检测到 `{host_fallback}`{ver_note}（请架构师结合仓库语言判断是否属于选错环境，例如纯 TS/Rust 工程却选了不相关的 Python 环境）。"
        )

    if target_mode == "docker" and target_val:
        if cleaned == "docker":
            resolved_docker = _resolve_host_binary("docker")
            if resolved_docker:
                return "OK", f"[OK] 工具 `docker` 已就绪 -> {resolved_docker}"
            return "MISSING", "[MISSING] 宿主机未安装或 PATH 中找不到 `docker`"
        docker_bin = _resolve_host_binary("docker")
        if not docker_bin:
            return "MISSING", f"[MISSING] 宿主机未安装 `docker`，无法进入镜像 `{target_val}` 核验 `{cleaned}`"
        try:
            proc = subprocess.run(
                [docker_bin, "run", "--rm", "--entrypoint", "", target_val, "sh", "-c", f"command -v {shlex.quote(cleaned)}"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return "OK", f"[OK] Docker 镜像 `{target_val}` 内工具 `{cleaned}` 已就绪 -> {proc.stdout.strip().splitlines()[0]}"
            return "ENV_MISMATCH", f"[ENV_MISMATCH] Docker 镜像 `{target_val}` 内未找到工具 `{cleaned}`，请更换镜像或安装后重提。"
        except Exception as e:
            return "ENV_MISMATCH", f"[ENV_MISMATCH] 在 Docker 镜像 `{target_val}` 探测 `{cleaned}` 异常: {e}"

    if target_mode == "tool" and target_val == "uv" and cleaned.lower() in _PYTHON_ENV_SCOPED_TOOLS:
        return "OK", f"[OK] 目标环境 `tool:uv` 已就绪，可通过 `uv run {cleaned}` 执行"

    resolved = _resolve_host_binary(cleaned)
    if not resolved:
        return "MISSING", f"[MISSING] 宿主机未安装或 PATH 中找不到工具/编译器: `{cleaned}`"

    ver = _probe_tool_version(resolved)
    ver_note = f" | {ver}" if ver else ""
    return "OK", f"[OK] 工具 `{cleaned}` 已就绪 -> {resolved}{ver_note}"


def _parse_shell_segments(command: str) -> List[List[str]]:
    """按管道与逻辑连接符拆分 shell 命令行并解析参数列表"""
    raw_segments = re.split(r"\s*(?:&&|\|\||;|\|)\s*", command.strip())
    segments: List[List[str]] = []
    for seg in raw_segments:
        seg = seg.strip()
        if not seg:
            continue
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        if tokens:
            segments.append(tokens)
    return segments


def _analyze_command_requirements(command: str) -> Tuple[List[Tuple[str, bool, bool]], List[str]]:
    """
    从完整运行命令字符串中提取需要校验的可执行项 [(cmd_or_path, built_prior, dep_installed_prior), ...] 与 conda 环境名列表。
    """
    segments = _parse_shell_segments(command)
    bin_targets: List[Tuple[str, bool, bool]] = []
    conda_envs: List[str] = []
    built_prior = False
    dep_installed_prior = False

    for tokens in segments:
        idx = 0
        while idx < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[idx]):
            idx += 1
        while idx < len(tokens) and tokens[idx] in _WRAPPER_COMMANDS:
            wrapper = tokens[idx]
            idx += 1
            while idx < len(tokens) and tokens[idx].startswith("-"):
                flag = tokens[idx]
                idx += 1
                if flag in ("-u", "-k", "-s") and idx < len(tokens):
                    idx += 1
            if wrapper == "timeout" and idx < len(tokens) and re.match(r"^\d+[smhd]?$", tokens[idx]):
                idx += 1

        if idx >= len(tokens):
            continue

        head = tokens[idx]
        if head in _SHELL_BUILTINS:
            continue

        bin_targets.append((head, built_prior, dep_installed_prior))
        head_base = Path(head).name.lower()

        if head_base in ("conda", "mamba") and idx + 1 < len(tokens) and tokens[idx + 1] == "run":
            sub_idx = idx + 2
            while sub_idx < len(tokens):
                tok = tokens[sub_idx]
                if tok in ("-n", "--name") and sub_idx + 1 < len(tokens):
                    conda_envs.append(tokens[sub_idx + 1])
                    sub_idx += 2
                elif tok.startswith("--name="):
                    conda_envs.append(tok.split("=", 1)[1])
                    sub_idx += 1
                elif tok in ("-p", "--prefix") and sub_idx + 1 < len(tokens):
                    bin_targets.append((tokens[sub_idx + 1], built_prior, dep_installed_prior))
                    sub_idx += 2
                elif tok.startswith("-"):
                    sub_idx += 1
                else:
                    if ("/" in tok or tok.startswith("~")) and tok not in _SHELL_BUILTINS:
                        bin_targets.append((tok, built_prior, dep_installed_prior))
                    if Path(tok).name.lower() in _BUILD_COMMANDS:
                        built_prior = True
                    break

        elif head_base in ("uv", "poetry") and idx + 1 < len(tokens) and tokens[idx + 1] == "run":
            sub_idx = idx + 2
            while sub_idx < len(tokens) and tokens[sub_idx].startswith("-"):
                sub_idx += 1
            if sub_idx < len(tokens):
                inner_tok = tokens[sub_idx]
                if ("/" in inner_tok or inner_tok.startswith("~")) and inner_tok not in _SHELL_BUILTINS:
                    bin_targets.append((inner_tok, built_prior, dep_installed_prior))
                if Path(inner_tok).name.lower() in _BUILD_COMMANDS:
                    built_prior = True

        elif head_base == "npx" and idx + 1 < len(tokens):
            for arg in tokens[idx + 1:]:
                if not arg.startswith("-") and arg not in _SHELL_BUILTINS:
                    if "/" in arg:
                        bin_targets.append((arg, built_prior, dep_installed_prior))
                    break

        elif head_base in ("bash", "sh", "zsh") and idx + 1 < len(tokens):
            for arg in tokens[idx + 1:]:
                if not arg.startswith("-"):
                    if "/" in arg or arg.endswith(".sh"):
                        bin_targets.append((arg, built_prior, dep_installed_prior))
                    break

        if head_base in _BUILD_COMMANDS:
            built_prior = True
        if head_base in _DEP_INSTALL_COMMANDS and any(
            sub in ("install", "ci", "i", "add") for sub in tokens[idx + 1 : idx + 3]
        ):
            dep_installed_prior = True

    return bin_targets, conda_envs


def _find_runtime_env_mutations(command: str) -> List[str]:
    """检测命令中企图现场新建 Conda/系统工具链环境的高危基础设施变更指令"""
    mutations: List[str] = []
    for tokens in _parse_shell_segments(command):
        idx = 0
        while idx < len(tokens) and (
            re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[idx]) or tokens[idx] in _WRAPPER_COMMANDS
        ):
            idx += 1
        if idx >= len(tokens):
            continue
        head = Path(tokens[idx]).name.lower()
        sub1 = tokens[idx + 1].lower() if idx + 1 < len(tokens) else ""
        sub2 = tokens[idx + 2].lower() if idx + 2 < len(tokens) else ""
        if head in ("conda", "mamba") and (sub1 == "create" or (sub1 == "env" and sub2 == "create")):
            mutations.append(f"{head} {sub1}" + (f" {sub2}" if sub2 == "create" else ""))
        elif head in ("apt", "apt-get", "yum", "dnf", "apk", "brew") and sub1 in ("install", "add"):
            mutations.append(f"{head} {sub1}")
        elif head == "pacman" and "-s" in sub1:
            mutations.append(f"{head} {sub1}")
        elif head in ("rustup", "nvm") and sub1 == "install":
            mutations.append(f"{head} {sub1}")
    return mutations


def _check_python_modules_in_interpreter(
    py_bin: Optional[str],
    modules: List[str],
    env_label: str,
) -> List[Tuple[str, str]]:
    """按需探测特定 Python 解释器内部是否具备必需第三方模块"""
    valid_mods = [m for m in modules if _SAFE_MOD_RE.match(m)]
    if not valid_mods:
        return []
    if not py_bin:
        return [(
            "ENV_MISMATCH",
            f"[ENV_MISMATCH] 无法在 `{env_label}` 中找到可用 Python 解释器以核验依赖模块 {valid_mods}，请更换为包含对应 Python 环境的配置。"
        )]

    probe_code = (
        "import importlib.util, json, sys; "
        "mods = json.loads(sys.argv[1]); "
        "print(json.dumps({m: bool(importlib.util.find_spec(m)) for m in mods}))"
    )
    try:
        proc = subprocess.run(
            [py_bin, "-c", probe_code, json.dumps(valid_mods)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return [(
                "ENV_MISMATCH",
                f"[ENV_MISMATCH] 在 `{env_label}` ({py_bin}) 执行模块探查失败，无法确认依赖 {valid_mods}，请更换环境。"
            )]
        status_map = json.loads(proc.stdout.strip().splitlines()[-1])
        results: List[Tuple[str, str]] = []
        for mod in valid_mods:
            if status_map.get(mod):
                results.append(("OK", f"[OK] `{env_label}` 内 Python 模块 `{mod}` 已安装"))
            else:
                results.append((
                    "ENV_MISMATCH",
                    f"[ENV_MISMATCH] 用户指定环境 `{env_label}` 缺少所需 Python 模块 `{mod}`，请更换为已安装依赖的环境后重提！"
                ))
        return results
    except Exception as e:
        return [(
            "ENV_MISMATCH",
            f"[ENV_MISMATCH] 在 `{env_label}` 核验模块 {valid_mods} 异常: {e}"
        )]


@tool
def check_runtime_environment(
    commands: Optional[List[str]] = None,
    tools: Optional[List[str]] = None,
    env_paths: Optional[List[str]] = None,
    conda_envs: Optional[List[str]] = None,
    target_env: Optional[str] = None,
    python_modules: Optional[List[str]] = None,
) -> str:
    """
    通用多语言宿主机编译/运行环境与 Git Worktree 兼容性校验工具（支持 Python/TS/JS/HTML/Rust/C++/Go 等）。
    请在阅读任务书全文（背景、方案、测试运行命令）及仓库构建清单（package.json/Cargo.toml/CMakeLists.txt/pyproject.toml/Makefile/index.html 等）后调用此工具，将识别到的所需工具、命令、目标环境或依赖传给脚本核验。

    参数:
        commands: 任务书中的执行/构建/测试命令行列表，例如 ["npx tsc --noEmit", "cargo test", "uv run pytest tests/"]
        tools: 仅传入所需全局命令行工具或编译器名（如 ["node", "tsc", "cargo", "rustc", "g++", "cmake", "python3", "pytest"]）；严禁把 manage.py/index.ts/run.sh 等仓库内源码/脚本文件名传入 tools
        env_paths: 任务书中提到的解释器/虚拟环境/可执行文件绝对或相对路径，例如 ["/opt/conda/envs/bio/bin/python", "./.venv/bin/pytest"]
        conda_envs: 任务书中明确提到的 Conda/Mamba 命名环境列表，例如 ["py312", "bio_env"]
        target_env: 用户在表单显式指定的运行环境（如 "conda:bio_env" 或 "/opt/conda/envs/bio"），传入后将优先进入该目标环境内部核验工具与依赖是否匹配
        python_modules: 仅当确定属于 Python 工程且需要特定关键包（如 ["pytest", "django"]）时传入以校验目标 Python 环境是否已安装；TS/Rust/HTML 工程请留空
    返回:
        确定性物理环境检查报告，明确列出每项为 [OK] / [MISSING] / [ENV_MISMATCH] / [WORKTREE_RISK] / [HOST_FALLBACK] / [RELATIVE] / [WARN]。
    """
    cmd_list = _coerce_str_list(commands)
    tool_items: List[Tuple[str, bool, bool]] = [(t, False, False) for t in _coerce_str_list(tools)]
    path_items: List[Tuple[str, bool, bool]] = [(p, False, False) for p in _coerce_str_list(env_paths)]
    conda_list = _coerce_str_list(conda_envs)
    mod_list = _coerce_str_list(python_modules)

    for cmd in cmd_list:
        parsed_bins, parsed_condas = _analyze_command_requirements(cmd)
        tool_items.extend(parsed_bins)
        conda_list.extend(parsed_condas)

    target_meta: Dict[str, Any] = {"mode": "auto", "value": "", "bin_dirs": [], "python_bin": None}
    findings: List[str] = []
    counts = {
        "OK": 0,
        "MISSING": 0,
        "ENV_MISMATCH": 0,
        "WORKTREE_RISK": 0,
        "HOST_FALLBACK": 0,
        "WARN": 0,
        "RELATIVE": 0,
    }

    for cmd in cmd_list:
        for mutation in _find_runtime_env_mutations(cmd):
            counts["ENV_MISMATCH"] += 1
            findings.append(
                f"[ENV_MISMATCH] 检测到命令企图现场创建或安装系统/Conda 运行环境（`{mutation}`）。"
                f"流水线严禁在测试阶段临时创建或篡改宿主机基础环境！请先在宿主机配置就绪并在提单时选择合适环境，或更换环境后重提。"
            )

    if target_env and str(target_env).strip():
        ok_env, err_env, resolved_meta = verify_explicit_runtime_env(target_env)
        if not ok_env:
            counts["MISSING"] += 1
            findings.append(f"[MISSING] {err_env}")
        else:
            target_meta = resolved_meta
            if target_meta.get("mode") != "auto":
                counts["OK"] += 1
                findings.append(f"[OK] 用户显式指定环境 `{format_runtime_env_label(target_meta)}` 真实存在")
    else:
        inferred_docker_img = _extract_docker_run_image(cmd_list)
        if inferred_docker_img:
            ok_d, err_d, d_meta = verify_explicit_runtime_env(f"docker:{inferred_docker_img}")
            if not ok_d:
                counts["MISSING"] += 1
                findings.append(f"[MISSING] {err_d}")
            else:
                target_meta = d_meta
                counts["OK"] += 1
                findings.append(f"[OK] 从命令识别到 Docker 镜像 `{inferred_docker_img}` 真实存在")

    seen_targets = set()
    dedup_targets: List[Tuple[str, bool, bool]] = []
    for target, built_prior, dep_installed_prior in tool_items + path_items:
        key = (target, "/" in target or target.startswith("~"))
        if key not in seen_targets:
            seen_targets.add(key)
            dedup_targets.append((target, built_prior, dep_installed_prior))

    dedup_condas: List[str] = []
    for env_name in conda_list:
        if env_name and env_name not in dedup_condas:
            dedup_condas.append(env_name)

    if not dedup_targets and not dedup_condas and not mod_list and not findings:
        return "【宿主机环境检查】未提取到需要校验的工具、命令或虚拟环境参数，请至少提供 commands/tools/env_paths/conda_envs 之一。"

    for target, built_prior, dep_installed_prior in dedup_targets:
        if "/" in target or target.startswith("~"):
            tag, detail = _check_single_env_path(
                target,
                built_prior=built_prior,
                dep_installed_prior=dep_installed_prior,
            )
        else:
            tag, detail = _check_single_tool(
                target,
                built_prior=built_prior,
                dep_installed_prior=dep_installed_prior,
                target_meta=target_meta,
            )
        if detail:
            counts[tag] = counts.get(tag, 0) + 1
            findings.append(detail)

    if dedup_condas:
        for env_name in dedup_condas:
            if target_meta.get("mode") == "conda" and target_meta.get("value") == env_name:
                continue
            ok_c, err_c, c_meta = verify_explicit_runtime_env({"mode": "conda", "value": env_name})
            if ok_c:
                py_note = ""
                if c_meta.get("python_bin"):
                    ver = _probe_tool_version(c_meta["python_bin"])
                    py_note = f" ({ver})" if ver else ""
                counts["OK"] += 1
                findings.append(f"[OK] Conda 环境 `{env_name}` 已就绪 -> {c_meta.get('env_dir')}{py_note}")
            else:
                counts["MISSING"] += 1
                findings.append(f"[MISSING] {err_c}")

    if mod_list:
        if target_meta.get("mode") == "docker" and target_meta.get("value"):
            docker_bin = _resolve_host_binary("docker")
            image_name = target_meta["value"]
            if not docker_bin:
                counts["MISSING"] += 1
                findings.append(f"[MISSING] 宿主机未安装 `docker`，无法探测镜像 `{image_name}` 内模块 {mod_list}")
            else:
                valid_mods = [m for m in mod_list if _SAFE_MOD_RE.match(m)]
                probe_code = (
                    "import importlib.util, json, sys; "
                    "mods = json.loads(sys.argv[1]); "
                    "print(json.dumps({m: bool(importlib.util.find_spec(m)) for m in mods}))"
                )
                try:
                    proc = subprocess.run(
                        [
                            docker_bin, "run", "--rm", "--entrypoint", "", image_name,
                            "python3", "-c", probe_code, json.dumps(valid_mods),
                        ],
                        capture_output=True,
                        text=True,
                        timeout=15,
                        check=False,
                    )
                    if proc.returncode != 0 or not proc.stdout.strip():
                        counts["ENV_MISMATCH"] += 1
                        findings.append(f"[ENV_MISMATCH] Docker 镜像 `{image_name}` 内执行 Python 模块探查失败，无法确认 {valid_mods}")
                    else:
                        status_map = json.loads(proc.stdout.strip().splitlines()[-1])
                        for mod in valid_mods:
                            if status_map.get(mod):
                                counts["OK"] += 1
                                findings.append(f"[OK] Docker 镜像 `{image_name}` 内 Python 模块 `{mod}` 已安装")
                            else:
                                counts["ENV_MISMATCH"] += 1
                                findings.append(f"[ENV_MISMATCH] Docker 镜像 `{image_name}` 缺少所需 Python 模块 `{mod}`")
                except Exception as e:
                    counts["ENV_MISMATCH"] += 1
                    findings.append(f"[ENV_MISMATCH] 在 Docker 镜像 `{image_name}` 核验模块 {valid_mods} 异常: {e}")
        elif target_meta.get("mode") == "tool" and target_meta.get("value") == "uv" and not target_meta.get("python_bin"):
            counts["OK"] += 1
            findings.append(
                f"[OK] 目标环境 `tool:uv` 已就绪，Python 模块 {mod_list} 将在 Worktree 内由 `uv run` 按 `pyproject.toml` 解析"
            )
        else:
            effective_py = target_meta.get("python_bin") or _resolve_host_binary("python3") or _resolve_host_binary("python")
            if target_meta.get("mode") != "auto" and target_meta.get("value"):
                env_label = format_runtime_env_label(target_meta)
            else:
                env_label = "宿主机全局 Python（未传入 target_env）"
            for tag, detail in _check_python_modules_in_interpreter(effective_py, mod_list, env_label):
                counts[tag] = counts.get(tag, 0) + 1
                findings.append(detail)

    header = (
        f"【宿主机运行时环境 & Git Worktree 兼容性校验报告】"
        f" 通过={counts['OK']} | 缺失={counts['MISSING']} | 环境不匹配={counts['ENV_MISMATCH']} | "
        f"Worktree风险={counts['WORKTREE_RISK']} | 全局回退={counts['HOST_FALLBACK']} | 相对路径={counts['RELATIVE']} | 警告={counts['WARN']}"
    )
    return header + "\n" + "\n".join(f"- {line}" for line in findings)
