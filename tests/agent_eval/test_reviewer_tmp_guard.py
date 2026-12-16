import json

from langchain_core.messages import AIMessage

from app.agents.coder.context.token_manager import TokenTracker
from app.agents.coder.nodes.reviewer import _find_suspect_temp_files, reviewer_node


def test_find_suspect_temp_files_detects_scripts_and_batch_artifacts_without_false_positive():
    task_md = """# 需求
## 2. 修改方案
生成正式产物 `eval_out/summary.csv` 与校验脚本 `verify_schema.py`。
"""
    changed = [
        "src/core.py",
        "eval_out/summary.csv",          # Task.md 明确要求，不应误杀
        "scripts/verify_schema.py",      # Task.md 明确要求，不应误杀
        "tests/fixtures/sample_0.json",  # 测试夹具目录，不应误杀
        "debug_probe.py",                # 未要求临时调试脚本
        "run_tests.sh",                  # 未要求临时运行脚本
        "tmp/scratch_1.csv",             # tmp 目录下未要求产物
        "out/batch_0.csv",               # 大批量未要求评测数据产物 (>=5)
        "out/batch_1.csv",
        "out/batch_2.csv",
        "out/batch_3.csv",
        "out/batch_4.csv",
    ]
    suspects = _find_suspect_temp_files(changed, task_md)

    assert "src/core.py" not in suspects
    assert "eval_out/summary.csv" not in suspects
    assert "scripts/verify_schema.py" not in suspects
    assert "tests/fixtures/sample_0.json" not in suspects

    assert "debug_probe.py" in suspects
    assert "run_tests.sh" in suspects
    assert "tmp/scratch_1.csv" in suspects
    for i in range(5):
        assert f"out/batch_{i}.csv" in suspects


def test_reviewer_reject_appends_tmp_migration_guidance_when_dirty_files_present():
    seen_prompt: list[str] = []

    class _RejectWithoutTmpHintLLM:
        def invoke(self, msgs, **kwargs):
            seen_prompt.append(str(msgs[1].content))
            return AIMessage(content=json.dumps({
                "passed": False,
                "report": "REJECT: 工作区存在未要求的临时文件 debug_eval.py",
            }, ensure_ascii=False))

    out = reviewer_node(
        state={
            "task_markdown": "# 需求\n修改 src/app.py",
            "diff_patch": "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-a=1\n+a=2\n",
            "changed_files": ["src/app.py", "debug_eval.py", "tmp/eval_out/res.csv"],
            "test_output": "1 passed",
        },
        llm=_RejectWithoutTmpHintLLM(),
        token_tracker=TokenTracker(),
    )

    assert out["review_passed"] is False
    assert "/tmp/" in seen_prompt[0]
    assert "worktree 移除" in seen_prompt[0]
    assert "/tmp/" in out["review_report"]
    assert "worktree 中移除" in out["review_report"]
    assert "debug_eval.py" in out["review_report"]
