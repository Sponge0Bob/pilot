"""
runtime_env.py - 运行时环境契约规范化与展示标签（纯函数，无工具链探测副作用）
"""
from __future__ import annotations

from typing import Any, Dict

HOST_DISCOVERY_TOOLCHAINS = (
    "uv",
    "python3",
    "python",
    "pytest",
    "node",
    "npm",
    "pnpm",
    "yarn",
    "bun",
    "tsc",
    "go",
    "cargo",
    "rustc",
    "mvn",
    "gradle",
    "java",
    "gcc",
    "g++",
    "cmake",
    "make",
    "docker",
)


def normalize_runtime_env(raw_env: Any) -> Dict[str, str]:
    """规范化用户显式环境契约 -> {'mode': ..., 'value': ...}"""
    if not raw_env:
        return {"mode": "auto", "value": ""}
    if isinstance(raw_env, str):
        s = raw_env.strip().strip("`\"'")
        if not s or s.lower() == "auto":
            return {"mode": "auto", "value": ""}
        for prefix in ("conda:", "path:", "tool:", "docker:"):
            if s.lower().startswith(prefix):
                return {"mode": prefix[:-1], "value": s[len(prefix):].strip()}
        if s.lower() in HOST_DISCOVERY_TOOLCHAINS:
            return {"mode": "tool", "value": s.lower()}
        if "/" in s or s.startswith("~"):
            return {"mode": "path", "value": s}
        return {"mode": "conda", "value": s}
    if isinstance(raw_env, dict):
        mode = str(raw_env.get("mode") or "auto").strip().lower()
        value = str(raw_env.get("value") or raw_env.get("name") or raw_env.get("path") or "").strip()
        if mode not in ("auto", "conda", "path", "tool", "docker"):
            mode = "auto"
        if mode == "auto":
            return {"mode": "auto", "value": ""}
        return {"mode": mode, "value": value}
    return {"mode": "auto", "value": ""}


def format_runtime_env_label(runtime_env: Any) -> str:
    """格式化运行时环境显示标签"""
    norm = normalize_runtime_env(runtime_env)
    mode = norm["mode"]
    val = norm["value"]
    if mode == "auto":
        return "自动识别"
    if mode == "conda":
        return f"Conda 环境 `{val}`"
    if mode == "path":
        return f"自定义环境路径 `{val}`"
    if mode == "tool":
        return f"宿主机工具链 `{val}`"
    if mode == "docker":
        return f"Docker 镜像 `{val}`"
    return "自动识别"
