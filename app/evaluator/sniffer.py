"""
sniffer.py - 仓库代码结构与依赖配置文件轻量嗅探器 (只读安全沙箱)
"""
import os
from pathlib import Path
from typing import Dict, List


class RepoSniffer:
    """仓库现状轻量提取器：目录骨架 + 依赖清单"""

    # 忽略的系统与大型生成目录
    IGNORED_DIRS = {
        ".git", ".svn", ".hg", "__pycache__", ".venv", "venv", "env",
        "node_modules", ".idea", ".vscode", "dist", "build", ".next",
        ".nuxt", "target", "vendor", "coverage", ".pytest_cache"
    }

    # 关键依赖与工程配置文件名
    KEY_CONFIG_FILES = [
        "pyproject.toml",
        "requirements.txt",
        "setup.py",
        "Pipfile",
        "package.json",
        "pom.xml",
        "build.gradle",
        "Cargo.toml",
        "go.mod",
        "Makefile",
        "CMakeLists.txt",
    ]

    @classmethod
    def generate_skeleton_tree(cls, root_dir: Path, max_depth: int = 3, max_entries_per_dir: int = 15) -> str:
        """生成轻量级目录树文本表示 (控制 Token 消耗)"""
        root_dir = Path(root_dir)
        if not root_dir.exists():
            return f"(目录不存在: {root_dir})"

        lines: List[str] = [root_dir.name + "/"]

        def _walk(current: Path, prefix: str, depth: int):
            if depth > max_depth:
                return

            try:
                entries = sorted(list(current.iterdir()), key=lambda x: (not x.is_dir(), x.name.lower()))
            except PermissionError:
                lines.append(f"{prefix}└── [权限受限]")
                return

            # 过滤忽略项
            valid_entries = [
                e for e in entries
                if not e.name.startswith(".") and e.name not in cls.IGNORED_DIRS
            ]

            count = 0
            for idx, entry in enumerate(valid_entries):
                if count >= max_entries_per_dir:
                    lines.append(f"{prefix}└── ... (已省略其余 {len(valid_entries) - count} 个文件)")
                    break

                is_last = (idx == len(valid_entries) - 1)
                connector = "└── " if is_last else "├── "
                next_prefix = prefix + ("    " if is_last else "│   ")

                if entry.is_dir():
                    lines.append(f"{prefix}{connector}{entry.name}/")
                    _walk(entry, next_prefix, depth + 1)
                else:
                    lines.append(f"{prefix}{connector}{entry.name}")
                count += 1

        _walk(root_dir, "", 1)
        return "\n".join(lines)

    @classmethod
    def sniff_key_dependencies(cls, root_dir: Path, max_bytes: int = 4096) -> Dict[str, str]:
        """嗅探并安全读取项目的关键配置文件内容 (限制大小)"""
        root_dir = Path(root_dir)
        configs: Dict[str, str] = {}

        for filename in cls.KEY_CONFIG_FILES:
            file_path = root_dir / filename
            if file_path.is_file() and os.access(file_path, os.R_OK):
                try:
                    with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read(max_bytes)
                        if len(content) == max_bytes:
                            content += "\n... (已截断超长配置)"
                        configs[filename] = content
                except Exception as e:
                    configs[filename] = f"读取失败: {str(e)}"

        return configs
