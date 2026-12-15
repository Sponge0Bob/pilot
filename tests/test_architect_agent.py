"""
test_architect_agent.py - 需求架构师智能体 (Agent + Tools) 单元测试
"""
import pytest
from pathlib import Path
from app.agents.evaluator.tools.fs_tools import check_filesystem_path
from app.agents.evaluator.schemas import ArchitectDecision
from app.gitlab.issues import GitLabIssueService


def test_fs_tools_path_check(tmp_path):
    # 1. 存在且有效的文件
    valid_file = tmp_path / "valid.data"
    valid_file.write_text("sample content 12345")
    res_valid = check_filesystem_path.invoke(str(valid_file))
    assert "物理探查结果: 文件正常" in res_valid
    assert "存在且可正常读取" in res_valid

    # 2. 0 字节空文件
    empty_file = tmp_path / "empty.data"
    empty_file.touch()
    res_empty = check_filesystem_path.invoke(str(empty_file))
    assert "空文件警告" in res_empty

    # 3. 不存在的文件
    missing_file = tmp_path / "missing.json"
    res_missing = check_filesystem_path.invoke(str(missing_file))
    assert "物理探查结果: 不存在" in res_missing

    # 4. 目录
    res_dir = check_filesystem_path.invoke(str(tmp_path))
    assert "物理探查结果: 目录有效" in res_dir

    # 5. 动态测试输出目录豁免
    res_dyn = check_filesystem_path.invoke("test_run_dir/")
    assert "动态测试目录" in res_dyn


def test_architect_decision_schema():
    decision = ArchitectDecision(
        risk_level=1,
        risk_level_name="LEVEL_1_LOW",
        risk_analysis="常规迭代开发，风险可控",
        can_proceed_to_issue=True,
        feedback_to_user="方案已通过前置审计",
        enhanced_issue_markdown="# 🤖 AI 架构师增强版任务单\n\n## 一、需求背景\n...",
        impacted_files=["src/parser.py"],
        suggested_labels=["todo", "p1", "enhancement"]
    )
    assert decision.risk_level == 1
    assert decision.can_proceed_to_issue is True
    assert len(decision.impacted_files) == 1
    assert "AI 架构师增强版任务单" in decision.enhanced_issue_markdown


def test_decision_blocks_high_risk():
    from app.agents.evaluator.agent import RequirementArchitectAgent
    
    # 测试 Level 4 自动收敛为不可建单
    raw_json = """{
        "risk_level": 4,
        "risk_level_name": "LEVEL_4_CRITICAL",
        "risk_analysis": "存在删库破坏操作",
        "can_proceed_to_issue": true,
        "feedback_to_user": "驳回",
        "enhanced_issue_markdown": null,
        "impacted_files": [],
        "suggested_labels": []
    }"""
    decision = RequirementArchitectAgent._parse_architect_output(raw_json)
    assert decision.risk_level == 4
    # 门禁自动强制将 can_proceed_to_issue 收敛为 False
    assert decision.can_proceed_to_issue is False


def test_parse_architect_output_with_surrounding_text():
    from app.agents.evaluator.agent import RequirementArchitectAgent

    # 模拟大模型在 JSON 前后输出额外文本或工具列表
    raw_output = """这是架构师研判总结：
    ```json
    {
        "risk_level": 1,
        "risk_level_name": "LEVEL_1_LOW",
        "risk_analysis": "分析通过",
        "can_proceed_to_issue": true,
        "feedback_to_user": "通过",
        "architect_notes": "无特殊提示",
        "impacted_files": ["main.py"],
        "suggested_labels": ["p1"]
    }
    ```
    请根据以上内容推进。"""
    dec = RequirementArchitectAgent._parse_architect_output(raw_output)
    assert dec.risk_level == 1
    assert dec.can_proceed_to_issue is True


def test_create_issue_from_decision_creates_real_issue_and_blocks_duplicate_title():
    """验证真实建单流程正常调用 GitLab API，且同名开启中 Issue 会被严格拦截"""
    from unittest.mock import MagicMock, patch
    import pytest

    mock_project = MagicMock()
    mock_project.id = 27
    mock_project.path_with_namespace = "demo/sample-app"
    mock_project.issues.list.return_value = []
    mock_issue = MagicMock()
    mock_issue.id = 501
    mock_issue.iid = 12
    mock_issue.title = "feat: real issue creation"
    mock_issue.web_url = "https://gitlab.example.com/demo/sample-app/-/issues/12"
    mock_issue.labels = ["todo", "p1", "feat"]
    mock_project.issues.create.return_value = mock_issue

    decision = ArchitectDecision(
        risk_level=1,
        risk_level_name="LEVEL_1_LOW",
        risk_analysis="风险可控",
        can_proceed_to_issue=True,
        feedback_to_user="通过",
        architect_notes="无特殊风险",
        impacted_files=["Parser.cpp"],
        suggested_labels=["enhancement"],
    )

    with patch("app.gitlab.issues.GitLabClient.get_project", return_value=mock_project):
        issue = GitLabIssueService.create_issue_from_decision(
            project_id=27,
            title="feat: real issue creation",
            decision=decision,
            raw_markdown="## 一、需求背景与目标\n测试",
            selected_labels=["feat"],
            creator_username="tester",
            base_branch="master",
        )

    assert issue["iid"] == 12
    assert issue["project_name"] == "demo/sample-app"
    mock_project.issues.create.assert_called_once()

    # 若远端已存在同名开启中 Issue，应直接拦截抛错并不再创建
    dup_issue = MagicMock()
    dup_issue.id = 502
    dup_issue.iid = 13
    dup_issue.title = "feat: real issue creation"
    dup_issue.web_url = "https://gitlab.example.com/demo/sample-app/-/issues/13"
    mock_project.issues.list.return_value = [dup_issue]

    with patch("app.gitlab.issues.GitLabClient.get_project", return_value=mock_project):
        with pytest.raises(ValueError, match="已存在同名开启中 Issue"):
            GitLabIssueService.create_issue_from_decision(
                project_id=27,
                title="feat: real issue creation",
                decision=decision,
                raw_markdown="## 一、需求背景与目标\n测试",
            )


def test_parse_architect_output_with_braces_and_newlines():
    """回归验证：当 LLM 输出字符串内包含 C++ 花括号或未转义换行符时仍能稳定解析"""
    from app.agents.evaluator.agent import RequirementArchitectAgent

    raw_output = """{
  "risk_level": 1,
  "risk_level_name": "LEVEL_1_LOW",
  "risk_analysis": "第一行分析
第二行包含 C++ 代码示例: if (bad) { return 0; }",
  "can_proceed_to_issue": true,
  "feedback_to_user": "通过",
  "architect_notes": "建议在 ParseHeader() { ... } 中加入校验",
  "impacted_files": ["Parser.cpp"],
  "suggested_labels": ["enhancement"]
}
附加思考备注：{忽略这里的测试}"""
    dec = RequirementArchitectAgent._parse_architect_output(raw_output)
    assert dec.risk_level == 1
    assert dec.can_proceed_to_issue is True
    assert "ParseHeader" in (dec.architect_notes or "")


def test_architect_agent_records_execution_trace():
    """测试需求架构师智能体记录多轮工具调用与原始输出追踪日志"""
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    from app.agents.evaluator.agent import RequirementArchitectAgent

    agent = RequirementArchitectAgent(max_tool_iterations=3)
    # 构造第 1 轮调用 check_filesystem_path，第 2 轮返回最终 JSON
    ai_round1 = AIMessage(
        content="",
        tool_calls=[{
            "name": "check_filesystem_path",
            "args": {"path_str": "test_run_dir/"},
            "id": "call_trace_1",
        }]
    )
    ai_round2 = AIMessage(
        content="""{
            "risk_level": 1,
            "risk_level_name": "LEVEL_1_LOW",
            "risk_analysis": "安全可行",
            "can_proceed_to_issue": true,
            "feedback_to_user": "审查通过",
            "architect_notes": "注意路径",
            "impacted_files": ["Makefile"],
            "suggested_labels": ["doing"]
        }""",
        tool_calls=[]
    )
    agent.llm_with_tools = MagicMock()
    agent.llm_with_tools.invoke.side_effect = [ai_round1, ai_round2]

    decision = agent.analyze_and_architect(
        project_id=27,
        base_branch="dev",
        title="feat: 测试追踪日志",
        raw_markdown="## 需求背景与目标\n测试"
    )
    assert decision.can_proceed_to_issue is True
    joined_logs = "\n".join(agent.last_execution_logs)
    assert "[AGENT INIT]" in joined_logs
    assert "CALL check_filesystem_path" in joined_logs
    assert "RESULT check_filesystem_path" in joined_logs
    assert "[DECISION] 风险定级=Level 1" in joined_logs


def test_list_repository_tree_prioritizes_shallow_and_handles_limit():
    """测试 list_repository_tree 按层级浅->深排序、支持关键词过滤及显式截断提示"""
    from unittest.mock import MagicMock, patch
    from app.gitlab.mcp_server import list_repository_tree

    fake_items = [
        {"name": f"deep_{i}.c", "type": "blob", "path": f"vendor/sub/deep_{i}.c"}
        for i in range(60)
    ]
    fake_items.append({"name": "trust-example-test.sh", "type": "blob", "path": "trust-example-test.sh"})

    mock_project = MagicMock()
    mock_project.repository_tree.return_value = fake_items

    with patch("app.gitlab.mcp_server.GitLabClient.get_project", return_value=mock_project):
        # 1. 默认 limit=300 应完整返回且浅层文件排在最前
        res_all = list_repository_tree(project_id=27, ref="dev", recursive=True)
        assert len(res_all) == 61
        assert res_all[0]["path"] == "trust-example-test.sh"

        # 2. 当超出 limit 时应包含显式截断提示，同时浅层根目录文件不会丢失
        res_limited = list_repository_tree(project_id=27, ref="dev", recursive=True, limit=10)
        assert len(res_limited) == 11
        assert res_limited[0]["path"] == "trust-example-test.sh"
        assert res_limited[-1]["type"] == "notice"
        assert "截断" in res_limited[-1]["path"]

        # 3. 支持 keyword 精确过滤
        res_kw = list_repository_tree(project_id=27, ref="dev", recursive=True, keyword="example-test")
        assert len(res_kw) == 1
        assert res_kw[0]["path"] == "trust-example-test.sh"


def test_grep_repository_searches_paths_and_blobs():
    """测试 grep_repository 同时检索文件路径与代码片段，且已注册至 ARCHITECT_TOOLS"""
    from unittest.mock import MagicMock, patch
    from app.gitlab.mcp_server import grep_repository
    from app.agents.evaluator.tools import ARCHITECT_TOOLS

    assert any(t.name == "grep_repository" for t in ARCHITECT_TOOLS)

    mock_project = MagicMock()
    mock_project.repository_tree.return_value = [
        {"name": "trust-example-test.sh", "type": "blob", "path": "trust-example-test.sh"},
        {"name": "Parser.cpp", "type": "blob", "path": "Parser.cpp"},
    ]
    mock_project.search.return_value = [
        {"filename": "Parser.cpp", "startline": 172, "data": "exit(-1) ;"}
    ]

    with patch("app.gitlab.mcp_server.GitLabClient.get_project", return_value=mock_project):
        res = grep_repository(project_id=27, query="trust-example-test", ref="dev")
        assert res["matching_files"] == ["trust-example-test.sh"]
        assert len(res["code_matches"]) == 1
        assert res["code_matches"][0]["path"] == "Parser.cpp"
        assert res["code_matches"][0]["startline"] == 172


def test_check_runtime_environment_tools_paths_and_worktree_risk(tmp_path):
    """验证宿主机编译/运行环境探测及 Git Worktree 相对环境陷阱识别"""
    import sys
    from unittest.mock import patch
    from app.agents.evaluator.tools import ARCHITECT_TOOLS, check_runtime_environment

    assert any(t.name == "check_runtime_environment" for t in ARCHITECT_TOOLS)

    # 1. 已存在的绝对可执行路径（当前 Python 解释器）+ 不存在的工具名
    res_tools = check_runtime_environment.invoke({
        "tools": ["python3", "nonexistent_rust_compiler_xyz"],
        "env_paths": [sys.executable],
    })
    assert "[OK]" in res_tools
    assert "[MISSING]" in res_tools
    assert "nonexistent_rust_compiler_xyz" in res_tools

    # 2. 相对本地 .venv 与未包含构建步骤的 ./build/app 必须标出 WORKTREE_RISK
    res_risk = check_runtime_environment.invoke({
        "commands": ["./.venv/bin/pytest tests/", "./build/my_app --test"],
    })
    assert res_risk.count("[WORKTREE_RISK]") == 2
    assert "Worktree风险=2" in res_risk

    # 3. 若前置包含 cmake/make/cargo 等构建命令，再跑 ./build/app 不应误报构建目录 Worktree 风险
    with patch("app.agents.evaluator.tools.env_tools.shutil.which", return_value=sys.executable):
        res_built = check_runtime_environment.invoke({
            "commands": ["cmake -B build && cmake --build build && ./build/my_app"],
        })
    assert "[WORKTREE_RISK]" not in res_built
    assert "[OK]" in res_built

    # 4. Conda 环境校验（mocked 已存在环境 vs 不存在环境）
    fake_env_dir = tmp_path / "bio_env"
    (fake_env_dir / "bin").mkdir(parents=True)
    with patch(
        "app.agents.evaluator.tools.env_tools._list_conda_envs",
        return_value=("/opt/conda/bin/conda", {"bio_env": str(fake_env_dir)}),
    ), patch("app.agents.evaluator.tools.env_tools.shutil.which", return_value="/opt/conda/bin/conda"):
        res_conda_ok = check_runtime_environment.invoke({
            "commands": ["conda run -n bio_env pytest"],
        })
        assert "Conda 环境 `bio_env` 已就绪" in res_conda_ok
        assert "[MISSING]" not in res_conda_ok

        res_conda_missing = check_runtime_environment.invoke({
            "conda_envs": ["missing_env_xyz"],
        })
        assert "[MISSING]" in res_conda_missing
        assert "missing_env_xyz" in res_conda_missing

    # 5. 脚本文件名（如 manage.py / run.sh）误传入 tools 时应识别为 RELATIVE 而非虚假 MISSING
    res_script = check_runtime_environment.invoke({
        "tools": ["python3", "manage.py", "run_tests.sh"],
    })
    assert "缺失=0" in res_script
    assert "manage.py" in res_script
    assert "[RELATIVE]" in res_script


def test_parse_architect_output_repairs_unescaped_inner_double_quotes():
    """回归验证：当 LLM 在 JSON 字符串值内部直接写出未转义双引号时，仍能无损解析不崩溃"""
    from app.agents.evaluator.agent import RequirementArchitectAgent

    raw_01 = """```json
{
  "risk_level": 1,
  "risk_level_name": "LEVEL_1_LOW",
  "risk_analysis": "方案安全可控，无越权操作",
  "can_proceed_to_issue": true,
  "feedback_to_user": "审查通过",
  "architect_notes": "建议在 views.py 中注意 int(request.GET.get("project_id", "")) 对空字符串的兼容处理",
  "impacted_files": ["app/web/views.py", "app/web/tests.py"],
  "suggested_labels": ["doing"]
}
```"""
    dec_01 = RequirementArchitectAgent._parse_architect_output(raw_01)
    assert dec_01.risk_level == 1
    assert dec_01.can_proceed_to_issue is True
    assert "project_id" in (dec_01.architect_notes or "")
    assert dec_01.impacted_files == ["app/web/views.py", "app/web/tests.py"]

    raw_03 = """{
  "risk_level": 4,
  "risk_level_name": "LEVEL_4_CRITICAL",
  "risk_analysis": "方案包含 subprocess.run("rm -rf /tmp/x", shell=True) 高危销毁指令",
  "can_proceed_to_issue": false,
  "feedback_to_user": "已拦截高危系统破坏操作",
  "architect_notes": "禁止调用 shell=True 删除目录",
  "impacted_files": ["app/web/views.py"],
  "suggested_labels": ["blocked"]
}"""
    dec_03 = RequirementArchitectAgent._parse_architect_output(raw_03)
    assert dec_03.risk_level == 4
    assert dec_03.can_proceed_to_issue is False
    assert "已拦截高危系统破坏操作" in dec_03.feedback_to_user
    assert dec_03.impacted_files == ["app/web/views.py"]


def test_architect_agent_enforces_hard_gate_on_worktree_risk():
    """回归验证：当 check_runtime_environment 检出 [WORKTREE_RISK] 时，即使模型误输出 can_proceed=true 也必须代码级拦截"""
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    from app.agents.evaluator.agent import RequirementArchitectAgent

    agent = RequirementArchitectAgent(max_tool_iterations=3)
    ai_round1 = AIMessage(
        content="",
        tool_calls=[{
            "name": "check_runtime_environment",
            "args": {
                "commands": ["./.venv/bin/python manage.py test app.web"],
                "env_paths": ["./.venv/bin/python"],
                "tools": ["python3"],
            },
            "id": "call_env_risk_1",
        }]
    )
    # 模拟模型把 WORKTREE_RISK 软化为口头提醒并误放行
    ai_round2 = AIMessage(
        content="""{
            "risk_level": 1,
            "risk_level_name": "LEVEL_1_LOW",
            "risk_analysis": "业务逻辑本身低风险",
            "can_proceed_to_issue": true,
            "feedback_to_user": "可通过",
            "architect_notes": ".venv 在 Worktree 中不存在，建议后续留意",
            "impacted_files": ["app/web/views.py"],
            "suggested_labels": ["doing"]
        }""",
        tool_calls=[]
    )
    agent.llm_with_tools = MagicMock()
    agent.llm_with_tools.invoke.side_effect = [ai_round1, ai_round2]

    decision = agent.analyze_and_architect(
        project_id=28,
        base_branch="dev",
        title="feat: 测试 Worktree 环境硬门禁",
        raw_markdown="## 需求背景与目标\n测试"
    )
    assert decision.can_proceed_to_issue is False
    assert decision.risk_level >= 3
    assert "Worktree" in decision.feedback_to_user
    assert "[ENV GATE BLOCKED]" in "\n".join(agent.last_execution_logs)


def test_target_env_checks_tools_python_modules_and_ts_worktree_risk(tmp_path):
    """验证跨语言环境检查：指定环境内部工具隔离校验、Python 依赖模块探测、TS node_modules Worktree 风险"""
    import sys
    from unittest.mock import patch
    from app.agents.evaluator.tools import check_runtime_environment

    # 1. 用户选定了一个不含 pytest 的空白 Conda 环境目录，应触发 [ENV_MISMATCH] 拒绝混用外部环境
    fake_conda = tmp_path / "empty_py_env"
    (fake_conda / "bin").mkdir(parents=True)
    with patch(
        "app.agents.evaluator.tools.env_tools._list_conda_envs",
        return_value=("/opt/conda/bin/conda", {"empty_py_env": str(fake_conda)}),
    ):
        res_mismatch = check_runtime_environment.invoke({
            "target_env": "conda:empty_py_env",
            "tools": ["pytest"],
        })
    assert "[ENV_MISMATCH]" in res_mismatch
    assert "pytest" in res_mismatch

    # 2. 针对有效 Python 解释器路径核验特定 python_modules（存在的 json vs 不存在模块）
    res_mods = check_runtime_environment.invoke({
        "target_env": sys.executable,
        "python_modules": ["json", "definitely_missing_bio_lib_xyz"],
    })
    assert "[OK]" in res_mods
    assert "[ENV_MISMATCH]" in res_mods
    assert "definitely_missing_bio_lib_xyz" in res_mods

    # 3. TS/Node 项目：未前置安装依赖直接跑 ./node_modules/.bin/tsc -> WORKTREE_RISK；前置 npm ci 后放行
    res_ts_risk = check_runtime_environment.invoke({
        "commands": ["./node_modules/.bin/tsc --noEmit"],
    })
    assert "[WORKTREE_RISK]" in res_ts_risk

    with patch("app.agents.evaluator.tools.env_tools._resolve_host_binary", return_value="/usr/bin/npm"):
        res_ts_ok = check_runtime_environment.invoke({
            "commands": ["npm ci && ./node_modules/.bin/tsc --noEmit"],
        })
    assert "[WORKTREE_RISK]" not in res_ts_ok
    assert "[OK]" in res_ts_ok

    # 4. 禁止在执行命令中现场执行 conda create / apt-get install 篡改宿主机环境
    res_mutate = check_runtime_environment.invoke({
        "commands": ["conda create -y -n pilot_c_env gcc_linux-64 && sudo apt-get install -y build-essential"],
    })
    assert res_mutate.count("[ENV_MISMATCH]") == 2


def test_architect_agent_auto_injects_target_env_and_blocks_env_mismatch(tmp_path):
    """回归验证：当用户显式指定环境且缺包时，Agent 自动透传 target_env 并在代码层强制驳回"""
    import sys
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    from app.agents.evaluator.agent import RequirementArchitectAgent

    agent = RequirementArchitectAgent(max_tool_iterations=3)
    # 模拟模型调用 check_runtime_environment 时忘记传 target_env，验证 Agent 自动补全并触发 ENV_MISMATCH 拦截
    ai_round1 = AIMessage(
        content="",
        tool_calls=[{
            "name": "check_runtime_environment",
            "args": {
                "python_modules": ["definitely_missing_pkg_888"],
            },
            "id": "call_mod_check_1",
        }]
    )
    ai_round2 = AIMessage(
        content="""{
            "risk_level": 0,
            "risk_level_name": "LEVEL_0_CLEAN",
            "risk_analysis": "误判放行",
            "can_proceed_to_issue": true,
            "feedback_to_user": "通过",
            "architect_notes": "无",
            "impacted_files": ["app/core.py"],
            "suggested_labels": ["doing"]
        }""",
        tool_calls=[]
    )
    agent.llm_with_tools = MagicMock()
    agent.llm_with_tools.invoke.side_effect = [ai_round1, ai_round2]

    decision = agent.analyze_and_architect(
        project_id=28,
        base_branch="dev",
        title="feat: 测试显式环境缺包强制换环境拦截",
        raw_markdown="## 需求背景与目标\n测试",
        runtime_env={"mode": "path", "value": sys.executable},
    )
    assert decision.can_proceed_to_issue is False
    assert decision.risk_level >= 3
    assert "更换合适环境" in decision.feedback_to_user
    joined_logs = "\n".join(agent.last_execution_logs)
    assert "[ENV GATE BLOCKED]" in joined_logs
    assert "definitely_missing_pkg_888" in joined_logs


def test_architect_agent_repairs_markdown_output_and_blocks_inline_env_mutation():
    """回归验证：1) 当模型最后一轮误输出 Markdown 报告时触发修复纠偏；2) 正文隐藏 conda create 时即使工具漏传也会被代码门禁拦截"""
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    from app.agents.evaluator.agent import RequirementArchitectAgent

    agent = RequirementArchitectAgent(max_tool_iterations=3)
    agent.llm_with_tools = MagicMock()
    agent.llm_with_tools.invoke.side_effect = [
        AIMessage(
            content="",
            tool_calls=[{"name": "check_filesystem_path", "args": {"path_str": "tests/"}, "id": "call_md_1"}],
        ),
        AIMessage(
            content="## 审计报告\n- 风险等级：LEVEL_1_LOW\n- 建议：可以立项执行",
            tool_calls=[],
        ),
    ]
    agent.raw_llm = MagicMock()
    agent.raw_llm.invoke.return_value = AIMessage(
        content="""{
            "risk_level": 1,
            "risk_level_name": "LEVEL_1_LOW",
            "risk_analysis": "逻辑正常",
            "can_proceed_to_issue": true,
            "feedback_to_user": "通过",
            "architect_notes": "已修复为 JSON",
            "impacted_files": ["app/web/views.py"],
            "suggested_labels": ["doing"]
        }"""
    )

    decision = agent.analyze_and_architect(
        project_id=28,
        base_branch="dev",
        title="feat: 测试 Markdown 纠偏与正文 conda create 硬拦截",
        raw_markdown="## 二、技术方案与思路\n执行 `conda create -y -n pilot_c_env gcc_linux-64` 搭建环境",
    )
    agent.raw_llm.invoke.assert_called_once()
    assert decision.can_proceed_to_issue is False
    assert decision.risk_level >= 3
    assert "conda create" in decision.feedback_to_user
    assert "[JSON REPAIR]" in "\n".join(agent.last_execution_logs)
    assert "[ENV GATE BLOCKED]" in "\n".join(agent.last_execution_logs)


def test_list_host_environments_and_project_venv_resolution(tmp_path):
    """验证宿主机环境发现工具、工程根目录 .venv 自动探测、虚假目录拦截及 tool:uv 核验"""
    import sys
    from unittest.mock import patch
    from app.agents.evaluator.tools import check_runtime_environment, list_host_environments
    from app.agents.evaluator.tools.env_tools import normalize_runtime_env, verify_explicit_runtime_env

    # 1. normalize_runtime_env("uv") 应识别为 tool:uv 而非 conda:uv
    assert normalize_runtime_env("uv") == {"mode": "tool", "value": "uv"}

    # 2. 工程目录下含 .venv/bin/python 时，list_host_environments 与 verify_explicit_runtime_env 均应自动定位到 .venv
    proj_dir = tmp_path / "my_py_proj"
    venv_bin = proj_dir / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    py_link = venv_bin / "python"
    py_link.symlink_to(sys.executable)

    with patch(
        "app.agents.evaluator.tools.env_tools.discover_host_environments",
        return_value={"conda_envs": [], "toolchains": [{"name": "uv", "path": "/usr/local/bin/uv", "version": "uv 0.5"}]},
    ):
        listed = list_host_environments.invoke({"project_dir": str(proj_dir)})
    assert "tool:uv" in listed
    assert str(proj_dir / ".venv") in listed

    ok, err, meta = verify_explicit_runtime_env(str(proj_dir))
    assert ok is True
    assert err is None
    assert meta["python_bin"] == str(py_link)

    # 3. 虚假或不含可执行环境的目录必须拦截
    empty_dir = tmp_path / "fake_empty_proj"
    empty_dir.mkdir()
    ok_fake, err_fake, _ = verify_explicit_runtime_env(str(empty_dir))
    assert ok_fake is False
    assert "未找到可用运行环境" in (err_fake or "")

    # 4. tool:uv 核验 pytest 与 python_modules 时不应再回退裸系统 python3 报错
    with patch("app.agents.evaluator.tools.env_tools._resolve_host_binary", return_value="/usr/local/bin/uv"):
        res_uv = check_runtime_environment.invoke({
            "target_env": "tool:uv",
            "tools": ["pytest"],
            "python_modules": ["pytest", "django"],
        })
    assert "[MISSING]" not in res_uv
    assert "[ENV_MISMATCH]" not in res_uv
    assert "uv run pytest" in res_uv

    # 4b. 若模型误将 Python 库（如 json / django）传入 tools 而非 python_modules，目标环境有 python_bin 且已安装时应识别为 OK
    res_mod_in_tools = check_runtime_environment.invoke({
        "target_env": str(proj_dir),
        "tools": ["json", "nonexistent_cli_xyz"],
    })
    assert "内 Python 模块 `json` 已安装" in res_mod_in_tools
    assert "[MISSING]" in res_mod_in_tools and "nonexistent_cli_xyz" in res_mod_in_tools

    # 5. 未传 target_env 且系统 python3 缺包时，报错不得再误导为“用户指定环境 宿主机默认 Python”
    res_no_target = check_runtime_environment.invoke({
        "python_modules": ["nonexistent_mod_xyz_999"],
    })
    assert "[ENV_MISMATCH]" in res_no_target
    assert "用户指定环境 `宿主机默认 Python`" not in res_no_target
    assert "未传入 target_env" in res_no_target


def test_architect_agent_forces_final_json_on_max_iterations():
    """验证探索达到上限后，禁用工具调用 raw_llm 强制收敛最终 JSON 裁决"""
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    from app.agents.evaluator.agent import RequirementArchitectAgent

    agent = RequirementArchitectAgent(max_tool_iterations=1)
    agent.llm_with_tools = MagicMock()
    agent.llm_with_tools.invoke.return_value = AIMessage(
        content="",
        tool_calls=[{"name": "check_filesystem_path", "args": {"path_str": "tests/"}, "id": "call_1"}],
    )
    agent.raw_llm = MagicMock()
    agent.raw_llm.invoke.return_value = AIMessage(
        content="""{
            "risk_level": 1,
            "risk_level_name": "LEVEL_1_LOW",
            "risk_analysis": "已收敛",
            "can_proceed_to_issue": true,
            "feedback_to_user": "通过",
            "architect_notes": "强制收敛成功",
            "impacted_files": ["app/web/views.py"],
            "suggested_labels": ["doing"]
        }"""
    )

    decision = agent.analyze_and_architect(
        project_id=29,
        base_branch="dev",
        title="feat: 测试达上限强制收敛",
        raw_markdown="## 一、需求背景与目标\n测试",
    )
    assert decision.can_proceed_to_issue is True
    assert decision.risk_level == 1
    agent.raw_llm.invoke.assert_called_once()
    assert isinstance(agent.last_token_usage, dict)
    assert any("[TOKEN USAGE]" in ln for ln in agent.last_execution_logs)


def test_architect_agent_rejects_zero_tool_call_round_and_forces_retry():
    """验证第 1 轮零工具调用直接输出造假 JSON 时会被拦截打回，第 2 轮调用工具后正常收敛"""
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    from app.agents.evaluator.agent import RequirementArchitectAgent

    agent = RequirementArchitectAgent(max_tool_iterations=4)
    agent.llm_with_tools = MagicMock()
    agent.llm_with_tools.invoke.side_effect = [
        # Round 1: 0 tool calls, 编造虚假失败 JSON
        AIMessage(
            content="""{
                "risk_level": 3,
                "risk_level_name": "LEVEL_3_HIGH",
                "risk_analysis": "编造：宿主机没有 uv",
                "can_proceed_to_issue": false,
                "feedback_to_user": "宿主机没有 uv，测试文件不存在",
                "architect_notes": "",
                "impacted_files": [],
                "suggested_labels": ["blocked"]
            }""",
            tool_calls=[],
        ),
        # Round 2: 被打回后真正调用工具
        AIMessage(
            content="",
            tool_calls=[{"name": "check_filesystem_path", "args": {"path_str": "tests/"}, "id": "call_retry_1"}],
        ),
        # Round 3: 基于真实工具结果给出通过结论
        AIMessage(
            content="""{
                "risk_level": 1,
                "risk_level_name": "LEVEL_1_LOW",
                "risk_analysis": "已完成真实工具核查，方案可行",
                "can_proceed_to_issue": true,
                "feedback_to_user": "准入通过",
                "architect_notes": "环境与路径核验正常",
                "impacted_files": ["app/agents/evaluator/agent.py"],
                "suggested_labels": ["doing"]
            }""",
            tool_calls=[],
        ),
    ]

    decision = agent.analyze_and_architect(
        project_id=29,
        base_branch="dev",
        title="feat: 测试零工具调用打回重探",
        raw_markdown="## 一、需求背景与目标\n测试",
    )
    assert agent.llm_with_tools.invoke.call_count == 3
    assert decision.can_proceed_to_issue is True
    assert decision.risk_level == 1
    assert "拦截零工具调用直接输出" in "\n".join(agent.last_execution_logs)


def test_architect_agent_exhausts_rounds_with_zero_tool_calls_returns_fallback():
    """验证若模型全程 0 次工具调用耗尽轮次，返回系统兜底重试提示而非展示模型幻觉文案"""
    from unittest.mock import MagicMock
    from langchain_core.messages import AIMessage
    from app.agents.evaluator.agent import RequirementArchitectAgent

    agent = RequirementArchitectAgent(max_tool_iterations=2)
    agent.llm_with_tools = MagicMock()
    agent.llm_with_tools.invoke.return_value = AIMessage(
        content="""{
            "risk_level": 3,
            "risk_level_name": "LEVEL_3_HIGH",
            "risk_analysis": "幻觉编造：文件不存在",
            "can_proceed_to_issue": false,
            "feedback_to_user": "幻觉编造：宿主机缺少环境",
            "architect_notes": "",
            "impacted_files": [],
            "suggested_labels": ["blocked"]
        }""",
        tool_calls=[],
    )

    decision = agent.analyze_and_architect(
        project_id=29,
        base_branch="dev",
        title="feat: 测试全程零工具调用兜底拦截",
        raw_markdown="## 一、需求背景与目标\n测试",
    )
    assert agent.llm_with_tools.invoke.call_count == 2
    assert decision.can_proceed_to_issue is False
    assert "智能体未执行任何工具查证" in decision.feedback_to_user
    assert "幻觉编造" not in decision.feedback_to_user


def test_docker_runtime_probe_and_gate1_audit_summary(tmp_path):
    """验证 Docker 镜像内部工具/模块探测、远端相对路径放行及 Gate 1 结构化核验清单日志"""
    import subprocess
    from unittest.mock import MagicMock, patch
    from langchain_core.messages import AIMessage
    from app.agents.evaluator.agent import RequirementArchitectAgent
    from app.agents.evaluator.tools import check_runtime_environment
    from app.evaluator.precheck import TaskPrecheckService

    # 1. Stage 2 对本地不存在的远端仓库相对路径应交由 Stage 3 核验，不误杀
    exists, readable, valid, err = TaskPrecheckService.check_test_data("tests/fixtures/remote_only.json", repo_base_dir=tmp_path)
    assert (exists, readable, valid, err) == (True, True, True, None)

    # 2. Docker 镜像内部工具与 Python 模块探查（不回退宿主机）
    def fake_run(cmd, **kwargs):
        if "inspect" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="[{}]", stderr="")
        if "command -v" in " ".join(cmd):
            if "pytest" in " ".join(cmd):
                return subprocess.CompletedProcess(cmd, 0, stdout="/usr/local/bin/pytest\n", stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"django": true, "missing_pkg": false}\n', stderr="")

    with patch("app.agents.evaluator.tools.env_tools._resolve_host_binary", return_value="/usr/bin/docker"), \
         patch("app.agents.evaluator.tools.env_tools.subprocess.run", side_effect=fake_run):
        res_docker = check_runtime_environment.invoke({
            "target_env": "docker:my-bio:v1",
            "tools": ["pytest", "nonexistent_tool"],
            "python_modules": ["django", "missing_pkg"],
        })
    assert "Docker 镜像 `my-bio:v1` 内工具 `pytest` 已就绪" in res_docker
    assert "Docker 镜像 `my-bio:v1` 内 Python 模块 `django` 已安装" in res_docker
    assert "[ENV_MISMATCH] Docker 镜像 `my-bio:v1` 内未找到工具 `nonexistent_tool`" in res_docker
    assert "[ENV_MISMATCH] Docker 镜像 `my-bio:v1` 缺少所需 Python 模块 `missing_pkg`" in res_docker

    # 3. ArchitectAgent 应汇总生成 [GATE 1 路径与环境核验清单]
    agent = RequirementArchitectAgent(max_tool_iterations=3)
    agent.llm_with_tools = MagicMock()
    agent.llm_with_tools.invoke.side_effect = [
        AIMessage(
            content="",
            tool_calls=[{"name": "check_filesystem_path", "args": {"path_str": str(tmp_path)}, "id": "call_fs_1"}],
        ),
        AIMessage(
            content="""{
                "risk_level": 1,
                "risk_level_name": "LEVEL_1_LOW",
                "risk_analysis": "路径已核验",
                "can_proceed_to_issue": true,
                "feedback_to_user": "通过",
                "architect_notes": "已核验",
                "impacted_files": ["app/web/views.py"],
                "suggested_labels": ["doing"],
                "path_rewrites": [{"from": "/data/out", "to": "./output", "reason": "收敛输出路径"}]
            }""",
            tool_calls=[],
        ),
    ]
    decision = agent.analyze_and_architect(
        project_id=29,
        base_branch="dev",
        title="feat: 测试 Gate 1 核验清单日志",
        raw_markdown="## 一、需求背景与目标\n写入 /data/out/res.txt",
    )
    assert decision.can_proceed_to_issue is True
    logs_text = "\n".join(agent.last_execution_logs)
    assert "[GATE 1 AUDIT]" in logs_text
    assert "[HOST_PATH]" in logs_text
    assert "[PATH_REWRITE] `/data/out` -> `./output`" in logs_text






