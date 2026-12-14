from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.agents.coder.context.compactor import (
    compact_messages,
    compact_working_memory,
    needs_compaction,
    prune_old_tool_outputs,
)
from app.agents.coder.context.token_manager import TokenTracker


def test_token_tracker_accumulates_usage():
    tracker = TokenTracker()
    msg1 = AIMessage(content="ok", usage_metadata={"input_tokens": 100, "output_tokens": 50, "total_tokens": 150})
    msg2 = AIMessage(content="ok2", usage_metadata={"input_tokens": 200, "output_tokens": 80, "total_tokens": 280})
    tracker.record_usage([msg1, msg2])
    assert tracker.prompt_tokens == 300
    assert tracker.completion_tokens == 130
    assert tracker.total_tokens == 430
    assert not tracker.is_over_budget(500)
    assert tracker.is_over_budget(400)


def test_needs_compaction_threshold():
    big_text = "A" * 3000  # ~1000 tokens
    msgs = [HumanMessage(content=big_text)]
    assert needs_compaction(msgs, context_window=1200) is True
    assert needs_compaction(msgs, context_window=10000) is False


def test_prune_old_tool_outputs_replaces_long_early_outputs():
    long_output = "\n".join(f"line {i}" for i in range(200))
    msgs = [
        HumanMessage(content="fix bug"),
        ToolMessage(content=long_output, tool_call_id="t1"),
        HumanMessage(content="next"),
        AIMessage(content="thinking"),
        ToolMessage(content="short ok", tool_call_id="t2"),
        AIMessage(content="done"),
        HumanMessage(content="verify"),
        AIMessage(content="checked"),
        ToolMessage(content=long_output, tool_call_id="t3"),
    ]
    pruned = prune_old_tool_outputs(msgs, keep_recent=6, max_lines=150)
    assert "已压缩早期工具输出" in pruned[1].content
    # 最近 6 条内的长输出保留原样
    assert pruned[-1].content == long_output


def test_compact_messages_two_step_with_mock_llm():
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(
        content="① 已确认目录与文件\n- app/calc.py\n\n② 已改符号与最新 git diff 摘要\n- add()\n\n③ 已跑测试与失败根因\n- pytest pass\n\n④ 禁止重踩的坑\n- 无"
    )

    long_output = "\n".join(f"log line {i} " + ("x" * 40) for i in range(200))
    msgs = [
        SystemMessage(content="system prompt"),
        HumanMessage(content="task description " + ("y" * 2000)),
        AIMessage(content="plan " + ("z" * 2000)),
        ToolMessage(content=long_output, tool_call_id="t1"),
        HumanMessage(content="recent 1"),
        AIMessage(content="recent 2"),
        ToolMessage(content="recent 3", tool_call_id="t2"),
        AIMessage(content="recent 4"),
    ]

    compacted, summary = compact_messages(
        mock_llm,
        msgs,
        diff_patch="diff --git a/calc.py b/calc.py",
        last_test_output="1 failed",
        context_window=1000,
    )
    assert "已确认目录与文件" in summary
    assert len(compacted) < len(msgs)
    assert compacted[0].content == "system prompt"
    assert "上下文压缩工作记忆" in compacted[1].content


def test_compact_working_memory_fallback_without_llm():
    summary = compact_working_memory(None, [HumanMessage(content="hi")], diff_patch="diff a/x", last_test_output="err")
    assert "① 已确认目录与文件" in summary
    assert "④ 禁止重踩的坑" in summary
