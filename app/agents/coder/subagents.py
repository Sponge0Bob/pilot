"""
subagents.py - 基于 deepagents 原生 SubAgent 规范的探索/测试诊断子智能体配置

严格复用 `deepagents.create_deep_agent(..., subagents=...)` 原生委托机制：
- `repo-explorer`：只读仓库探索子智能体，显式剔除 write_file / edit_file / delete / execute；
- `test-diagnostician`：失败测试诊断子智能体，仅保留只读检索与受控测试排查（execute），严禁写源码工具。
"""
from __future__ import annotations

import inspect
import logging
from typing import Any, Callable, Sequence

from deepagents.backends.protocol import BackendProtocol
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.subagents import SubAgent

from app.agents.coder.prompts import (
    build_repo_explorer_system_prompt,
    build_test_diagnostician_system_prompt,
)

logger = logging.getLogger(__name__)

#: repo-explorer 只读工具白名单：绝对不含 write_file / edit_file / delete / execute
EXPLORER_TOOL_NAMES: tuple[str, ...] = ("ls", "glob", "grep", "read_file")

#: test-diagnostician 工具白名单：只读检索 + 受控测试排查（execute），严禁写源码工具
DIAGNOSTICIAN_TOOL_NAMES: tuple[str, ...] = ("ls", "glob", "grep", "read_file", "execute")

#: 全局禁用：任何子智能体都不得出现的写/删源码工具
FORBIDDEN_SUBAGENT_TOOLS: frozenset[str] = frozenset({"write_file", "edit_file", "delete"})

EXPLORER_DESCRIPTION = (
    "只读仓库探索子智能体：在大仓库中定位文件、检索符号与阅读代码片段，"
    "并返回精炼的探索摘要（不修改任何文件、不执行命令）"
)
DIAGNOSTICIAN_DESCRIPTION = (
    "测试诊断子智能体：分析失败测试堆栈、只读检索相关源码并受控运行单条排查命令，"
    "返回根因归因与修复建议（严禁修改源码）"
)


def _build_readonly_middleware(backend: BackendProtocol | None, allowed_tools: Sequence[str]) -> list[Any]:
    """为子智能体构造受限 FilesystemMiddleware：只暴露白名单内的工具

    通过 deepagents 原生 `SubAgent["middleware"]` 插槽替换默认全量文件系统中间件，
    从而在工具构建期就物理剔除 write_file / edit_file / delete / execute 等写工具，
    而不是仅在提示词里口头约束。
    """
    tools = list(allowed_tools)
    mw_kwargs: dict[str, Any] = {"tools": tools}
    if backend is not None:
        mw_kwargs["backend"] = backend
    return [FilesystemMiddleware(**mw_kwargs)]


def build_repo_explorer_spec(model: Any, backend: BackendProtocol | None = None) -> SubAgent:
    """构造 `repo-explorer` 只读探索子智能体声明式 Spec"""
    return SubAgent(
        name="repo-explorer",
        description=EXPLORER_DESCRIPTION,
        system_prompt=build_repo_explorer_system_prompt(),
        model=model,
        tools=[],
        middleware=_build_readonly_middleware(backend, EXPLORER_TOOL_NAMES),
    )


def build_test_diagnostician_spec(model: Any, backend: BackendProtocol | None = None) -> SubAgent:
    """构造 `test-diagnostician` 测试诊断子智能体声明式 Spec"""
    return SubAgent(
        name="test-diagnostician",
        description=DIAGNOSTICIAN_DESCRIPTION,
        system_prompt=build_test_diagnostician_system_prompt(),
        model=model,
        tools=[],
        middleware=_build_readonly_middleware(backend, DIAGNOSTICIAN_TOOL_NAMES),
    )


def build_coder_subagents(model: Any, backend: BackendProtocol | None = None) -> list[SubAgent]:
    """构建主 Coder 装配的完整子智能体清单（探索 + 测试诊断），供 create_deep_agent(subagents=...) 使用"""
    return [
        build_repo_explorer_spec(model, backend),
        build_test_diagnostician_spec(model, backend),
    ]


def build_subagents_for_factory(
    factory: Callable[..., Any],
    *,
    model: Any,
    backend: BackendProtocol | None,
    factory_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按 factory 真实签名安全注入 subagents 参数，保持对旧签名工厂的 100% 向后兼容

    - 若 factory 显式声明 `subagents` 形参或接受 `**kwargs`：注入 `subagents=build_coder_subagents(...)`；
    - 若 factory 只有固定形参（如既有测试中的 `model/tools/system_prompt/backend`）：安全回退为不注入，
      保持既有测试桩与调用链不受影响；
    - 若 factory 为 None：返回仅含 model/kwargs 的调用参数，由上层回退到 create_deep_agent 默认行为。
    """
    kwargs: dict[str, Any] = dict(factory_kwargs or {})
    kwargs.setdefault("model", model)
    kwargs.setdefault("backend", backend)
    if factory is None:
        return kwargs
    try:
        params = inspect.signature(factory).parameters
    except (TypeError, ValueError):
        return kwargs

    accepts_subagents = any(
        p.kind == inspect.Parameter.VAR_KEYWORD or p.name == "subagents"
        for p in params.values()
    )
    accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_subagents or accepts_kwargs:
        kwargs["subagents"] = build_coder_subagents(model, backend)
    else:
        logger.debug("agent_factory 不接受 subagents 参数，安全回退为默认无子智能体模式")
    return kwargs