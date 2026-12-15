import json
import subprocess
from pathlib import Path

from langchain_core.messages import AIMessage

from app.agents.coder.runner import DeepAgentsLangGraphRunner
from app.agents.coder.schemas import CoderStatus


def _init_git_repo(repo_dir: Path, files: dict[str, str]) -> None:
    subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "t@example.com"], check=True)
    for rel, content in files.items():
        p = repo_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True)


class _ScriptedLLM:
    """按调用顺序返回预设 JSON 响应的离线 Mock LLM"""

    def __init__(self, responses: list[str]):
        self._responses = list(responses)
        self.calls = 0

    def invoke(self, messages, **kwargs):
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        return AIMessage(
            content=self._responses[idx],
            usage_metadata={"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
        )


def _make_fake_agent_factory(actions):
    """每次 deep_agent.invoke 时依次执行 actions[call_idx](backend)"""
    call_state = {"idx": 0}

    def factory(model=None, tools=None, system_prompt=None, backend=None):
        class _FakeAgent:
            def invoke(self, inp, config=None):
                i = min(call_state["idx"], len(actions) - 1)
                call_state["idx"] += 1
                actions[i](backend)
                return {
                    "messages": [
                        AIMessage(
                            content="edited",
                            usage_metadata={"input_tokens": 200, "output_tokens": 80, "total_tokens": 280},
                        )
                    ]
                }

        return _FakeAgent()

    return factory


TASK_MD = """# 修复加法函数
## 1. 需求背景
calc.py 中 add 函数写成了减法。
## 2. 修改方案
修改 calc.py。
## 3. 测试运行与验证路径
```bash
pytest -q
```
## 4. 验收标准
add(2, 3) == 5
"""


def test_coder_graph_one_shot_success(tmp_path: Path):
    _init_git_repo(
        tmp_path,
        {
            "calc.py": "def add(a, b):\n    return a - b\n",
            "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        },
    )

    llm = _ScriptedLLM([
        json.dumps({"complexity": "simple", "needs_human": False, "plan_summary": "fix add"}),
        json.dumps({"passed": True, "report": "PASS: 逻辑正确且测试全过"}),
    ])
    factory = _make_fake_agent_factory([
        lambda b: b.edit("calc.py", "return a - b", "return a + b"),
    ])

    runner = DeepAgentsLangGraphRunner(llm=llm, agent_factory=factory)
    res = runner.run(tmp_path, TASK_MD)
    assert res.status == CoderStatus.SUCCESS
    assert res.is_draft_mr is False
    assert "calc.py" in res.changed_files
    assert res.token_usage["total_tokens"] > 0


def test_coder_graph_self_heal_after_test_failure(tmp_path: Path):
    _init_git_repo(
        tmp_path,
        {
            "calc.py": "def add(a, b):\n    return a - b\n",
            "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        },
    )

    llm = _ScriptedLLM([
        json.dumps({"complexity": "simple", "needs_human": False, "plan_summary": "fix add"}),
        json.dumps({"root_cause": "still wrong", "next_strategy": "change to a + b", "needs_human": False}),
        json.dumps({"passed": True, "report": "PASS: 第2轮修复通过"}),
    ])
    factory = _make_fake_agent_factory([
        lambda b: b.edit("calc.py", "return a - b", "return a * b"),  # 第1轮改错
        lambda b: b.edit("calc.py", "return a * b", "return a + b"),  # 第2轮自愈
    ])

    runner = DeepAgentsLangGraphRunner(llm=llm, agent_factory=factory)
    res = runner.run(tmp_path, TASK_MD)
    assert res.status == CoderStatus.SUCCESS
    assert res.loop_count == 1


def test_coder_graph_review_reject_then_fix(tmp_path: Path):
    _init_git_repo(
        tmp_path,
        {
            "calc.py": "def add(a, b):\n    return a - b\n",
            "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        },
    )

    llm = _ScriptedLLM([
        json.dumps({"complexity": "simple", "needs_human": False, "plan_summary": "fix add"}),
        json.dumps({"passed": False, "report": "REJECT: 缺少类型注解"}),
        json.dumps({"root_cause": "missing type hints", "next_strategy": "add int type hints", "needs_human": False}),
        json.dumps({"passed": True, "report": "PASS: 已补全类型注解"}),
    ])
    factory = _make_fake_agent_factory([
        lambda b: b.edit("calc.py", "return a - b", "return a + b"),
        lambda b: b.write("calc.py", "def add(a: int, b: int) -> int:\n    return a + b\n"),
    ])

    runner = DeepAgentsLangGraphRunner(llm=llm, agent_factory=factory)
    res = runner.run(tmp_path, TASK_MD)
    assert res.status == CoderStatus.SUCCESS
    assert res.loop_count == 1
    assert "PASS" in res.review_report


def test_coder_graph_planner_escalates_needs_human(tmp_path: Path):
    _init_git_repo(tmp_path, {"README.md": "# demo\n"})
    llm = _ScriptedLLM([
        json.dumps({
            "complexity": "complex",
            "needs_human": True,
            "escalation_reason": "缺少数据库表结构定义",
            "plan_summary": "",
        }),
    ])
    runner = DeepAgentsLangGraphRunner(llm=llm)
    res = runner.run(tmp_path, TASK_MD)
    assert res.status == CoderStatus.NEEDS_HUMAN
    assert "数据库表结构" in res.escalation_reason


def test_coder_graph_missing_runtime_downgrades_to_draft_mr(tmp_path: Path):
    _init_git_repo(tmp_path, {"app.py": "def hello():\n    return 'world'\n"})
    task_missing_env = """# 任务
## 3. 测试运行与验证路径
```bash
nonexistent_test_runner_xyz --all
```
"""
    llm = _ScriptedLLM([
        json.dumps({"complexity": "simple", "needs_human": False, "plan_summary": "update app"}),
        json.dumps({"root_cause": "missing runner", "next_strategy": "probe uv/conda/nvm", "needs_human": False}),
        json.dumps({"passed": True, "report": "PASS: 静态语法与逻辑走查通过"}),
    ])
    factory = _make_fake_agent_factory([
        lambda b: b.edit("app.py", "'world'", "'ab-pilot'"),
        lambda b: None,
    ])

    runner = DeepAgentsLangGraphRunner(llm=llm, agent_factory=factory)
    res = runner.run(tmp_path, task_missing_env)
    assert res.status == CoderStatus.SUCCESS
    assert res.is_draft_mr is True
    assert res.loop_count == 1


def test_coder_graph_cancel_checker(tmp_path: Path):
    _init_git_repo(tmp_path, {"app.py": "x = 1\n"})
    llm = _ScriptedLLM([
        json.dumps({"complexity": "simple", "needs_human": False, "plan_summary": "edit"}),
    ])
    runner = DeepAgentsLangGraphRunner(llm=llm)
    res = runner.run(tmp_path, TASK_MD, cancel_checker=lambda: True)
    assert res.status == CoderStatus.FAILED
    assert "中止" in res.summary


def test_planner_difficulty_score_1_and_5_profiles():
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.nodes.planner import planner_node

    llm_1 = _ScriptedLLM([json.dumps({"difficulty_score": 1, "needs_human": False, "plan_summary": "typo"})])
    out1 = planner_node({"task_markdown": "fix typo"}, llm=llm_1, token_tracker=TokenTracker())
    assert out1["difficulty_score"] == 1
    assert out1["max_loops"] == 8
    assert out1["recursion_limit"] == 100

    llm_5 = _ScriptedLLM([json.dumps({"difficulty_score": 5, "needs_human": False, "plan_summary": "arch"})])
    out5 = planner_node({"task_markdown": "migrate arch"}, llm=llm_5, token_tracker=TokenTracker())
    assert out5["difficulty_score"] == 5
    assert out5["max_loops"] == 30
    assert out5["recursion_limit"] == 260


def test_test_runner_does_not_false_positive_on_404_or_version_error(tmp_path: Path):
    from app.agents.coder.nodes.test_runner import test_runner_node

    _init_git_repo(
        tmp_path,
        {
            "test_api.py": "def test_fail():\n    raise AssertionError('404 Not Found: version mismatch')\n",
        },
    )
    out = test_runner_node({
        "worktree_path": str(tmp_path),
        "task_markdown": "## 3. 测试\n```bash\npytest -q\n```\n",
        "env_probe_attempted": True,
    })
    assert out["test_passed"] is False
    assert out["is_draft_mr"] is False
    assert out["env_issue"] is False


def test_compute_eval_metrics_and_test_runner_merges_commands(tmp_path: Path):
    from langchain_core.messages import ToolMessage
    from app.agents.coder.nodes.coder_node import _compute_eval_metrics
    from app.agents.coder.nodes.test_runner import test_runner_node

    msgs = [
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"file_path": "a.py"}, "id": "1"}]),
        ToolMessage(content="code", tool_call_id="1", name="read_file"),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"file_path": "./a.py"}, "id": "2"}]),
        ToolMessage(content="code", tool_call_id="2", name="read_file"),
        AIMessage(content="", tool_calls=[{"name": "edit_file", "args": {"file_path": "a.py"}, "id": "3"}]),
        ToolMessage(content="ok", tool_call_id="3", name="edit_file"),
        AIMessage(content="", tool_calls=[{"name": "execute", "args": {"command": "pytest -q"}, "id": "4"}]),
        ToolMessage(content="exit_code=1 failed", tool_call_id="4", name="execute"),
    ]
    metrics, read_files = _compute_eval_metrics(msgs, ["pytest -q"])
    assert metrics["explored_before_edit"] is True
    assert metrics["duplicate_read_count"] == 1
    assert metrics["verified_after_last_edit"] is True
    assert metrics["tool_calls_total"] == 4
    assert metrics["tool_error_count"] == 1
    assert metrics["declared_commands_count"] == 1
    assert read_files == ["a.py"]

    _init_git_repo(
        tmp_path,
        {
            "test_full.py": "def test_full_regression():\n    assert False\n",
            "test_sub.py": "def test_sub_only():\n    assert True\n",
        },
    )
    out = test_runner_node({
        "worktree_path": str(tmp_path),
        "task_markdown": "## 3. 测试\n```bash\npytest test_full.py -q\n```\n",
        "declared_test_commands": ["pytest test_sub.py -q"],
    })
    # 即使 Coder 只声明了 test_sub.py，test_runner 仍必须执行任务书要求的 test_full.py
    assert out["test_passed"] is False
    assert "test_full.py" in out["test_output"]


def test_coder_node_breaks_repeat_verification_loop(tmp_path: Path):
    """回归验证：当模型在 declare_verification_commands 后不断微调 tail/grep 重跑测试时，自动熔断收口"""
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.nodes.coder_node import coder_node
    from app.agents.coder.sandbox_backend import WorktreeSandboxBackend

    wt = tmp_path
    _init_git_repo(wt, {"calc.py": "def add(a, b):\n    return a + b\n"})
    streamed_steps = []

    def _looping_factory(model=None, tools=None, system_prompt=None, backend=None):
        class _StreamingAgent:
            def stream(self, inp, config=None, stream_mode="updates"):
                cmds = [
                    AIMessage(content="", tool_calls=[{"name": "execute", "args": {"command": "uv run python manage.py test app.web"}, "id": "e1"}]),
                    AIMessage(content="", tool_calls=[{"name": "declare_verification_commands", "args": {"commands": ["uv run python manage.py test app.web"]}, "id": "d1"}]),
                    AIMessage(content="", tool_calls=[{"name": "execute", "args": {"command": "uv run python manage.py test app.web | tail -3"}, "id": "e2"}]),
                    AIMessage(content="", tool_calls=[{"name": "declare_verification_commands", "args": {"commands": ["uv run python manage.py test app.web"]}, "id": "d2"}]),
                    AIMessage(content="", tool_calls=[{"name": "execute", "args": {"command": "uv run python manage.py test app.web | grep -c OK"}, "id": "e3"}]),
                ]
                for idx, msg in enumerate(cmds):
                    streamed_steps.append(idx)
                    yield {"agent": {"messages": [msg]}}

        return _StreamingAgent()

    out = coder_node(
        state={
            "worktree_path": str(wt),
            "task_markdown": "# 测试",
            "repo_context": "",
            "loop_count": 0,
            "max_loops": 8,
            "recursion_limit": 100,
        },
        llm=object(),
        backend=WorktreeSandboxBackend(wt),
        token_tracker=TokenTracker(),
        agent_factory=_looping_factory,
    )
    # 第 3 步（declare=1 且同命令第 2 次 execute）即应熔断退出，不再跑第 4/5 步
    assert len(streamed_steps) == 3
    assert any("自动收口" in ln for ln in out["logs"])


def test_coder_watchdog_covers_duplicate_reads_pingpong_errors_and_cancel(tmp_path: Path):
    """验证 _CoderLoopWatchdog 对路径归一化重复读、编辑乒乓、连续报错及流式中止的全面拦截"""
    from langchain_core.messages import ToolMessage
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.nodes.coder_node import _CoderLoopWatchdog, coder_node
    from app.agents.coder.sandbox_backend import WorktreeSandboxBackend

    # 1. 路径归一化重复读拦截 (./a.py vs a.py)
    wd1 = _CoderLoopWatchdog()
    assert wd1.record_tool_calls([{"name": "read_file", "args": {"file_path": "./a.py"}}]) is None
    assert wd1.record_tool_calls([{"name": "read_file", "args": {"file_path": "a.py"}}]) is None
    assert "重复调用相同工具" in wd1.record_tool_calls([{"name": "read_file", "args": {"file_path": "a.py"}}])

    # 2. 编辑乒乓拦截（同参 edit_file >= 3 次）
    wd2 = _CoderLoopWatchdog()
    edit_tc = [{"name": "edit_file", "args": {"file_path": "a.py", "old_string": "x", "new_string": "y"}}]
    assert wd2.record_tool_calls(edit_tc) is None
    assert wd2.record_tool_calls(edit_tc) is None
    assert "编辑操作重复" in wd2.record_tool_calls(edit_tc)

    # 3. 连续报错空转拦截（>= 5 次，兼容 deepagents 的 Command failed 格式，且 read_file 读到 exit_code=1 不误报）
    wd3 = _CoderLoopWatchdog()
    assert wd3.record_tool_result("def f():\n    return 'exit_code=1'", tool_name="read_file") is None
    assert wd3.consecutive_errors == 0
    for _ in range(4):
        assert wd3.record_tool_result("[Command failed with exit code 1]", tool_name="execute") is None
    assert "连续报错空转" in wd3.record_tool_result("Error: file not found", tool_name="edit_file")

    # 3b. 流式无 id 消息不重复累加，且单轮 Token 超限时实时熔断
    wt_tok = tmp_path / "wt_tok"
    wt_tok.mkdir()
    _init_git_repo(wt_tok, {"calc.py": "def add(a, b):\n    return a + b\n"})
    tok_steps = []

    def _tok_factory(model=None, tools=None, system_prompt=None, backend=None):
        class _TokStream:
            def stream(self, inp, config=None, stream_mode="updates"):
                yield {"agent": {"messages": [AIMessage(content="s1", usage_metadata={"input_tokens": 300_000, "output_tokens": 10, "total_tokens": 300_010})]}}
                tok_steps.append(1)
                yield {"agent": {"messages": [AIMessage(content="s2", usage_metadata={"input_tokens": 300_000, "output_tokens": 10, "total_tokens": 300_010})]}}
                tok_steps.append(2)
                yield {"agent": {"messages": [AIMessage(content="s3", usage_metadata={"input_tokens": 300_000, "output_tokens": 10, "total_tokens": 300_010})]}}
                tok_steps.append(3)

        return _TokStream()

    tok_tracker = TokenTracker()
    out_tok = coder_node(
        state={"worktree_path": str(wt_tok), "task_markdown": "# T", "repo_context": ""},
        llm=object(),
        backend=WorktreeSandboxBackend(wt_tok),
        token_tracker=tok_tracker,
        agent_factory=_tok_factory,
    )
    # 若 MAX_TASK_TOKENS=10M，单轮上限=2.5M；但即使在 id=None 时也绝不重复翻倍计数（每条只算 300_010）
    assert tok_tracker.total_tokens == 900_030
    assert len(tok_steps) == 3
    assert out_tok["token_usage"]["total_tokens"] == 900_030

    # 4. 流式过程中触发 cancel_checker 立即安全退出
    wt = tmp_path / "wt_cancel"
    wt.mkdir()
    _init_git_repo(wt, {"calc.py": "def add(a, b):\n    return a + b\n"})
    calls = {"n": 0}

    def _cancel_factory(model=None, tools=None, system_prompt=None, backend=None):
        class _StreamAgent:
            def stream(self, inp, config=None, stream_mode="updates"):
                yield {"agent": {"messages": [AIMessage(content="step1")]}}
                yield {"agent": {"messages": [ToolMessage(content="ok", tool_call_id="1")]}}

        return _StreamAgent()

    def _cancel_after_one():
        calls["n"] += 1
        return calls["n"] >= 3  # 1: 入口检查, 2: 第1个chunk, 3: 第2个chunk触发中止

    out = coder_node(
        state={"worktree_path": str(wt), "task_markdown": "# T", "repo_context": ""},
        llm=object(),
        backend=WorktreeSandboxBackend(wt),
        token_tracker=TokenTracker(),
        cancel_checker=_cancel_after_one,
        agent_factory=_cancel_factory,
    )
    assert out["status"] == CoderStatus.FAILED.value
    assert "人工中止" in out["summary"]


def test_reviewer_node_recovers_from_empty_thinking_content(tmp_path: Path):
    """回归验证：当 ReviewerAgent 思考模式返回空 content='' 时，强制非思考兜底并成功解析 JSON"""
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.nodes.reviewer import reviewer_node

    class _EmptyThenValidLLM:
        def __init__(self):
            self.calls = 0

        def invoke(self, msgs, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return AIMessage(
                    content="",
                    additional_kwargs={"reasoning_content": "思考完毕，代码和单测都符合要求"},
                )
            return AIMessage(content='{"passed": true, "report": "PASS: 兜底输出成功"}')

    out = reviewer_node(
        state={
            "task_markdown": "# 需求",
            "diff_patch": "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a=1\n+a=2\n",
            "changed_files": ["x.py"],
            "test_output": "Ran 10 tests OK",
        },
        llm=_EmptyThenValidLLM(),
        token_tracker=TokenTracker(),
        backend=None,
    )
    assert out["review_passed"] is True
    assert "兜底输出成功" in out["review_report"]


def test_shared_message_board_thread_safe_and_bounded():
    """验证 SharedMessageBoard 支持并发非阻塞读写、实时日志与消息上限"""
    from concurrent.futures import ThreadPoolExecutor
    from app.agents.coder.nodes.army import SharedMessageBoard

    board_logs: list[str] = []
    board = SharedMessageBoard(max_messages=10, log_cb=board_logs.append)

    def _post(idx: int):
        return board.post(f"w{idx}", "api", f"msg-{idx}")

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_post, range(12)))

    ok_count = sum(1 for r in results if r.get("ok"))
    assert ok_count == 10
    assert len(board.read(since_seq=0, limit=20)) == 10
    assert len(board.read(since_seq=8, limit=20)) == 2
    assert len(board_logs) == 10
    assert all(ln.startswith("[Board]") for ln in board_logs)


def test_worktree_manager_sub_worktree_merge_conflict_and_cleanup(tmp_path: Path):
    """验证子 Worktree 创建、合入、冲突保留与清理"""
    from app.worktree.manager import WorktreeManager

    parent_wt = tmp_path / "task_parent"
    _init_git_repo(parent_wt, {"shared.py": "VAL = 1\n", "a.py": "A = 1\n"})
    mgr = WorktreeManager(base_dir=tmp_path)

    sub_wt1, sub_br1 = mgr.create_sub_worktree(parent_wt, "w1")
    sub_wt2, sub_br2 = mgr.create_sub_worktree(parent_wt, "w2")
    try:
        assert sub_wt1.exists() and sub_wt2.exists()
        (sub_wt1 / "a.py").write_text("A = 2\n", encoding="utf-8")
        (sub_wt1 / "shared.py").write_text("VAL = 10\n", encoding="utf-8")
        mgr.commit_local(sub_wt1, "worker 1")

        (sub_wt2 / "shared.py").write_text("VAL = 20\n", encoding="utf-8")
        mgr.commit_local(sub_wt2, "worker 2")

        ok1, conf1 = mgr.merge_sub_worktree_branch(parent_wt, sub_br1, "merge w1")
        assert ok1 is True and conf1 == []

        ok2, conf2 = mgr.merge_sub_worktree_branch(parent_wt, sub_br2, "merge w2")
        assert ok2 is False
        assert "shared.py" in conf2
        assert "<<<<<<<" in (parent_wt / "shared.py").read_text(encoding="utf-8")
    finally:
        mgr.cleanup_sub_worktree(parent_wt, sub_wt1, sub_br1)
        mgr.cleanup_sub_worktree(parent_wt, sub_wt2, sub_br2)

    assert not sub_wt1.exists()
    assert not sub_wt2.exists()


def test_planner_adaptive_topology_single_vs_parallel():
    """验证 Planner 根据难度与独立子任务数量自适应选择 single 或 parallel"""
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.nodes.planner import planner_node

    class _MockLLM:
        def __init__(self, payload: str):
            self.payload = payload

        def invoke(self, msgs, **kwargs):
            return AIMessage(content=self.payload)

    low_out = planner_node(
        {"task_markdown": "# 小改动", "repo_context": ""},
        llm=_MockLLM('{"difficulty_score": 2, "execution_mode": "parallel", "plan_summary": "小改", "subtasks": [{"id": "w1", "title": "t1"}]}'),
        token_tracker=TokenTracker(),
    )
    assert low_out["execution_mode"] == "single"

    high_payload = json.dumps({
        "difficulty_score": 4,
        "execution_mode": "parallel",
        "plan_summary": "双模块并行开发",
        "shared_contract": "A 暴露 run_a()，B 调用 run_a()",
        "subtasks": [
            {"id": f"w{i}", "title": f"任务{i}", "target_files": [f"f{i}.py"], "goal": f"完成{i}"}
            for i in range(1, 6)
        ],
    }, ensure_ascii=False)
    high_out = planner_node(
        {"task_markdown": "# 复杂改动", "repo_context": ""},
        llm=_MockLLM(high_payload),
        token_tracker=TokenTracker(),
    )
    assert high_out["execution_mode"] == "parallel"
    assert len(high_out["subtasks"]) == 4
    assert "run_a" in high_out["shared_contract"]


def test_army_node_parallel_workers_communicate_and_merge(tmp_path: Path):
    """端到端验证 Level 4 并行军团：Planner -> Army(2 Workers + 公告板通信 + 子Worktree合入) -> TestRunner -> Reviewer"""
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.graph import build_coder_graph
    from app.agents.coder.sandbox_backend import WorktreeSandboxBackend
    from app.worktree.manager import WorktreeManager

    wt = tmp_path / "main_wt"
    _init_git_repo(wt, {
        "test_suite.py": "def test_both():\n    import feat_a, feat_b\n    assert feat_a.A == 1 and feat_b.B == 2\n",
    })
    logs: list[str] = []

    class _GraphLLM:
        def invoke(self, msgs, **kwargs):
            sys_content = str(msgs[0].content)
            if "技术方案规划" in sys_content or "execution_mode" in sys_content:
                return AIMessage(content=json.dumps({
                    "difficulty_score": 4,
                    "execution_mode": "parallel",
                    "plan_summary": "并行开发 feat_a 与 feat_b",
                    "shared_contract": "feat_a.A = 1, feat_b.B = 2",
                    "subtasks": [
                        {"id": "w1", "title": "开发 feat_a", "target_files": ["feat_a.py"], "goal": "创建 feat_a.py"},
                        {"id": "w2", "title": "开发 feat_b", "target_files": ["feat_b.py"], "goal": "创建 feat_b.py"},
                    ],
                }, ensure_ascii=False))
            return AIMessage(content='{"passed": true, "report": "PASS: 并行合入且单测通过"}')

    def _worker_factory(model=None, tools=None, system_prompt=None, backend=None):
        tool_map = {t.name: t for t in (tools or [])}

        class _WorkerAgent:
            def stream(self, inp, config=None, stream_mode="updates"):
                prompt_text = str(inp["messages"][0].content)
                if "w1" in prompt_text:
                    (Path(backend.worktree_root) / "feat_a.py").write_text("A = 1\n", encoding="utf-8")
                    if "post_board_message" in tool_map:
                        tool_map["post_board_message"].invoke({"topic": "api", "content": "feat_a.A 已就绪"})
                    if "declare_verification_commands" in tool_map:
                        tool_map["declare_verification_commands"].invoke({"commands": ["pytest test_suite.py -q"]})
                    yield {"agent": {"messages": [AIMessage(content="w1 完成 feat_a.py")]}}
                else:
                    if "read_board_messages" in tool_map:
                        tool_map["read_board_messages"].invoke({"since_seq": 0})
                    (Path(backend.worktree_root) / "feat_b.py").write_text("B = 2\n", encoding="utf-8")
                    yield {"agent": {"messages": [AIMessage(content="w2 完成 feat_b.py")]}}

        return _WorkerAgent()

    mgr = WorktreeManager(base_dir=tmp_path)
    graph = build_coder_graph(
        llm=_GraphLLM(),
        backend=WorktreeSandboxBackend(wt),
        token_tracker=TokenTracker(),
        log_cb=logs.append,
        agent_factory=_worker_factory,
        worktree_manager=mgr,
    )
    import time
    final_state = graph.invoke({
        "worktree_path": str(wt),
        "task_markdown": "## 1. 需求\n并行新增 feat_a 与 feat_b\n## 3. 测试\n```bash\npytest test_suite.py -q\n```\n",
        "evaluation_result": {},
        "human_guidance": "",
        "start_time": time.time(),
        "max_duration_seconds": 120,
        "loop_count": 0,
        "stagnant_rounds": 0,
        "logs": [],
    })

    assert final_state["status"] == CoderStatus.SUCCESS.value, (final_state.get("summary"), final_state.get("error_message"), logs)
    assert "feat_a.py" in final_state.get("diff_patch", "")
    assert "feat_b.py" in final_state.get("diff_patch", "")
    assert "pytest test_suite.py -q" in (final_state.get("declared_test_commands") or [])
    assert (wt / "feat_a.py").exists() and (wt / "feat_b.py").exists()
    assert not (tmp_path / "main_wt__w1").exists()
    assert not (tmp_path / "main_wt__w2").exists()
    assert any("[Board]" in ln for ln in logs)
    assert any("[Army]" in ln for ln in logs)


def test_coder_node_warns_once_before_hard_stopping_repeated_execute_probe(tmp_path: Path):
    """验证未改代码前连续重复 execute 探测时，先注入警告打回模型改代码，再遇重复才硬熔断"""
    from langchain_core.messages import ToolMessage
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.nodes.coder_node import coder_node
    from app.agents.coder.sandbox_backend import WorktreeSandboxBackend

    wt = tmp_path / "probe_wt"
    _init_git_repo(wt, {"calc.py": "def add(a, b):\n    return a - b\n"})
    stream_calls: list[list[Any]] = []

    def _probe_then_edit_factory(model=None, tools=None, system_prompt=None, backend=None):
        class _ProbeAgent:
            def stream(self, inp, config=None, stream_mode="updates"):
                msgs = list(inp.get("messages") or [])
                stream_calls.append(msgs)
                if len(stream_calls) == 1:
                    for idx in range(1, 5):
                        yield {
                            "agent": {
                                "messages": [
                                    AIMessage(
                                        content="",
                                        tool_calls=[
                                            {
                                                "name": "execute",
                                                "args": {"command": "uv run python -c 'print(1)'"},
                                                "id": f"call_{idx}",
                                            }
                                        ],
                                    )
                                ]
                            }
                        }
                else:
                    # 第二次续跑时，应已收到看门狗 ToolMessage 警告，随后顺利改代码
                    backend.edit("calc.py", "return a - b", "return a + b")
                    yield {"agent": {"messages": [AIMessage(content="已根据警告直接修改 calc.py")]}}

        return _ProbeAgent()

    out = coder_node(
        state={
            "worktree_path": str(wt),
            "task_markdown": "# 修复 add",
            "repo_context": "",
            "loop_count": 0,
            "max_loops": 8,
            "recursion_limit": 80,
        },
        llm=object(),
        backend=WorktreeSandboxBackend(wt),
        token_tracker=TokenTracker(),
        agent_factory=_probe_then_edit_factory,
    )

    assert len(stream_calls) == 2
    resumed_msgs = stream_calls[1]
    assert any(
        isinstance(m, ToolMessage) and "禁止继续重复探测或重复读文件" in str(m.content)
        for m in resumed_msgs
    )
    assert "calc.py" in out["changed_files"]
    assert any("已注入警告打回模型强制改代码" in ln for ln in out["logs"])


def test_reviewer_readonly_tools_path_alias_and_validation_error_recovery(tmp_path: Path):
    """验证 Reviewer 只读工具兼容 read_code(path=...) 且工具参数校验异常时回流 ToolMessage 自愈而不崩流水线"""
    from langchain_core.messages import ToolMessage
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.nodes.reviewer import reviewer_node
    from app.agents.coder.sandbox_backend import WorktreeSandboxBackend

    wt = tmp_path / "rev_wt"
    _init_git_repo(wt, {"x.py": "VAL = 42\n"})

    class _ToolCallingReviewerLLM:
        def __init__(self):
            self.calls = 0
            self.seen_tool_msgs: list[str] = []

        def bind_tools(self, tools):
            return self

        def invoke(self, msgs, **kwargs):
            self.calls += 1
            for m in msgs:
                if isinstance(m, ToolMessage):
                    self.seen_tool_msgs.append(str(m.content))
            if self.calls == 1:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "read_code", "args": {"path": "x.py"}, "id": "ro_alias"},
                        {"name": "read_code", "args": {"offset": "bad_int"}, "id": "ro_err"},
                    ],
                )
            return AIMessage(content='{"passed": true, "report": "PASS: 容错自纠后走查通过"}')

    llm = _ToolCallingReviewerLLM()
    out = reviewer_node(
        state={
            "task_markdown": "# 需求",
            "diff_patch": "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-VAL = 1\n+VAL = 42\n",
            "changed_files": ["x.py"],
            "test_output": "Ran 1 test OK",
        },
        llm=llm,
        token_tracker=TokenTracker(),
        backend=WorktreeSandboxBackend(wt),
    )

    assert out["review_passed"] is True
    assert any("VAL = 42" in txt for txt in llm.seen_tool_msgs)
    assert any("工具参数或执行错误:" in txt for txt in llm.seen_tool_msgs)


def test_planner_dynamic_token_budget_scales_by_difficulty():
    """验证 Planner 根据难度 1-5 按倍率动态计算 task_token_budget 与 round_token_limit"""
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.nodes.planner import planner_node

    class _MockLLM:
        def __init__(self, score: int):
            self.score = score

        def invoke(self, msgs, **kwargs):
            return AIMessage(content=json.dumps({"difficulty_score": self.score, "plan_summary": "test"}))

    out1 = planner_node({"task_markdown": "# T", "repo_context": ""}, llm=_MockLLM(1), token_tracker=TokenTracker())
    out5 = planner_node({"task_markdown": "# T", "repo_context": ""}, llm=_MockLLM(5), token_tracker=TokenTracker())
    assert out1["task_token_budget"] < out5["task_token_budget"]
    assert out1["round_token_limit"] < out5["round_token_limit"]


def test_coder_node_distills_compacted_memory_and_warns_at_80_percent_round_budget(tmp_path: Path):
    """验证单轮达 80% 预算时先软警告，且收口前自动提炼跨轮结构化摘要"""
    from langchain_core.messages import ToolMessage
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.nodes.coder_node import coder_node
    from app.agents.coder.sandbox_backend import WorktreeSandboxBackend

    wt = tmp_path / "budget_wt"
    _init_git_repo(wt, {"a.py": "X = 1\n"})
    stream_calls: list[list[Any]] = []

    class _SummaryLLM:
        def invoke(self, msgs, **kwargs):
            return AIMessage(content="1. 已确认 a.py\n2. 发现 X=1\n3. 待改 X=2\n4. 下一步 edit_file")

    def _budget_factory(model=None, tools=None, system_prompt=None, backend=None):
        class _BudgetAgent:
            def stream(self, inp, config=None, stream_mode="updates"):
                stream_calls.append(list(inp.get("messages") or []))
                if len(stream_calls) == 1:
                    yield {"agent": {"messages": [AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"file_path": "a.py"}, "id": "r1"}], usage_metadata={"input_tokens": 400_000, "output_tokens": 20_000, "total_tokens": 420_000})]}}
                else:
                    yield {"agent": {"messages": [ToolMessage(content="X = 1", tool_call_id="r2", name="read_file")]}}
                    yield {"agent": {"messages": [AIMessage(content="完成分析")]}}

        return _BudgetAgent()

    out = coder_node(
        state={
            "worktree_path": str(wt),
            "task_markdown": "# T",
            "repo_context": "",
            "task_token_budget": 2_000_000,
            "round_token_limit": 500_000,
            "loop_count": 0,
            "max_loops": 8,
            "recursion_limit": 80,
        },
        llm=_SummaryLLM(),
        backend=WorktreeSandboxBackend(wt),
        token_tracker=TokenTracker(),
        agent_factory=_budget_factory,
    )

    assert len(stream_calls) == 2
    assert any("80%" in ln for ln in out["logs"])
    assert "待改 X=2" in out["compacted_memory"]
    assert any("已提炼本轮跨轮工作记忆摘要" in ln for ln in out["logs"])


def test_coder_graph_selects_thinking_llm_for_difficulty_3_plus(tmp_path: Path):
    """验证难度 1-2 时 coder 使用非思考 llm，难度 >=3 时自动切换为 thinking_llm"""
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.graph import build_coder_graph
    from app.agents.coder.sandbox_backend import WorktreeSandboxBackend

    def _run_with_score(score: int):
        wt = tmp_path / f"wt_{score}"
        _init_git_repo(wt, {"calc.py": "def add(a, b):\n    return a - b\n", "test_c.py": "from calc import add\ndef test_a(): assert add(1, 2) == 3\n"})
        fast_llm = type("FastLLM", (), {"invoke": lambda self, m, **kw: AIMessage(content='{"passed": true, "report": "ok"}')})()
        think_llm = type(
            "ThinkLLM",
            (),
            {
                "invoke": lambda self, m, **kw: AIMessage(
                    content=json.dumps({"difficulty_score": score, "execution_mode": "single", "plan_summary": "p"})
                    if "difficulty_score" in str(m[0].content)
                    else '{"passed": true, "report": "PASS: ok"}'
                )
            },
        )()
        seen_models: list[Any] = []

        def _factory(model=None, tools=None, system_prompt=None, backend=None):
            seen_models.append(model)

            class _Agent:
                def stream(self, inp, config=None, stream_mode="updates"):
                    backend.edit("calc.py", "return a - b", "return a + b")
                    yield {"agent": {"messages": [AIMessage(content="ok")]}}

            return _Agent()

        g = build_coder_graph(
            llm=fast_llm,
            thinking_llm=think_llm,
            backend=WorktreeSandboxBackend(wt),
            token_tracker=TokenTracker(),
            agent_factory=_factory,
        )
        g.invoke({
            "worktree_path": str(wt),
            "task_markdown": "## 3. 测试\n```bash\npytest test_c.py -q\n```\n",
            "evaluation_result": {},
            "human_guidance": "",
            "start_time": 9999999999.0,
            "max_duration_seconds": 120,
            "loop_count": 0,
            "stagnant_rounds": 0,
            "logs": [],
        })
        return seen_models[0], fast_llm, think_llm

    m2, f2, _ = _run_with_score(2)
    assert m2 is f2

    m3, _, t3 = _run_with_score(3)
    assert m3 is t3


def test_test_runner_blocks_cross_language_python_only_on_rust_changes_and_extracts_docker(tmp_path: Path):
    """验证修改 Rust 源码但仅跑 Python 检查时拒绝放行，且支持识别嵌套 Cargo.toml 与 docker run 命令"""
    from app.agents.coder.nodes.test_runner import extract_test_commands, test_runner_node

    wt = tmp_path / "rust_ws"
    (wt / "crates" / "tool").mkdir(parents=True)
    (wt / "crates" / "tool" / "Cargo.toml").write_text("[package]\nname='tool'\nversion='0.1.0'\n", encoding="utf-8")
    (wt / "helper.py").write_text("x = 1\n", encoding="utf-8")

    # 1. 提取行内 docker run 命令
    cmds_docker = extract_test_commands(
        "## 三、测试运行与验证路径\n- 【执行运行命令】：`docker run --rm rust-builder:centos7 cargo test`\n",
        wt,
    )
    assert any(c.startswith("docker run ") for c in cmds_docker)

    # 2. 无命令声明时，能识别嵌套 crates/*/Cargo.toml
    cmds_nested = extract_test_commands("## 三、测试\n无命令\n", wt)
    assert cmds_nested == ["cargo test --manifest-path crates/tool/Cargo.toml"]

    # 3. 改了 .rs 文件却只命中 Python 检查命令时，严禁通过
    wt_mixed = tmp_path / "mixed_ws"
    wt_mixed.mkdir()
    (wt_mixed / "helper.py").write_text("x = 1\n", encoding="utf-8")
    out = test_runner_node({
        "worktree_path": str(wt_mixed),
        "task_markdown": "# T",
        "changed_files": ["src/lib.rs"],
        "declared_test_commands": ["python3 -m compileall -q ."],
    })
    assert out["test_passed"] is False
    assert "拒绝跨语言误判放行" in out["test_output"]


def test_reviewer_prompt_requires_evidence_path_and_dirty_file_check():
    """验证 Reviewer 提示词要求逐项核验实测证据/产物路径并拦截未要求的临时脏文件"""
    from app.agents.coder.prompts import build_reviewer_system_prompt

    prompt = build_reviewer_system_prompt()
    assert "glob_files" in prompt
    assert "passed: false" in prompt
    assert "临时" in prompt


def test_reviewer_highlights_suspect_temp_files_and_sees_coder_evidence():
    """验证 Reviewer 提示词标出疑似临时/日志产物，并收到 Coder 透传的真实命令输出与源码优先 Diff"""
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.nodes.reviewer import reviewer_node

    seen_prompt: list[str] = []

    class _InspectLLM:
        def invoke(self, msgs, **kwargs):
            seen_prompt.append(str(msgs[1].content))
            return AIMessage(content='{"passed": true, "report": "PASS"}')

    big_data_diff = "diff --git a/data.csv b/data.csv\n" + ("+1,2,3\n" * 4000)
    rs_diff = "diff --git a/src/lib.rs b/src/lib.rs\n+pub fn umi_fix() {}\n"
    out_ok = reviewer_node(
        state={
            "task_markdown": "# 需求",
            "diff_patch": big_data_diff + rs_diff,
            "changed_files": ["data.csv", "src/lib.rs", "debug.log", "tmp/eval_out/f_0.csv"],
            "test_output": "head\n...\nCell Ranger 偏差 3.2% <= 10%",
            "coder_summary": "$ cargo test --locked\ntest result: ok. 6 passed",
        },
        llm=_InspectLLM(),
        token_tracker=TokenTracker(),
    )
    assert out_ok["review_passed"] is True
    assert "疑似未要求的临时/日志产物" in seen_prompt[0]
    assert "debug.log" in seen_prompt[0]
    assert "pub fn umi_fix()" in seen_prompt[0]
    assert "test result: ok. 6 passed" in seen_prompt[0]


def test_reviewer_checklist_false_overrides_passed_and_test_runner_strips_true_masking():
    """验证 Reviewer 结构化 checklist 任一项未通过时代码层强制 REJECT，且 TestRunner 过滤 || true 伪命令"""
    from app.agents.coder.context.token_manager import TokenTracker
    from app.agents.coder.nodes.reviewer import reviewer_node
    from app.agents.coder.nodes.test_runner import _sanitize_declared_commands

    assert _sanitize_declared_commands(["pytest -q || true", "cargo test; true", "cargo test --locked"]) == [
        "cargo test --locked"
    ]

    class _SoftPassLLM:
        def invoke(self, msgs, **kwargs):
            return AIMessage(content=json.dumps({
                "passed": True,
                "checklist": [
                    {"item": "单元测试", "verified": True, "evidence": "ok"},
                    {"item": "金标准对账", "verified": False, "evidence": "未在输出中出现"},
                ],
                "report": "勉强通过",
            }, ensure_ascii=False))

    out = reviewer_node(
        state={
            "task_markdown": "# 需求",
            "diff_patch": "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a=1\n+a=2\n",
            "changed_files": ["x.py"],
            "test_output": "ok",
        },
        llm=_SoftPassLLM(),
        token_tracker=TokenTracker(),
    )
    assert out["review_passed"] is False
    assert "金标准对账" in out["review_report"]
