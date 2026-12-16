from __future__ import annotations

import subprocess
from pathlib import Path

from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock

from app.agents.coder.claude_code_runner import (
    ClaudeCodeRunner,
    _is_dangerous_bash_command,
    build_coder_prompt,
    build_sdk_env,
    check_tool_boundary,
    resolve_anthropic_config,
)
from app.agents.coder.runner import get_coder_runner
from app.agents.coder.schemas import CoderStatus
from app.core.config import settings


def _init_temp_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "wt"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    (repo / "app.py").write_text("def hello():\n    return 'old'\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


def test_resolve_anthropic_config_explicit_and_fallback(monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_BASE_URL", "https://token-plan-cn.xiaomimimo.com/anthropic")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-anth")
    monkeypatch.setattr(settings, "ANTHROPIC_MODEL", "mimo-v2.6-flash")
    monkeypatch.setattr(settings, "LLM_BASE_URL", "https://api.deepseek.com/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "sk-oai")
    monkeypatch.setattr(settings, "LLM_MODEL", "deepseek-chat")

    url, key, model = resolve_anthropic_config()
    assert url == "https://token-plan-cn.xiaomimimo.com/anthropic"
    assert key == "sk-anth"
    assert model == "mimo-v2.6-flash"

    monkeypatch.setattr(settings, "ANTHROPIC_BASE_URL", "")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "ANTHROPIC_MODEL", "")
    monkeypatch.setattr(settings, "LLM_BASE_URL", "https://token-plan-cn.xiaomimimo.com/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "sk-mimo-test")
    monkeypatch.setattr(settings, "LLM_MODEL", "mimo-v2.6-flash")

    url2, key2, model2 = resolve_anthropic_config()
    assert url2 == "https://token-plan-cn.xiaomimimo.com/anthropic"
    assert key2 == "sk-mimo-test"
    assert model2 == "mimo-v2.6-flash"


def test_build_sdk_env_and_prompt():
    env = build_sdk_env("https://example.com/anthropic", "secret-key", "qwen3-coder")
    assert env["ANTHROPIC_BASE_URL"] == "https://example.com/anthropic"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "secret-key"
    assert env["ANTHROPIC_MODEL"] == "qwen3-coder"
    assert env["ANTHROPIC_DEFAULT_SONNET_MODEL"] == "qwen3-coder"

    prompt = build_coder_prompt(
        "## 需求\n修改 hello",
        evaluation_result={"suggested_commands": ["pytest -q"], "missing_runtime": True},
        human_guidance="请保持向后兼容",
        compacted_memory="上轮已定位 app.py",
    )
    assert "修改 hello" in prompt
    assert "pytest -q" in prompt
    assert "上轮已定位 app.py" in prompt
    assert "请保持向后兼容" in prompt


def test_dangerous_bash_guard():
    assert _is_dangerous_bash_command("git push origin main") is not None
    assert _is_dangerous_bash_command("git commit -m 'bad'") is not None
    assert _is_dangerous_bash_command("git reset --hard HEAD~1") is not None
    assert _is_dangerous_bash_command("rm -rf /etc") is not None
    assert _is_dangerous_bash_command("cat ../secret.env") is not None
    assert _is_dangerous_bash_command("ls -la /data/run-test") is not None
    assert _is_dangerous_bash_command("cd /data/run-test && grep '^>' huge.fa") is not None
    assert _is_dangerous_bash_command("pytest -q tests/") is None
    assert _is_dangerous_bash_command("docker run --rm -v $(pwd)/crates:/workspace rust-builder:centos7 cargo test") is None


def test_check_tool_boundary_locks_worktree(tmp_path: Path):
    wt = tmp_path / "wt"
    wt.mkdir()
    outside = tmp_path / "outside.txt"
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    assert check_tool_boundary("Write", {"file_path": str(wt / "src/a.py")}, wt) is None
    assert check_tool_boundary("Edit", {"file_path": "../outside.txt"}, wt) is not None
    assert check_tool_boundary("Write", {"file_path": str(outside)}, wt) is not None
    assert check_tool_boundary("Read", {"file_path": str(outside)}, wt) is not None
    assert check_tool_boundary("Read", {"file_path": str(data_dir / "sample.csv")}, wt, extra_read_roots=(data_dir,)) is None
    assert check_tool_boundary("Write", {"file_path": str(data_dir / "sample.csv")}, wt, extra_read_roots=(data_dir,)) is not None
    assert check_tool_boundary("Glob", {"pattern": "**/*", "path": str(data_dir)}, wt, extra_read_roots=(data_dir,)) is not None


def test_get_coder_runner_auto_and_explicit(monkeypatch):
    from app.agents.coder.runner import DeepAgentsLangGraphRunner

    assert isinstance(get_coder_runner("claude_code"), ClaudeCodeRunner)
    assert isinstance(get_coder_runner("langgraph"), DeepAgentsLangGraphRunner)

    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "ANTHROPIC_BASE_URL", "")
    assert isinstance(get_coder_runner(), DeepAgentsLangGraphRunner)

    monkeypatch.setattr(settings, "ANTHROPIC_BASE_URL", "https://token-plan-cn.xiaomimimo.com/anthropic")
    assert isinstance(get_coder_runner(), ClaudeCodeRunner)


def test_claude_code_runner_success_with_diff(tmp_path: Path):
    repo = _init_temp_git_repo(tmp_path)
    logs: list[str] = []

    async def fake_query(*, prompt: str, options):
        (repo / "app.py").write_text("def hello():\n    return 'new'\n", encoding="utf-8")
        yield AssistantMessage(
            content=[
                ToolUseBlock(id="1", name="Edit", input={"file_path": "app.py"}),
                TextBlock(text="已完成修改并通过测试"),
            ],
            model="mimo-v2.6-flash",
        )
        yield ResultMessage(
            subtype="success",
            duration_ms=100,
            duration_api_ms=80,
            is_error=False,
            num_turns=2,
            session_id="sess-1",
            usage={"input_tokens": 120, "cache_read_input_tokens": 30, "output_tokens": 40},
            result="已完成修改并通过测试",
        )

    runner = ClaudeCodeRunner(
        base_url="https://token-plan-cn.xiaomimimo.com/anthropic",
        api_key="sk-test-valid",
        model="mimo-v2.6-flash",
        query_fn=fake_query,
    )
    res = runner.run(repo, "# 任务\n更新 hello 返回值", log_callback=logs.append)

    assert res.status == CoderStatus.SUCCESS
    assert res.changed_files == ["app.py"]
    assert "+    return 'new'" in res.diff_patch
    assert res.loop_count == 2
    assert res.token_usage["total_tokens"] == 190
    assert res.eval_metrics["claude_session_id"] == "sess-1"
    assert "[CLAUDE_SESSION_ID:sess-1]" in res.compacted_memory
    assert any("工具调用: Edit" in line for line in logs)

    captured_options = {}

    async def resume_query(*, prompt: str, options):
        captured_options["resume"] = options.resume
        yield ResultMessage(
            subtype="success",
            duration_ms=10,
            duration_api_ms=10,
            is_error=False,
            num_turns=1,
            session_id="sess-1",
            usage={"input_tokens": 10, "output_tokens": 5},
            result="续跑完成",
        )

    runner2 = ClaudeCodeRunner(api_key="sk-test-valid", model="mimo-v2.6-flash", query_fn=resume_query)
    runner2.run(repo, "# 任务", compacted_memory=res.compacted_memory)
    assert captured_options["resume"] == "sess-1"


def test_claude_code_runner_no_changes_needs_human(tmp_path: Path):
    repo = _init_temp_git_repo(tmp_path)

    async def fake_query(*, prompt: str, options):
        yield ResultMessage(
            subtype="success",
            duration_ms=50,
            duration_api_ms=40,
            is_error=False,
            num_turns=1,
            session_id="sess-2",
            usage={"input_tokens": 10, "output_tokens": 5},
            result="无需修改",
        )

    runner = ClaudeCodeRunner(api_key="sk-test-valid", model="mimo-v2.6-flash", query_fn=fake_query)
    res = runner.run(repo, "# 任务\n空任务")
    assert res.status == CoderStatus.NEEDS_HUMAN
    assert "未产生任何有效代码变更" in res.escalation_reason


def test_claude_code_runner_cancel_and_missing_key(tmp_path: Path):
    repo = _init_temp_git_repo(tmp_path)

    runner_no_key = ClaudeCodeRunner(api_key="placeholder_key", model="mimo-v2.6-flash")
    res_no_key = runner_no_key.run(repo, "# 任务")
    assert res_no_key.status == CoderStatus.FAILED

    async def fake_query(*, prompt: str, options):
        yield AssistantMessage(content=[TextBlock(text="开始")], model="mimo-v2.6-flash")

    runner = ClaudeCodeRunner(api_key="sk-test-valid", model="mimo-v2.6-flash", query_fn=fake_query)
    res_cancel = runner.run(repo, "# 任务", cancel_checker=lambda: True)
    assert res_cancel.status == CoderStatus.FAILED
    assert "取消" in res_cancel.summary


def test_create_chat_llm_auto_detects_anthropic_and_openai():
    from langchain_anthropic import ChatAnthropic
    from langchain_openai import ChatOpenAI
    from app.core.llm import create_chat_llm

    anth_llm = create_chat_llm(
        base_url="https://token-plan-cn.xiaomimimo.com/anthropic",
        api_key="sk-test",
        model="mimo-v2.6-flash",
    )
    assert isinstance(anth_llm, ChatAnthropic)

    oai_llm = create_chat_llm(
        base_url="https://token-plan-cn.xiaomimimo.com/v1",
        api_key="sk-test",
        model="mimo-v2.6-flash",
    )
    assert isinstance(oai_llm, ChatOpenAI)
