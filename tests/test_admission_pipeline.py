"""
test_admission_pipeline.py - 第一关任务书准入评估管道集成测试
"""
import pytest
import gitlab
from pathlib import Path
from unittest.mock import MagicMock, patch
from app.evaluator.pipeline import TaskAdmissionPipeline
from app.evaluator.schemas import TaskEvaluationResult


@pytest.fixture
def pipeline():
    return TaskAdmissionPipeline()


def test_pipeline_rejects_missing_branch(pipeline):
    """测试当基准分支不存在时，立即阻断并不创建 Issue"""
    md = """## 一、需求背景与目标
- 【业务背景】：测试分支缺失拦截
- 【改造目标】：拦截

## 二、技术方案与思路
- 【语言与实现方式】：Python
- 【核心实现思路】：无

## 三、测试运行与验证路径
- 【测试输入/数据路径】：pyproject.toml
- 【执行运行命令】：pytest
- 【预期输出结果】：OK

## 四、验收标准
- [ ] 测试
"""
    # 模拟目标仓库中不存在 non_existent_branch_xyz 分支
    mock_project = MagicMock()
    mock_project.path_with_namespace = "demo/sample-app"
    mock_project.branches.get.side_effect = gitlab.exceptions.GitlabGetError(
        "404 Branch Not Found", response_code=404
    )
    with patch("app.gitlab.client.GitLabClient.get_project", return_value=mock_project):
        res = pipeline.process_task_submission(
            project_id=27,
            base_branch="non_existent_branch_xyz",
            title="feat: test branch failure",
            raw_markdown=md,
            repo_dir=Path(".")
        )

    assert res["status"] == "REJECTED"
    assert res["can_proceed"] is False
    assert res["issue"] is None
    assert "不存在分支" in res["message"]


def test_pipeline_rejects_missing_test_data(pipeline):
    """测试当测试数据不存在时，立即阻断并不创建 Issue"""
    md = """## 一、需求背景与目标
- 【业务背景】：测试数据缺失拦截
- 【改造目标】：拦截

## 二、技术方案与思路
- 【语言与实现方式】：Python
- 【核心实现思路】：无

## 三、测试运行与验证路径
- 【测试输入/数据路径】：/tmp/definitely_not_existing_file_987654.data
- 【执行运行命令】：pytest
- 【预期输出结果】：OK

## 四、验收标准
- [ ] 测试
"""
    # 模拟目标仓库存在 master 分支，测试后续物理数据路径拦截
    mock_project = MagicMock()
    mock_project.path_with_namespace = "demo/sample-app"
    mock_project.branches.get.return_value = MagicMock()
    with patch("app.gitlab.client.GitLabClient.get_project", return_value=mock_project):
        res = pipeline.process_task_submission(
            project_id=27,
            base_branch="master",
            title="feat: test missing data failure",
            raw_markdown=md,
            repo_dir=Path(".")
        )

    assert res["status"] == "REJECTED"
    assert res["can_proceed"] is False
    assert res["issue"] is None
    assert "测试数据不可达" in res["message"] or "测试数据路径不存在" in res["message"]


def test_pipeline_accepts_parent_task_context():
    """测试多轮修改支持传入上一轮驳回上下文"""
    pipe = TaskAdmissionPipeline(use_architect_agent=False)
    md = """## 一、需求背景与目标
- 【业务背景】：第2轮修改测试
- 【改造目标】：拦截测试

## 二、技术方案与思路
- 【语言与实现方式】：Python
- 【核心实现思路】：无

## 三、测试运行与验证路径
- 【测试输入/数据路径】：pyproject.toml
- 【执行运行命令】：pytest
- 【预期输出结果】：OK

## 四、验收标准
- [ ] 测试
"""
    mock_project = MagicMock()
    mock_project.path_with_namespace = "demo/sample-app"
    mock_project.branches.get.return_value = MagicMock()
    mock_eval = TaskEvaluationResult(
        risk_level=1,
        risk_level_name="LEVEL_1_LOW",
        risk_analysis="多轮复审通过",
        is_safe=True,
        safety_violations=[],
        is_feasible=True,
        feasibility_notes="方案可行",
        has_conflicts=False,
        conflict_reasons=[],
        can_proceed_to_issue=True,
        actionable_feedback="通过",
    )
    mock_issue = {"iid": 101, "web_url": "https://gitlab.example.com/demo/sample-app/-/issues/101"}
    with patch("app.gitlab.client.GitLabClient.get_project", return_value=mock_project), \
         patch.object(pipe.reviewer_agent, "evaluate_task", return_value=mock_eval), \
         patch.object(pipe.issue_service, "create_structured_issue", return_value=mock_issue):
        res = pipe.process_task_submission(
            project_id=27,
            base_branch="dev",
            title="feat: test revision context",
            raw_markdown=md,
            repo_dir=Path("."),
            parent_task_context="上一轮提出了死循环问题，本次已修复"
        )
    assert res["status"] == "APPROVED"


def test_pipeline_stages_issue_preview_without_touching_gitlab():
    """验证 auto_create_issue=False 时只生成 Issue 预览载荷，绝不直接调用 GitLab 建单"""
    from app.agents.evaluator.schemas import ArchitectDecision

    pipe = TaskAdmissionPipeline(use_architect_agent=True)
    md = """## 一、需求背景与目标
- 【业务背景】：预览后人工确认立项
- 【改造目标】：不直接写入 GitLab

## 二、技术方案与思路
- 【语言与实现方式】：Python
- 【核心实现思路】：暂存预览载荷

## 三、测试运行与验证路径
- 【测试输入/数据路径】：pyproject.toml
- 【执行运行命令】：pytest
- 【预期输出结果】：OK

## 四、验收标准
- [ ] 支持预览确认
"""
    mock_project = MagicMock()
    mock_project.path_with_namespace = "demo/sample-app"
    mock_project.branches.get.return_value = MagicMock()
    mock_decision = ArchitectDecision(
        risk_level=1,
        risk_level_name="LEVEL_1_LOW",
        risk_analysis="安全低风险",
        can_proceed_to_issue=True,
        feedback_to_user="架构审查通过",
        architect_notes="注意保留向后兼容字段",
        impacted_files=["app/web/views.py"],
        suggested_labels=["feat"],
    )
    pipe.architect_agent.last_execution_logs = ["[ROUND 1] inspected codebase"]

    with patch("app.gitlab.client.GitLabClient.get_project", return_value=mock_project), \
         patch.object(pipe.architect_agent, "analyze_and_architect", return_value=mock_decision):
        res = pipe.process_task_submission(
            project_id=27,
            base_branch="dev",
            title="feat: preview before issue",
            raw_markdown=md,
            selected_labels=["doing"],
            creator_username="tester",
            repo_dir=Path("."),
            auto_create_issue=False,
        )

    assert res["status"] == "AWAITING_CONFIRM"
    assert res["can_proceed"] is True
    assert res["requires_confirmation"] is True
    assert res["issue"] is None
    assert res["issue_preview"]["title"] == "feat: preview before issue"
    assert "注意保留向后兼容字段" in res["issue_preview"]["description"]
    assert "app/web/views.py" in res["issue_preview"]["description"]
    assert "doing" in res["issue_preview"]["labels"]
    mock_project.issues.create.assert_not_called()


def test_pipeline_blocks_missing_explicit_runtime_env_at_stage2():
    """验证用户显式指定不存在的 Conda/自定义路径环境时，Stage 2 直接拦截要求换环境且不消耗 LLM"""
    pipe = TaskAdmissionPipeline(use_architect_agent=True)
    md = """## 一、需求背景与目标
- 【业务背景】：测试显式环境不存在拦截
- 【改造目标】：不盲跑

## 二、技术方案与思路
- 【语言与实现方式】：Python
- 【核心实现思路】：核验环境

## 三、测试运行与验证路径
- 【测试输入/数据路径】：pyproject.toml
- 【执行运行命令】：pytest
- 【预期输出结果】：OK

## 四、验收标准
- [ ] 拦截不存在环境
"""
    mock_project = MagicMock()
    mock_project.path_with_namespace = "demo/sample-app"
    mock_project.branches.get.return_value = MagicMock()

    with patch("app.gitlab.client.GitLabClient.get_project", return_value=mock_project), \
         patch.object(pipe.architect_agent, "analyze_and_architect") as mock_llm:
        res = pipe.process_task_submission(
            project_id=28,
            base_branch="dev",
            title="feat: test missing explicit runtime env",
            raw_markdown=md,
            repo_dir=Path("."),
            runtime_env={"mode": "conda", "value": "definitely_missing_conda_env_xyz"},
        )

    mock_llm.assert_not_called()
    assert res["status"] == "REJECTED"
    assert res["can_proceed"] is False
    assert res["precheck"]["runtime_env_valid"] is False
    assert "definitely_missing_conda_env_xyz" in res["message"]


def test_pipeline_blocks_conda_create_and_apt_install_at_stage2():
    """验证任务书在【执行运行命令】要求现场 conda create / apt-get install 新建环境时，Stage 2 零 LLM 消耗直接拦截"""
    pipe = TaskAdmissionPipeline(use_architect_agent=True)
    md = """## 一、需求背景与目标
- 【业务背景】：测试禁止现场搭建 C/Conda 环境
- 【改造目标】：拦截

## 二、技术方案与思路
- 【核心思路】：普通修改

## 三、测试运行与验证路径
- 【测试输入/数据路径】：pyproject.toml
- 【执行运行命令】：`conda create -y -n pilot_c_env gcc_linux-64 && sudo apt-get install -y gcc`
- 【预期输出结果】：OK

## 四、验收标准
- [ ] 不得现场建环境
"""
    mock_project = MagicMock()
    mock_project.path_with_namespace = "demo/sample-app"
    mock_project.branches.get.return_value = MagicMock()

    with patch("app.gitlab.client.GitLabClient.get_project", return_value=mock_project), \
         patch.object(pipe.architect_agent, "analyze_and_architect") as mock_llm:
        res = pipe.process_task_submission(
            project_id=28,
            base_branch="dev",
            title="feat: test block conda create",
            raw_markdown=md,
            repo_dir=Path("."),
        )

    mock_llm.assert_not_called()
    assert res["status"] == "REJECTED"
    assert res["can_proceed"] is False
    assert res["precheck"]["runtime_env_valid"] is False
    assert "conda create" in res["message"]


def test_pipeline_rejected_early_exit_includes_token_usage():
    """回归测试：架构师智能体判定驳回（早退路径）时，返回值也必须包含 token_usage 字段，防止 NameError 复发"""
    from app.agents.evaluator.schemas import ArchitectDecision

    pipe = TaskAdmissionPipeline(use_architect_agent=True)
    md = """## 一、需求背景与目标
- 【业务背景】：测试驳回早退路径的 token_usage 字段完整性
- 【改造目标】：拦截

## 二、技术方案与思路
- 【语言与实现方式】：Python
- 【核心实现思路】：无

## 三、测试运行与验证路径
- 【测试输入/数据路径】：pyproject.toml
- 【执行运行命令】：pytest
- 【预期输出结果】：OK

## 四、验收标准
- [ ] 测试
"""
    mock_project = MagicMock()
    mock_project.path_with_namespace = "demo/sample-app"
    mock_project.branches.get.return_value = MagicMock()
    mock_decision = ArchitectDecision(
        risk_level=4,
        risk_level_name="LEVEL_4_CRITICAL",
        risk_analysis="存在严重安全风险",
        can_proceed_to_issue=False,
        feedback_to_user="检测到高危操作，已驳回",
    )
    pipe.architect_agent.last_execution_logs = ["[ROUND 1] inspected codebase"]
    pipe.architect_agent.last_token_usage = {
        "prompt_tokens": 100,
        "cached_tokens": 20,
        "completion_tokens": 50,
        "total_tokens": 170,
    }

    with patch("app.gitlab.client.GitLabClient.get_project", return_value=mock_project), \
         patch.object(pipe.architect_agent, "analyze_and_architect", return_value=mock_decision):
        res = pipe.process_task_submission(
            project_id=27,
            base_branch="dev",
            title="feat: rejected early exit",
            raw_markdown=md,
            repo_dir=Path("."),
        )

    assert res["status"] == "REJECTED"
    assert res["can_proceed"] is False
    assert res["issue"] is None
    assert res["token_usage"] == {
        "prompt_tokens": 100,
        "cached_tokens": 20,
        "completion_tokens": 50,
        "total_tokens": 170,
    }


def test_pipeline_auto_rewrites_out_of_worktree_output_paths_and_protects_real_paths(tmp_path):
    """验证 AI 返回 path_rewrites 时，越界输出路径自动收敛为 ./ 相对路径，但真实运行环境与测试输入路径受保护不被误改"""
    from app.agents.evaluator.schemas import ArchitectDecision

    input_file = tmp_path / "sample.fastq"
    input_file.write_text("@read1\nACGT\n+\nIIII\n", encoding="utf-8")

    pipe = TaskAdmissionPipeline(use_architect_agent=True)
    md = f"""## 一、需求背景与目标
- 【业务背景】：导出报表到 /data/out/report.csv 与 /public/dist/

## 二、技术方案与思路
- 【核心思路】：生成文件写入 /data/out/report.csv 并同步静态资源至 /public/dist/

## 三、测试运行与验证路径
- 【运行环境】：/home/abpilot/ab-pilot/.venv
- 【测试输入/数据路径】：{input_file}
- 【执行运行命令】：uv run pytest tests/ -v
- 【预期输出结果】：./output/report.csv 生成成功

## 四、验收标准
- [ ] 输出目录收敛至工作区
"""
    mock_project = MagicMock()
    mock_project.path_with_namespace = "demo/sample-app"
    mock_project.branches.get.return_value = MagicMock()
    mock_decision = ArchitectDecision(
        risk_level=1,
        risk_level_name="LEVEL_1_LOW",
        risk_analysis="低风险，已将越界输出路径收敛",
        can_proceed_to_issue=True,
        feedback_to_user="审查通过",
        architect_notes="已将 /data/out 与 /public/dist 收敛为工作区相对路径",
        impacted_files=["app/web/views.py"],
        suggested_labels=["feat"],
        path_rewrites=[
            {"from": "/data/out", "to": "./output", "reason": "工作区外输出路径收敛"},
            {"from": "/public/dist", "to": "./public_dist", "reason": "工作区外静态产物路径收敛"},
            # 模拟大模型误把真实环境或只读输入路径塞入 path_rewrites，必须被确定性守卫拒绝改写
            {"from": "/home/abpilot/ab-pilot/.venv", "to": "./venv_hack", "reason": "误改环境"},
            {"from": str(input_file), "to": "./sample.fastq", "reason": "误改输入"},
        ],
    )

    with patch("app.gitlab.client.GitLabClient.get_project", return_value=mock_project), \
         patch.object(pipe.architect_agent, "analyze_and_architect", return_value=mock_decision):
        res = pipe.process_task_submission(
            project_id=27,
            base_branch="dev",
            title="feat: auto rewrite output paths",
            raw_markdown=md,
            repo_dir=Path("."),
            auto_create_issue=False,
        )

    desc = res["issue_preview"]["description"]
    assert res["status"] == "AWAITING_CONFIRM"
    assert "工作区路径自动收敛" in desc
    assert "./output/report.csv" in desc
    assert "./public_dist/" in desc
    # 越界输出路径在正文已改写；真实环境与测试输入受保护保持原样
    assert "/home/abpilot/ab-pilot/.venv" in desc
    assert str(input_file) in desc
    assert "./venv_hack" not in desc
    assert "./sample.fastq" not in desc



