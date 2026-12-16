"""
app.agents.evaluator - 第一关需求架构师智能体套件 (Agent + Tools)
"""
from .schemas import ArchitectDecision
from .agent import RequirementArchitectAgent
from .claude_code_agent import ClaudeCodeArchitectAgent
from .tools import ARCHITECT_TOOLS


def get_architect_agent(engine: str | None = None):
    """配置了有效 ANTHROPIC_* 自动走 ClaudeCodeArchitectAgent，否则走 RequirementArchitectAgent（保留 engine 参数供单测/内部显式指定）"""
    from app.agents.coder.runner import _has_anthropic_config

    if engine is None:
        if _has_anthropic_config():
            return ClaudeCodeArchitectAgent()
        return RequirementArchitectAgent()

    selected = engine.strip().lower()
    if selected in ("langgraph", "langchain", "deepagents"):
        return RequirementArchitectAgent()
    if selected in ("claude_code", "claude-code", "claudecode", "claude"):
        return ClaudeCodeArchitectAgent()
    raise ValueError(f"不支持的审查引擎: {selected}")


__all__ = [
    "ArchitectDecision",
    "RequirementArchitectAgent",
    "ClaudeCodeArchitectAgent",
    "ARCHITECT_TOOLS",
    "get_architect_agent",
]
