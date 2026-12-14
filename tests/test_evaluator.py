"""
test_evaluator.py - 第一关准入审查与建单服务单元测试集
"""
import pytest
from pathlib import Path
from app.evaluator.schemas import ParsedTaskSpec, PrecheckResult, TaskEvaluationResult
from app.evaluator.precheck import TaskPrecheckService
from app.evaluator.sniffer import RepoSniffer
from app.gitlab.issues import GitLabIssueService


SAMPLE_TASK_MD = """## 一、需求背景与目标
- 【业务背景】：升级单细胞 VDJ 链解析算法
- 【改造目标】：增加多进程并行处理能力，大幅缩短耗时

## 二、技术方案与思路
- 【语言与实现方式】：Python 3.12 配合 concurrent.futures
- 【核心实现思路】：对输入 FASTQ 文件进行块切分，并行调度解析后合并

## 三、测试运行与验证路径
- 【测试输入/数据路径】：pyproject.toml
- 【执行运行命令】：pytest tests/
- 【预期输出结果】：全部测试用例通过

## 四、验收标准
<!-- 同步至 GitLab Issue -->
- [ ] 代码可正常编译与运行，无致命异常
- [ ] 按测试路径执行后输出结果符合预期
- [ ] 自动发起 Merge Request 关联本 Issue
"""


def test_parse_task_markdown():
    spec = TaskPrecheckService.parse_task_markdown(SAMPLE_TASK_MD, title="feat(vdj): 并行加速解析")
    assert spec.title == "feat(vdj): 并行加速解析"
    assert "升级单细胞 VDJ" in spec.background
    assert "concurrent.futures" in spec.technical_plan
    assert spec.test_input_path == "pyproject.toml"
    assert spec.test_command == "pytest tests/"
    assert "全部测试用例通过" in spec.test_expected_output
    assert len(spec.acceptance_criteria) == 3
    assert spec.acceptance_criteria[0] == "代码可正常编译与运行，无致命异常"


def test_check_test_data_existing_and_missing(tmp_path):
    # 1. 存在且有内容
    good_file = tmp_path / "sample.txt"
    good_file.write_text("hello world")
    exists, readable, valid, err = TaskPrecheckService.check_test_data(str(good_file))
    assert exists is True
    assert readable is True
    assert valid is True
    assert err is None

    # 2. 0 字节空文件
    empty_file = tmp_path / "empty.txt"
    empty_file.touch()
    exists, readable, valid, err = TaskPrecheckService.check_test_data(str(empty_file))
    assert exists is True
    assert valid is False
    assert "0 字节" in err

    # 3. 不存在的文件
    missing_file = tmp_path / "not_found.json"
    exists, readable, valid, err = TaskPrecheckService.check_test_data(str(missing_file))
    assert exists is False
    assert "不存在" in err


def test_repo_sniffer():
    tree = RepoSniffer.generate_skeleton_tree(Path("app"), max_depth=2)
    assert "evaluator/" in tree
    assert "gitlab/" in tree

    deps = RepoSniffer.sniff_key_dependencies(Path("."))
    assert "pyproject.toml" in deps
    assert "dependencies" in deps["pyproject.toml"]


def test_build_issue_description():
    spec = TaskPrecheckService.parse_task_markdown(SAMPLE_TASK_MD, title="feat: test")
    eval_res = TaskEvaluationResult(
        risk_level=0,
        risk_level_name="LEVEL_0_CLEAN",
        risk_analysis="需求清晰安全",
        is_safe=True,
        safety_violations=[],
        is_feasible=True,
        feasibility_notes="合理",
        has_conflicts=False,
        conflict_reasons=[],
        can_proceed_to_issue=True,
        actionable_feedback="通过"
    )

    desc = GitLabIssueService.build_issue_description(
        spec=spec,
        eval_result=eval_res,
        creator_username="test_user",
        base_branch="dev"
    )

    assert "自动立项任务单" in desc
    assert "dev" in desc
    assert "@test_user" not in desc
    assert "升级单细胞 VDJ" in desc
    assert "pytest tests/" in desc
    assert "- [ ] 代码可正常编译与运行，无致命异常" in desc
