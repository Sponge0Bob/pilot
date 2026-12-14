"""
run_live_eval.py - Phase 3 端到端真实 Worktree + DeepAgentsLangGraphRunner 模拟演练脚本
用法：
    uv run python tests/agent_eval/run_live_eval.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from langchain_core.messages import AIMessage

from app.agents.coder.runner import DeepAgentsLangGraphRunner
from app.agents.coder.schemas import CoderStatus
from app.core.config import settings
from app.worktree.manager import WorktreeManager

TASK_MD = """# 修复折扣计算函数 Bug

## 1. 需求背景
`pricing.py` 中的 `apply_discount(price, rate)` 错误地将折扣加上去而不是减去。

## 2. 修改方案
修改 `pricing.py` 中的 `apply_discount` 为 `round(price * (1 - rate), 2)`。

## 3. 测试运行与验证路径
```bash
pytest -q
```

## 4. 验收标准
- `apply_discount(100, 0.2) == 80.0`
- `pytest -q` 全部通过
"""


def _setup_demo_bare_repo(tmp_path: Path) -> Path:
    remote_bare = tmp_path / "remote_demo.git"
    subprocess.run(["git", "init", "--bare", str(remote_bare)], check=True, capture_output=True)

    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", str(remote_bare), str(seed)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(seed), "config", "user.name", "Seed"], check=True)
    subprocess.run(["git", "-C", str(seed), "config", "user.email", "seed@example.com"], check=True)
    subprocess.run(["git", "-C", str(seed), "checkout", "-b", "dev"], check=True, capture_output=True)

    (seed / "pricing.py").write_text(
        "def apply_discount(price: float, rate: float) -> float:\n"
        "    return round(price * (1 + rate), 2)\n",
        encoding="utf-8",
    )
    (seed / "test_pricing.py").write_text(
        "from pricing import apply_discount\n\n"
        "def test_apply_discount():\n"
        "    assert apply_discount(100, 0.2) == 80.0\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(seed), "add", "."], check=True)
    subprocess.run(["git", "-C", str(seed), "commit", "-m", "init buggy pricing"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(seed), "push", "-u", "origin", "dev"], check=True, capture_output=True)
    return remote_bare


def main() -> None:
    has_real_key = bool(settings.LLM_API_KEY and "placeholder" not in settings.LLM_API_KEY)
    print(f"=== ab-pilot Phase 3 端到端演练 (REAL_LLM={has_real_key}) ===")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        remote_bare = _setup_demo_bare_repo(tmp_path)
        manager = WorktreeManager(base_dir=tmp_path / "worktrees")

        wt_path = manager.create_worktree(
            task_id="live-eval-001",
            project_id=101,
            clone_url=str(remote_bare),
            base_branch="dev",
            branch_name="feat/live-eval-discount",
        )
        print(f"[1] 已创建隔离 Worktree: {wt_path}")

        if has_real_key:
            runner = DeepAgentsLangGraphRunner()
        else:
            print("[提示] 未检测到真实 LLM_API_KEY，启用确定性离线演练桩验证完整链路。")

            class _DemoLLM:
                def __init__(self):
                    self.n = 0

                def invoke(self, msgs, **kwargs):
                    self.n += 1
                    if self.n == 1:
                        return AIMessage(content=json.dumps({"complexity": "simple", "needs_human": False, "plan_summary": "fix discount"}))
                    return AIMessage(content=json.dumps({"passed": True, "report": "PASS: 折扣公式与测试均已验证"}))

            def _demo_agent_factory(model=None, tools=None, system_prompt=None, backend=None):
                class _Agent:
                    def invoke(self, inp, config=None):
                        backend.edit("pricing.py", "1 + rate", "1 - rate")
                        ex = backend.execute("pytest -q")
                        assert ex.exit_code == 0, ex.output
                        return {"messages": [AIMessage(content="fixed", usage_metadata={"input_tokens": 120, "output_tokens": 40, "total_tokens": 160})]}

                return _Agent()

            runner = DeepAgentsLangGraphRunner(llm=_DemoLLM(), agent_factory=_demo_agent_factory)

        result = runner.run(
            wt_path,
            TASK_MD,
            log_callback=lambda line: print(f"  {line}"),
        )

        print("\n[2] 执行结果:")
        print(f"  status       : {result.status.value}")
        print(f"  changed_files: {result.changed_files}")
        print(f"  loop_count   : {result.loop_count}")
        print(f"  is_draft_mr  : {result.is_draft_mr}")
        print(f"  token_usage  : {result.token_usage}")
        print(f"  review_report: {result.review_report}")
        print(f"\n[3] 真实 git diff:\n{result.diff_patch}")

        manager.cleanup_worktree(wt_path, project_id=101, branch_name="feat/live-eval-discount")
        print(f"[4] 清理完成，worktree 仍存在? {wt_path.exists()}")
        assert result.status == CoderStatus.SUCCESS, f"演练未成功: {result.summary}"
        assert not wt_path.exists()
        print("=== 演练全部通过 ===")


if __name__ == "__main__":
    main()
