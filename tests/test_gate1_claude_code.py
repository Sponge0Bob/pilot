from __future__ import annotations

import json
from typing import Any

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

from app.agents.evaluator import (
    ARCHITECT_TOOLS,
    ClaudeCodeArchitectAgent,
    RequirementArchitectAgent,
    get_architect_agent,
)
from app.core.config import settings
from app.evaluator.pipeline import TaskAdmissionPipeline


def _make_result_msg(result_text: str, *, is_error: bool = False, errors: list[str] | None = None) -> ResultMessage:
    return ResultMessage(
        subtype="success" if not is_error else "error",
        duration_ms=100,
        duration_api_ms=80,
        is_error=is_error,
        num_turns=2,
        session_id="sess_gate1_test",
        total_cost_usd=0.0,
        usage={"input_tokens": 120, "output_tokens": 60, "cache_read_input_tokens": 30},
        result=result_text,
        errors=errors,
    )


def test_get_architect_agent_routing(monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "ANTHROPIC_BASE_URL", "")
    assert isinstance(get_architect_agent(), RequirementArchitectAgent)

    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-real")
    assert isinstance(get_architect_agent(), ClaudeCodeArchitectAgent)

    assert isinstance(get_architect_agent("langgraph"), RequirementArchitectAgent)
    assert isinstance(get_architect_agent("claude_code"), ClaudeCodeArchitectAgent)

    with pytest.raises(ValueError, match="不支持的审查引擎"):
        get_architect_agent("unknown_engine")


def test_claude_code_architect_rejects_zero_tool_calls(monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-real")
    monkeypatch.setattr(settings, "ANTHROPIC_BASE_URL", "https://example.com/anthropic")
    monkeypatch.setattr(settings, "ANTHROPIC_MODEL", "claude-sonnet-test")

    captured_options: list[Any] = []

    async def fake_query(*, prompt: str, options: Any):
        captured_options.append(options)
        decision_json = json.dumps(
            {
                "risk_level": 1,
                "risk_level_name": "LEVEL_1_LOW",
                "risk_analysis": "假装安全",
                "can_proceed_to_issue": True,
                "feedback_to_user": "通过",
                "impacted_files": ["app/main.py"],
                "suggested_labels": ["feat"],
            },
            ensure_ascii=False,
        )
        yield AssistantMessage(content=[TextBlock(text="准备输出")], model="claude-sonnet-test")
        yield _make_result_msg(decision_json)

    agent = ClaudeCodeArchitectAgent(query_fn=fake_query)
    decision = agent.analyze_and_architect(
        project_id=42,
        base_branch="dev",
        title="测试零工具拦截",
        raw_markdown="## 一、需求背景与目标\n测试",
        runtime_env={"mode": "auto", "value": ""},
    )

    assert decision.can_proceed_to_issue is False
    assert "未执行任何工具查证" in decision.feedback_to_user

    opts = captured_options[0]
    assert opts.tools == []
    assert opts.strict_mcp_config is True
    assert "abpilot_gate1" in opts.mcp_servers
    for forbidden in ("Bash", "Edit", "Write", "Read", "Glob", "Grep"):
        assert forbidden in opts.disallowed_tools
    assert len(opts.allowed_tools) == len(ARCHITECT_TOOLS)


def test_claude_code_architect_mcp_tool_execution_and_env_guardrail(monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-real")
    monkeypatch.setattr(settings, "ANTHROPIC_BASE_URL", "https://example.com/anthropic")
    monkeypatch.setattr(settings, "ANTHROPIC_MODEL", "claude-sonnet-test")

    # Mock underlying LangChain tools so no real GitLab / host subprocess is called
    tools_by_name = {t.name: t for t in ARCHITECT_TOOLS}
    monkeypatch.setattr(
        tools_by_name["list_repository_tree"],
        "func",
        lambda **kwargs: '[{"path": "app/main.py", "type": "blob"}]',
    )
    monkeypatch.setattr(
        tools_by_name["check_runtime_environment"],
        "func",
        lambda **kwargs: "- [ENV_MISMATCH] 指定 Conda 环境 missing_env 不存在",
    )

    from mcp.types import CallToolRequest, CallToolRequestParams

    async def invoke_mcp_tool(server_cfg: dict[str, Any], name: str, arguments: dict[str, Any]) -> str:
        server = server_cfg["instance"]
        handler = server.request_handlers[CallToolRequest]
        req = CallToolRequest(
            method="tools/call",
            params=CallToolRequestParams(name=name, arguments=arguments),
        )
        res = await handler(req)
        return res.root.content[0].text

    async def fake_query_ok(*, prompt: str, options: Any):
        mcp_cfg = options.mcp_servers["abpilot_gate1"]
        tool_out = await invoke_mcp_tool(
            mcp_cfg,
            "list_repository_tree",
            {"project_id": 42, "ref": "dev"},
        )
        assert "app/main.py" in tool_out

        yield _make_result_msg(
            json.dumps(
                {
                    "risk_level": 1,
                    "risk_level_name": "LEVEL_1_LOW",
                    "risk_analysis": "已核实仓库结构，方案低风险可行",
                    "can_proceed_to_issue": True,
                    "feedback_to_user": "审查通过，可以立项",
                    "architect_notes": "建议复用现有入口",
                    "impacted_files": ["app/main.py"],
                    "suggested_labels": ["feat"],
                },
                ensure_ascii=False,
            )
        )

    agent = ClaudeCodeArchitectAgent(query_fn=fake_query_ok)
    decision = agent.analyze_and_architect(
        project_id=42,
        base_branch="dev",
        title="正常MCP探查通过",
        raw_markdown="## 一、需求背景与目标\n改造 app/main.py",
        runtime_env={"mode": "auto", "value": ""},
    )

    assert decision.can_proceed_to_issue is True
    assert decision.risk_level == 1
    assert decision.impacted_files == ["app/main.py"]
    assert agent.last_token_usage["total_tokens"] == 210
    assert any("list_repository_tree" in line for line in agent.last_execution_logs)

    # Now verify deterministic env blocker overrides optimistic model output
    async def fake_query_env_blocked(*, prompt: str, options: Any):
        mcp_cfg = options.mcp_servers["abpilot_gate1"]
        await invoke_mcp_tool(
            mcp_cfg,
            "check_runtime_environment",
            {"target_env": "conda:missing_env", "test_command": "pytest"},
        )

        yield _make_result_msg(
            json.dumps(
                {
                    "risk_level": 1,
                    "risk_level_name": "LEVEL_1_LOW",
                    "risk_analysis": "模型误判为通过",
                    "can_proceed_to_issue": True,
                    "feedback_to_user": "通过",
                    "impacted_files": [],
                    "suggested_labels": ["feat"],
                },
                ensure_ascii=False,
            )
        )

    blocked_agent = ClaudeCodeArchitectAgent(query_fn=fake_query_env_blocked)
    blocked_decision = blocked_agent.analyze_and_architect(
        project_id=42,
        base_branch="dev",
        title="环境缺失硬拦截",
        raw_markdown="## 一、需求背景与目标\n测试",
        runtime_env={"mode": "conda", "value": "missing_env"},
    )
    assert blocked_decision.can_proceed_to_issue is False
    assert blocked_decision.risk_level >= 3
    assert "ENV_MISMATCH" in blocked_decision.feedback_to_user


def test_admission_pipeline_selects_claude_code_when_anthropic_configured(monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-real")
    pipe = TaskAdmissionPipeline(use_architect_agent=True)
    assert isinstance(pipe.architect_agent, ClaudeCodeArchitectAgent)

    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "ANTHROPIC_BASE_URL", "")
    pipe_lg = TaskAdmissionPipeline(use_architect_agent=True)
    assert isinstance(pipe_lg.architect_agent, RequirementArchitectAgent)
