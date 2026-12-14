"""
test_coder_subagents.py - Coder 子智能体配置与主节点装配单元测试

基于真实 WorktreeSandboxBackend（临时目录）验证：
1. repo-explorer 工具集绝对不含写/删/执行工具（物理剔除而非提示词约束）；
2. test-diagnostician 仅保留只读检索 + execute，严禁写源码工具；
3. coder_node 对自定义 agent_factory（不接收 subagents 参数）100% 向后兼容；
4. 接受 **kwargs 的工厂能真实拿到 subagents 装配（签名兼容回退逻辑）。
"""
import subprocess
from pathlib import Path

from langchain_core.messages import AIMessage

from app.agents.coder.context.token_manager import TokenTracker
from app.agents.coder.nodes.coder_node import coder_node
from app.agents.coder.sandbox_backend import WorktreeSandboxBackend
from app.agents.coder.schemas import CoderStatus
from app.agents.coder.subagents import (
    DIAGNOSTICIAN_TOOL_NAMES,
    EXPLORER_TOOL_NAMES,
    FORBIDDEN_SUBAGENT_TOOLS,
    build_coder_subagents,
    build_subagents_for_factory,
)


def _init_git_repo(repo_dir: Path) -> None:
    subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "t@example.com"], check=True)
    (repo_dir / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True)


def _extract_tool_names(spec: dict) -> set[str]:
    """从子智能体 Spec 的 middleware 中提取实际注册的 filesystem 工具名"""
    names: set[str] = set()
    for mw in spec.get("middleware", []):
        tools = getattr(mw, "tools", None) or []
        for t in tools:
            names.add(str(getattr(t, "name", "")))
    return names


class _FakeLLM:
    def invoke(self, messages, **kwargs):
        return AIMessage(content="ok")


def test_repo_explorer_tools_are_strictly_readonly(tmp_path: Path):
    _init_git_repo(tmp_path)
    backend = WorktreeSandboxBackend(tmp_path)
    specs = build_coder_subagents(_FakeLLM(), backend)
    by_name = {s["name"]: s for s in specs}

    assert set(by_name) == {"repo-explorer", "test-diagnostician"}

    explorer = by_name["repo-explorer"]
    tool_names = _extract_tool_names(explorer)
    assert tool_names == set(EXPLORER_TOOL_NAMES)
    # 绝对剔除写/删/执行工具
    assert not (tool_names & FORBIDDEN_SUBAGENT_TOOLS)
    assert "execute" not in tool_names
    assert "write_file" not in tool_names and "edit_file" not in tool_names and "delete" not in tool_names
    # 只读工具必须真实绑定到 worktree backend
    explorer_fs = next(mw for mw in explorer["middleware"] if getattr(mw, "backend", None) is backend)
    assert explorer_fs.tools


def test_test_diagnostician_tools_exclude_write_tools(tmp_path: Path):
    _init_git_repo(tmp_path)
    backend = WorktreeSandboxBackend(tmp_path)
    specs = build_coder_subagents(_FakeLLM(), backend)
    diag = next(s for s in specs if s["name"] == "test-diagnostician")
    tool_names = _extract_tool_names(diag)
    assert tool_names == set(DIAGNOSTICIAN_TOOL_NAMES)
    assert not (tool_names & FORBIDDEN_SUBAGENT_TOOLS)
    # 仅保留受控排查 execute，不含任何写源码工具
    assert "execute" in tool_names
    assert diag["description"]

    # 子智能体必须是 deepagents 原生 SubAgent 声明式字典规范
    assert {"name", "description", "model"} <= set(diag.keys())


def test_build_subagents_for_factory_injects_only_when_signature_allows(tmp_path: Path):
    _init_git_repo(tmp_path)
    backend = WorktreeSandboxBackend(tmp_path)

    # 1. 既有测试风格：固定形参 (model/tools/system_prompt/backend) → 安全回退，不注入 subagents
    def legacy_factory(model=None, tools=None, system_prompt=None, backend=None):
        return object()

    llm = _FakeLLM()
    kwargs = build_subagents_for_factory(legacy_factory, model=llm, backend=backend)
    assert "subagents" not in kwargs
    assert kwargs["model"] is llm
    assert kwargs["backend"] is backend

    # 2. 显式声明 subagents 形参 → 注入真实子智能体清单
    def native_factory(model=None, backend=None, subagents=None):
        return subagents or []

    kwargs2 = build_subagents_for_factory(native_factory, model=_FakeLLM(), backend=backend)
    injected = kwargs2["subagents"]
    assert [s["name"] for s in injected] == ["repo-explorer", "test-diagnostician"]

    # 3. **kwargs 风格 → 同样注入
    def kwargs_factory(**kw):
        return kw

    kwargs3 = build_subagents_for_factory(kwargs_factory, model=_FakeLLM(), backend=backend)
    assert "subagents" in kwargs3

    # 4. factory=None → 仅返回基础参数，不报错
    llm4 = _FakeLLM()
    kwargs4 = build_subagents_for_factory(None, model=llm4, backend=backend)
    assert kwargs4["model"] is llm4 and "subagents" not in kwargs4


def test_coder_node_compat_with_legacy_factory_and_watchdog_still_works(tmp_path: Path):
    """真实 coder_node 最小流转：旧签名工厂不接收 subagents，仍必须跑通且看门狗正常"""
    _init_git_repo(tmp_path)

    def legacy_factory(model=None, tools=None, system_prompt=None, backend=None):
        class _A:
            def stream(self, inp, config=None, stream_mode="updates"):
                yield {"agent": {"messages": [AIMessage(
                    content="edited",
                    usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                )]}}

        return _A()

    out = coder_node(
        state={
            "worktree_path": str(tmp_path),
            "task_markdown": "# T",
            "repo_context": "",
            "loop_count": 0,
            "max_loops": 8,
        },
        llm=_FakeLLM(),
        backend=WorktreeSandboxBackend(tmp_path),
        token_tracker=TokenTracker(),
        agent_factory=legacy_factory,
    )
    assert out.get("status", CoderStatus.SUCCESS.value) != CoderStatus.FAILED.value
    assert out["token_usage"]["total_tokens"] == 15
    assert not any("异常" in ln for ln in out["logs"])


def test_coder_node_uses_create_deep_agent_with_subagents_when_factory_accepts(tmp_path: Path):
    """工厂若声明 **kwargs（真实 create_deep_agent 即如此），coder_node 必须传入 subagents 且能构建 deep agent"""
    _init_git_repo(tmp_path)
    captured: dict = {}

    def capturing_factory(**kwargs):
        captured.update(kwargs)

        class _A:
            def stream(self, inp, config=None, stream_mode="updates"):
                yield {"agent": {"messages": [AIMessage(content="done")]}}

        return _A()

    out = coder_node(
        state={
            "worktree_path": str(tmp_path),
            "task_markdown": "# T",
            "repo_context": "",
            "loop_count": 0,
        },
        llm=_FakeLLM(),
        backend=WorktreeSandboxBackend(tmp_path),
        token_tracker=TokenTracker(),
        agent_factory=capturing_factory,
    )
    subs = captured.get("subagents")
    assert subs is not None and [s["name"] for s in subs] == ["repo-explorer", "test-diagnostician"]
    # 系统提示词已引导主 Coder 使用子智能体分工
    from app.agents.coder.prompts import build_coder_system_prompt
    prompt = build_coder_system_prompt()
    assert "repo-explorer" in prompt and "test-diagnostician" in prompt


def test_coder_node_default_create_deep_agent_receives_subagents(tmp_path: Path, monkeypatch):
    """回归验证：生产默认 agent_factory=None（走 create_deep_agent）时，也必须真实注入 subagents"""
    _init_git_repo(tmp_path)
    captured: dict = {}

    def fake_create_deep_agent(**kwargs):
        captured.update(kwargs)

        class _A:
            def stream(self, inp, config=None, stream_mode="updates"):
                yield {"agent": {"messages": [AIMessage(content="done")]}}

        return _A()

    monkeypatch.setattr("app.agents.coder.nodes.coder_node.create_deep_agent", fake_create_deep_agent)
    coder_node(
        state={
            "worktree_path": str(tmp_path),
            "task_markdown": "# T",
            "repo_context": "",
            "loop_count": 0,
        },
        llm=_FakeLLM(),
        backend=WorktreeSandboxBackend(tmp_path),
        token_tracker=TokenTracker(),
        agent_factory=None,
    )
    subs = captured.get("subagents")
    assert subs is not None and [s["name"] for s in subs] == ["repo-explorer", "test-diagnostician"]