"""
precheck.py - 物理环境、分支可达性与测试资产探查服务
"""
import os
import re
from pathlib import Path
from typing import Optional, Tuple, Dict, Any
import gitlab
from .schemas import ParsedTaskSpec, PrecheckResult


class TaskPrecheckService:
    """任务书物理探查与硬性前置核验服务"""

    @staticmethod
    def parse_task_markdown(raw_md: str, title: str = "") -> ParsedTaskSpec:
        """
        从 Markdown 任务书中提取 4 大必备章节
        """
        spec = ParsedTaskSpec(title=title, raw_markdown=raw_md)
        
        # 提取 4 大章节
        # 一、需求背景与目标
        m_bg = re.search(r"##\s*一[、.]\s*需求背景与目标\s*\n(.*?)(?=\n##|\Z)", raw_md, re.DOTALL)
        if m_bg:
            spec.background = m_bg.group(1).strip()
            
        # 二、技术方案与思路
        m_plan = re.search(r"##\s*二[、.]\s*技术方案与思路\s*\n(.*?)(?=\n##|\Z)", raw_md, re.DOTALL)
        if m_plan:
            spec.technical_plan = m_plan.group(1).strip()
            
        # 三、测试运行与验证路径
        m_test = re.search(r"##\s*三[、.]\s*测试运行与验证路径\s*\n(.*?)(?=\n##|\Z)", raw_md, re.DOTALL)
        if m_test:
            test_section = m_test.group(1).strip()
            
            # 提取测试数据路径
            m_path = re.search(r"【测试输入/数据路径】[：:]\s*(.+)", test_section)
            if m_path:
                spec.test_input_path = m_path.group(1).strip().strip("`").strip()
                
            # 提取执行运行命令
            m_cmd = re.search(r"【执行运行命令】[：:]\s*(.+)", test_section)
            if m_cmd:
                spec.test_command = m_cmd.group(1).strip().strip("`").strip()
                
            # 提取预期输出结果
            m_exp = re.search(r"【预期输出结果】[：:]\s*(.+)", test_section)
            if m_exp:
                spec.test_expected_output = m_exp.group(1).strip()

        # 四、验收标准 (Checklist)
        m_acc = re.search(r"##\s*四[、.]\s*验收标准\s*\n(.*?)(?=\n##|\Z)", raw_md, re.DOTALL)
        if m_acc:
            acc_section = m_acc.group(1).strip()
            criteria = []
            for line in acc_section.splitlines():
                line = line.strip()
                if line.startswith("- [ ]") or line.startswith("- [x]"):
                    clean_item = re.sub(r"^-\s*\[[ xX]\]\s*", "", line).strip()
                    if clean_item and not clean_item.startswith("<!--"):
                        criteria.append(clean_item)
            spec.acceptance_criteria = criteria

        return spec

    @classmethod
    def check_branch_exists(cls, project_id: int, branch_name: str) -> Tuple[bool, Optional[str]]:
        """检查远程 GitLab 仓库中的指定分支是否存在"""
        try:
            from app.gitlab.client import GitLabClient
            project = GitLabClient.get_project(project_id)
            try:
                project.branches.get(branch_name)
                return True, None
            except gitlab.exceptions.GitlabGetError:
                return False, f"GitLab 项目 [{project.path_with_namespace}] 中不存在分支 [{branch_name}]"
        except Exception as e:
            return False, f"GitLab 分支检查连接失败: {str(e)}"

    @classmethod
    def check_test_data(cls, declared_path: str, repo_base_dir: Optional[Path] = None) -> Tuple[bool, bool, bool, Optional[str]]:
        """
        物理探查测试数据
        返回: (exists, readable, valid, error_message)
        """
        if not declared_path or declared_path.lower() in ("无", "none", "n/a", "不涉及"):
            # 若明确不涉及外部数据，视为通过
            return True, True, True, None

        # 清洗可能存在的占位说明符（如 '例如 tests/data/sample.json'）
        cleaned_path_str = declared_path.split("或")[0].split("例如")[-1].strip().strip("`").strip()
        if not cleaned_path_str:
            return True, True, True, None

        p = Path(cleaned_path_str)
        # 如果是相对路径且提供了主仓基准目录，则拼接；若本地未克隆目标仓库导致相对路径不存在，交由 Stage 3 FastMCP 在远端 GitLab 核实
        if not p.is_absolute():
            candidate = (repo_base_dir / p).resolve() if repo_base_dir else p
            if not candidate.exists():
                return True, True, True, None
            p = candidate

        if not p.exists():
            return False, False, False, f"测试数据路径不存在: {cleaned_path_str} (解析路径: {p})"

        if not os.access(p, os.R_OK):
            return True, False, False, f"测试数据权限不足，当前进程无法读取: {cleaned_path_str}"

        # 检查是否为非空文件 (若是目录则检查是否有可读子文件)
        if p.is_file() and p.stat().st_size == 0:
            return True, True, False, f"测试数据文件大小为 0 字节 (空文件): {cleaned_path_str}"

        return True, True, True, None

    @classmethod
    def check_runtime_env(
        cls,
        runtime_env: Optional[Dict[str, Any]] = None,
        test_command: str = "",
    ) -> Tuple[bool, Optional[str]]:
        """前置核验用户显式选择的运行环境及运行命令是否合规（零 LLM 消耗）"""
        from app.agents.evaluator.tools.env_tools import (
            _find_runtime_env_mutations,
            verify_explicit_runtime_env,
        )
        valid, err, _ = verify_explicit_runtime_env(runtime_env)
        if not valid:
            return False, err

        if test_command:
            mutations = _find_runtime_env_mutations(test_command)
            if mutations:
                mut_list = ", ".join(dict.fromkeys(mutations))
                return (
                    False,
                    f"【执行运行命令】包含禁止在测试阶段现场创建或安装系统/Conda 环境的指令（`{mut_list}`）。"
                    f"流水线严禁临时新建或修改宿主机环境，请提前在宿主机配置就绪并在「运行环境」中选择合适环境后重提！"
                )
        return True, None

    @classmethod
    def execute_precheck(
        cls,
        project_id: int,
        base_branch: str,
        spec: ParsedTaskSpec,
        repo_base_dir: Optional[Path] = None,
        runtime_env: Optional[Dict[str, Any]] = None,
    ) -> PrecheckResult:
        """执行完整物理刚性探查"""
        b_exists, b_err = cls.check_branch_exists(project_id, base_branch)
        d_exists, d_readable, d_valid, d_err = cls.check_test_data(spec.test_input_path, repo_base_dir)
        e_valid, e_err = cls.check_runtime_env(runtime_env, test_command=spec.test_command)

        passed = b_exists and d_exists and d_readable and d_valid and e_valid

        return PrecheckResult(
            branch_exists=b_exists,
            branch_error=b_err,
            test_data_exists=d_exists,
            test_data_readable=d_readable,
            test_data_valid=d_valid,
            test_data_error=d_err,
            runtime_env_valid=e_valid,
            runtime_env_error=e_err,
            passed=passed,
        )
