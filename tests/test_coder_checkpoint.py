"""
test_coder_checkpoint.py - 基于官方 InMemorySaver 与 Worktree 补丁快照的断点续跑真实流转测试

严禁对核心状态机做全量 Mock：使用真实临时 Git 仓库 + WorktreeSandboxBackend +
真实编译后的 build_coder_graph(checkpointer=InMemorySaver())，仅用
GenericFakeChatModel 提供最小 LLM 输出响应，验证：
1. build_coder_graph / runner.run 向后兼容 + 接入 InMemorySaver 后状态正常流转；
2. save_snapshot / load_snapshot / apply_snapshot / clear_snapshot 全生命周期；
3. PipelineDispatcher._execute_task 失败保存补丁 -> 重试新 Worktree 还原续跑 -> 成功后清理。
"""
from __future__ import annotations

import itertools
import json
import os
import subprocess
import time
from pathlib import Path

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.contrib.auth.models import User
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.coder.context.token_manager import TokenTracker
from app.agents.coder.graph import build_coder_graph
from app.agents.coder.runner import DeepAgentsLangGraphRunner
from app.agents.coder.sandbox_backend import WorktreeSandboxBackend
from app.agents.coder.schemas import CoderStatus
from app.agents.coder.snapshot import (
    apply_snapshot,
    clear_snapshot,
    has_snapshot,
    load_snapshot,
    save_snapshot,
    snapshots_dir,
)
from app.core.config import settings
from app.pipeline.orchestrator import PipelineDispatcher
from app.web.models import CodingTask, TaskStatus
from app.worktree.manager import WorktreeManager

TASK_MD_FIX = (
    "# 修复加法函数\n"
    "calc.py 中 add 函数写成了减法。\n"
    "## 3. 测试运行与验证路径\n"
    "```bash\n"
    "python3 -m pytest test_calc.py -q\n"
    "```\n"
)


def _init_seed_repo(tmp_path: Path) -> Path:
    """初始化带 dev 分支的本地种子仓库（含错误实现与失败测试，等待修复）"""
    seed = tmp_path / "seed"
    seed.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", str(seed)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(seed), "config", "user.name", "Seed"], check=True)
    subprocess.run(["git", "-C", str(seed), "config", "user.email", "seed@example.com"], check=True)
    subprocess.run(["git", "-C", str(seed), "checkout", "-b", "dev"], check=True, capture_output=True)
    (seed / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (seed / "test_calc.py").write_text(
        "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(seed), "add", "."], check=True)
    subprocess.run(["git", "-C", str(seed), "commit", "-m", "init"], check=True, capture_output=True)
    return seed


class _NoBindFakeChatModel(GenericFakeChatModel):
    """GenericFakeChatModel 子类：官方 bind_tools 直接抛 NotImplementedError，
    reviewer 节点仅当模型具备可用 bind_tools 时才走工具循环；这里让 bind_tools 退化为自身，
    使节点走纯内容响应路径，LLM 输出仍由真实 GenericFakeChatModel 逐轮产出，不 Mock 状态机本身。"""

    def bind_tools(self, tools, **kwargs):
        return self

    def bind(self, **kwargs):
        return self


def _scripted_llm(responses: list[str]):
    """用官方 GenericFakeChatModel 循环返回预设 JSON 响应（真实最小 LLM 输出）"""
    messages = [AIMessage(content=r) for r in responses]
    return _NoBindFakeChatModel(messages=(m for m in itertools.cycle(messages)))


def _stateful_llm(script: Callable[[dict], str]) -> _NoBindFakeChatModel:
    """按真实提示词内容逐次返回 JSON 响应的最小 LLM（planner/reviewer/reflector 复用同一 fake 模型）"""
    state: dict[str, int] = {"n": 0}

    class _Scripted:
        def invoke(self, msgs, **kwargs):
            joined = "\n".join(str(getattr(m, "content", "")) for m in (msgs or []))
            return AIMessage(content=script({**state, "prompt": joined}))

    return _Scripted()  # type: ignore[return-value]


def _agent_editing(old: str, new: str):
    """每次 agent 调用时通过 WorktreeSandboxBackend 做真实文件编辑"""

    def _factory(model=None, tools=None, system_prompt=None, backend=None):
        class _A:
            def invoke(self, inp, config=None):
                backend.edit("calc.py", old, new)
                return {"messages": [AIMessage(content="done", usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})]}

        return _A()

    return _factory


# ---------------------------------------------------------------------------
# 1. build_coder_graph / runner.run 向后兼容 + InMemorySaver 接入
# ---------------------------------------------------------------------------


def test_build_coder_graph_backward_compatible_without_checkpointer(tmp_path: Path):
    """不传 checkpointer 时行为与旧版完全一致（向后兼容）"""
    repo = _init_seed_repo(tmp_path)
    wt = WorktreeManager(base_dir=tmp_path / "wt").create_worktree(
        task_id="cp-back", project_id=901, clone_url=str(repo), base_branch="dev", branch_name="901-feat-x"
    )
    graph = build_coder_graph(
        llm=_scripted_llm([
            json.dumps({"complexity": "simple", "needs_human": False}),
            json.dumps({"passed": True, "report": "PASS"}),
        ]),
        backend=WorktreeSandboxBackend(wt),
        token_tracker=TokenTracker(),
        agent_factory=_agent_editing("return a - b", "return a + b"),
    )
    state = graph.invoke({
        "worktree_path": str(wt),
        "task_markdown": TASK_MD_FIX,
        "evaluation_result": {},
        "human_guidance": "",
        "start_time": time.time(),
        "max_duration_seconds": 120,
        "loop_count": 0,
        "stagnant_rounds": 0,
        "logs": [],
    })
    assert state["status"] == CoderStatus.SUCCESS.value
    assert "return a + b" in (wt / "calc.py").read_text(encoding="utf-8")


def test_build_coder_graph_with_in_memory_saver_persists_state(tmp_path: Path):
    """接入官方 InMemorySaver 后，同一 thread_id 的检查点中保留了真实状态流转结果"""
    repo = _init_seed_repo(tmp_path)
    wt = WorktreeManager(base_dir=tmp_path / "wt").create_worktree(
        task_id="cp-thread", project_id=902, clone_url=str(repo), base_branch="dev", branch_name="902-feat-y"
    )
    checkpointer = InMemorySaver()
    graph = build_coder_graph(
        llm=_scripted_llm([
            json.dumps({"complexity": "simple", "needs_human": False}),
            json.dumps({"passed": True, "report": "PASS"}),
        ]),
        backend=WorktreeSandboxBackend(wt),
        token_tracker=TokenTracker(),
        agent_factory=_agent_editing("return a - b", "return a + b"),
        checkpointer=checkpointer,
    )
    cfg = {"configurable": {"thread_id": "cp-thread"}, "recursion_limit": 200}
    state1 = graph.invoke({
        "worktree_path": str(wt),
        "task_markdown": TASK_MD_FIX,
        "evaluation_result": {},
        "human_guidance": "",
        "start_time": time.time(),
        "max_duration_seconds": 120,
        "loop_count": 0,
        "stagnant_rounds": 0,
        "logs": [],
    }, config=cfg)
    assert state1["status"] == CoderStatus.SUCCESS.value

    snap = checkpointer.get_tuple({"configurable": {"thread_id": "cp-thread"}})
    assert snap is not None
    assert snap.checkpoint["channel_values"]["status"] == CoderStatus.SUCCESS.value
    assert snap.checkpoint["channel_values"]["worktree_path"] == str(wt)
    assert "return a + b" in snap.checkpoint["channel_values"]["diff_patch"]


def test_runner_run_accepts_thread_id_and_defaults_to_in_memory_saver(tmp_path: Path):
    """runner.run 支持显式 thread_id/checkpointer；签名保留向后兼容的可选项"""
    import inspect

    sig = inspect.signature(DeepAgentsLangGraphRunner.run)
    assert "thread_id" in sig.parameters and "checkpointer" in sig.parameters
    assert sig.parameters["thread_id"].default is None
    assert sig.parameters["checkpointer"].default is None

    repo = _init_seed_repo(tmp_path)
    wt = WorktreeManager(base_dir=tmp_path / "wt").create_worktree(
        task_id="cp-runner", project_id=903, clone_url=str(repo), base_branch="dev", branch_name="903-feat-z"
    )
    runner = DeepAgentsLangGraphRunner(
        llm=_scripted_llm([
            json.dumps({"complexity": "simple", "needs_human": False}),
            json.dumps({"passed": True, "report": "PASS"}),
        ]),
        agent_factory=_agent_editing("return a - b", "return a + b"),
    )
    res = runner.run(wt, TASK_MD_FIX, thread_id="903-feat-z", checkpointer=InMemorySaver())
    assert res.status == CoderStatus.SUCCESS
    assert "return a + b" in (wt / "calc.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 2. snapshot.py 快照存取与恢复（真实 Git Worktree）
# ---------------------------------------------------------------------------


def test_snapshot_lifecycle_save_restore_clear(tmp_path: Path, monkeypatch):
    repo = _init_seed_repo(tmp_path)
    wt_base = tmp_path / "wt-root"
    monkeypatch.setattr(settings, "WORKTREE_BASE_DIR", str(wt_base))

    wt_mgr = WorktreeManager(base_dir=wt_base)
    wt = wt_mgr.create_worktree(
        task_id="snap-1", project_id=904, clone_url=str(repo), base_branch="dev", branch_name="904-feat-snap"
    )

    # 无改动时无快照
    assert save_snapshot("snap-1", wt) is False
    assert not has_snapshot("snap-1")

    # 真实编辑 + 新增文件后保存快照（含未跟踪新文件，--3way 可还原）
    (wt / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (wt / "helper.py").write_text("def mul(a, b):\n    return a * b\n", encoding="utf-8")
    assert save_snapshot("snap-1", wt) is True
    patch = load_snapshot("snap-1")
    assert "return a + b" in patch
    assert "def mul" in patch
    assert (snapshots_dir() / "task_snap-1.patch").exists()

    # 模拟「重试编码」：新建同 task_id 干净 Worktree，再还原补丁
    wt2 = wt_mgr.create_worktree(
        task_id="snap-1", project_id=904, clone_url=str(repo), base_branch="dev", branch_name="904-feat-snap"
    )
    assert "return a - b" in (wt2 / "calc.py").read_text(encoding="utf-8")
    ok, msg = apply_snapshot("snap-1", wt2)
    assert ok is True, msg
    assert "return a + b" in (wt2 / "calc.py").read_text(encoding="utf-8")
    assert (wt2 / "helper.py").exists()

    # 任务成功后清理快照
    clear_snapshot("snap-1")
    assert not has_snapshot("snap-1")
    assert load_snapshot("snap-1") == ""


# ---------------------------------------------------------------------------
# 3. PipelineDispatcher._execute_task 失败保存快照 -> 重试还原续跑 -> 成功清理
# ---------------------------------------------------------------------------


def test_orchestrator_retry_restores_snapshot_and_clears_on_success(tmp_path: Path, monkeypatch):
    seed = _init_seed_repo(tmp_path)
    wt_base = tmp_path / "wt-root"
    monkeypatch.setattr(settings, "WORKTREE_BASE_DIR", str(wt_base))

    task = CodingTask.objects.create(
        user=User.objects.get_or_create(username="ckpt_user", defaults={"password": "pw"})[0],
        title="修复 add",
        project_id=905,
        project_name="team/demo",
        base_branch="dev",
        task_markdown=TASK_MD_FIX,
        status=TaskStatus.QUEUED,
        gitlab_issue_iid=31,
        evaluation_result={"clone_url": str(seed)},
    )
    dispatcher = PipelineDispatcher(max_workers=1)
    wt_mgr = WorktreeManager(base_dir=wt_base)

    # 第一轮：Coder 已产出真实改动与新增文件后由 Reflector 判定需人工（NEEDS_HUMAN 终态）-> 保存补丁快照
    def _escalate_agent(model=None, tools=None, system_prompt=None, backend=None):
        class _A:
            def invoke(self, inp, config=None):
                backend.edit("calc.py", "return a - b", "return a + b")
                backend.write("helper_doc.md", "# helper\n")
                return {"messages": [AIMessage(content="partial", usage_metadata={"input_tokens": 5, "output_tokens": 2, "total_tokens": 7})]}

        return _A()

    def _escalate_script(ctx: dict) -> str:
        prompt = ctx["prompt"]
        if "Planner" in prompt or "难度" in prompt or "complexity" in prompt:
            return json.dumps({"complexity": "simple", "needs_human": False})
        if "review" in prompt.lower() or "Review" in prompt or "diff" in prompt.lower():
            return json.dumps({"passed": False, "report": "需求细节仍待人工确认，先打回"})
        return json.dumps({"action": "needs_human", "needs_human": True, "escalation_reason": "等待补充需求细节"})

    dispatcher.submit_task(
        str(task.id),
        async_exec=False,
        runner=DeepAgentsLangGraphRunner(
            llm=_stateful_llm(_escalate_script),
            agent_factory=_escalate_agent,
        ),
        worktree_manager=wt_mgr,
    )
    task.refresh_from_db()
    assert task.status == TaskStatus.FAILED
    assert has_snapshot(str(task.id))
    saved_patch = load_snapshot(str(task.id))
    assert "return a + b" in saved_patch
    assert "helper_doc.md" in saved_patch

    # 第二轮：人工补充 guidance 后「重试编码」，新 Worktree 自动还原补丁并在已有改动基础上续跑成功
    class _RetryLLM:
        def __init__(self):
            self.i = 0

        def invoke(self, msgs, **kwargs):
            self.i += 1
            return AIMessage(content=json.dumps({"passed": True, "report": "PASS"}))

    def _fix_agent(model=None, tools=None, system_prompt=None, backend=None):
        class _A:
            def invoke(self, inp, config=None):
                # 补丁已还原 calc.py 修复，这里再补充类型注解完成收尾
                backend.edit("calc.py", "return a + b", "return a + b  # fixed")
                backend.delete("helper_doc.md")
                return {"messages": [AIMessage(content="fixed", usage_metadata={"input_tokens": 8, "output_tokens": 3, "total_tokens": 11})]}

        return _A()

    dispatcher.submit_task(
        str(task.id),
        async_exec=False,
        runner=DeepAgentsLangGraphRunner(llm=_RetryLLM(), agent_factory=_fix_agent),
        worktree_manager=wt_mgr,
    )
    task.refresh_from_db()
    assert task.status == TaskStatus.SUCCESS, task.error_message
    diff_patch = task.coder_preview.get("diff_patch", "")
    assert "return a + b  # fixed" in diff_patch
    assert "calc.py" in task.coder_preview.get("changed_files", [])
    # 成功后旧快照已清理，重试链路不会残留脏数据
    assert not has_snapshot(str(task.id))


def test_orchestrator_success_clears_preexisting_snapshot(tmp_path: Path, monkeypatch):
    """成功终态不残留快照：预置上次中断遗留的陈旧快照，本次跑成功后必须被清理，避免下次误恢复"""
    seed = _init_seed_repo(tmp_path)
    wt_base = tmp_path / "wt-root2"
    monkeypatch.setattr(settings, "WORKTREE_BASE_DIR", str(wt_base))

    task = CodingTask.objects.create(
        user=User.objects.get_or_create(username="ckpt_user2", defaults={"password": "pw"})[0],
        title="修复 add",
        project_id=906,
        project_name="team/demo",
        base_branch="dev",
        task_markdown=TASK_MD_FIX,
        status=TaskStatus.QUEUED,
        evaluation_result={"clone_url": str(seed)},
    )
    # 预置陈旧快照（模拟上次中断遗留：补丁基于同一 dev 基线，可在新 Worktree 内直接还原）
    wt_pre = WorktreeManager(base_dir=wt_base).create_worktree(
        task_id=str(task.id), project_id=906, clone_url=str(seed), base_branch="dev", branch_name="906-feat-pre"
    )
    wt_pre.mkdir(parents=True, exist_ok=True)
    (wt_pre / "stale_fix.py").write_text("STALE = True\n", encoding="utf-8")
    assert save_snapshot(str(task.id), wt_pre) is True
    assert has_snapshot(str(task.id))

    dispatcher = PipelineDispatcher(max_workers=1)
    dispatcher.submit_task(
        str(task.id),
        async_exec=False,
        runner=DeepAgentsLangGraphRunner(
            llm=_scripted_llm([
                json.dumps({"complexity": "simple", "needs_human": False}),
                json.dumps({"passed": True, "report": "PASS"}),
            ]),
            agent_factory=_agent_editing("return a - b", "return a + b"),
        ),
        worktree_manager=WorktreeManager(base_dir=wt_base),
    )
    task.refresh_from_db()
    assert task.status == TaskStatus.SUCCESS, task.error_message
    # 成功后快照被清理（陈旧快照不残留，避免下次误恢复）
    assert not has_snapshot(str(task.id))


def test_snapshot_persists_and_restores_compacted_memory(tmp_path: Path, monkeypatch):
    """验证即使没有代码改动，非空 compacted_memory 也能落盘并在下次恢复"""
    from app.agents.coder.snapshot import load_snapshot_memory

    seed = _init_seed_repo(tmp_path)
    wt_base = tmp_path / "wt-mem"
    monkeypatch.setattr(settings, "WORKTREE_BASE_DIR", str(wt_base))
    wt = WorktreeManager(base_dir=wt_base).create_worktree(
        task_id="mem-task-1", project_id=907, clone_url=str(seed), base_branch="dev", branch_name="907-mem"
    )
    assert save_snapshot("mem-task-1", wt, compacted_memory="1. 已读 calc.py\n2. 下一步改 add") is True
    assert "calc.py" in load_snapshot_memory("mem-task-1")
    clear_snapshot("mem-task-1")
    assert load_snapshot_memory("mem-task-1") == ""