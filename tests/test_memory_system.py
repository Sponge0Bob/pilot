"""
test_memory_system.py - 智能体记忆系统、FastMCP 工具与安全钩子自动化测试套件
"""

import json
import os
import tempfile
from pathlib import Path
import pytest
from app.core.memory import mcp_server
from app.core.memory.scripts_importer import get_consolidator


class TestMemoryFilesAndStructure:
    """验证记忆系统文件物理结构与基线约束"""

    def test_memory_index_exists_and_within_limit(self):
        root = Path(__file__).resolve().parents[1]
        memory_file = root / ".agents" / "memory" / "MEMORY.md"
        assert memory_file.exists(), "MEMORY.md 必须存在"
        lines = memory_file.read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 150, f"MEMORY.md 严格限制 150 行以内，当前 {len(lines)} 行"

    def test_all_expected_topics_exist(self):
        root = Path(__file__).resolve().parents[1]
        topics_dir = root / ".agents" / "memory" / "topics"
        assert topics_dir.is_dir(), "topics 目录必须存在"

        expected_topics = [
            "git_workflow.md",
            "web_task_contract.md",
            "evaluator_architecture.md",
            "gitlab_mcp_service.md",
            "worktree_lifecycle.md",
        ]
        for topic in expected_topics:
            p = topics_dir / topic
            assert p.exists(), f"主题文件 {topic} 必须存在"
            assert p.stat().st_size > 50, f"主题文件 {topic} 内容不可为空"

    def test_hooks_json_validity_and_redlines(self):
        root = Path(__file__).resolve().parents[1]
        hooks_file = root / ".agents" / "hooks.json"
        assert hooks_file.exists(), "hooks.json 必须存在"

        with open(hooks_file, "r", encoding="utf-8") as f:
            data = json.load(f)

        assert "hooks" in data
        hook_ids = [h["id"] for h in data["hooks"]]
        assert "block-unauthorized-git-commit" in hook_ids
        assert "block-dangerous-physical-deletion" in hook_ids

    def test_skill_definition_exists(self):
        root = Path(__file__).resolve().parents[1]
        skill_file = root / ".agents" / "skills" / "memory-keeper" / "SKILL.md"
        assert skill_file.exists(), "SKILL.md 必须存在"
        content = skill_file.read_text(encoding="utf-8")
        assert "name: memory-keeper" in content


class TestConsolidateEngine:
    """验证梦境压缩与一致性检查引擎"""

    def test_consolidate_check_passes(self):
        consolidator = get_consolidator()
        passed, errors = consolidator.check()
        assert passed is True, f"Consolidate 检查未通过: {errors}"
        assert len(errors) == 0

    def test_consolidate_compacts_lines(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            mem_dir = tmp_path / ".agents" / "memory"
            mem_dir.mkdir(parents=True)
            mem_file = mem_dir / "MEMORY.md"

            # 创建包含多个连续空行与长内容的文件
            dirty_content = "# Title\n\n\n\n- Line 1\n\n\n- Line 2\n"
            mem_file.write_text(dirty_content, encoding="utf-8")

            from app.core.memory.scripts_importer import get_consolidator
            # 通过指定 root 实例化
            root = Path(__file__).resolve().parents[1]
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "consol_mod",
                root / ".agents" / "skills" / "memory-keeper" / "scripts" / "consolidate.py"
            )
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            c = mod.MemoryConsolidator(workspace_root=tmp_path, max_lines=150)
            compacted = c.compact_content(dirty_content)

            # 连续空行应被折叠为最多一个空行
            assert "\n\n\n" not in compacted
            assert "- Line 1" in compacted
            assert "- Line 2" in compacted


class TestFastMCPMemoryServer:
    """验证 Python FastMCP 记忆服务端核心工具"""

    def test_read_memory_index(self):
        res = mcp_server.read_memory_index()
        assert res["exists"] is True
        assert res["line_count"] > 0
        assert res["is_within_limit"] is True
        assert "MEMORY.md" in res["content"]

    def test_list_topics(self):
        topics = mcp_server.list_topics()
        assert len(topics) >= 5
        topic_names = [t["topic"] for t in topics]
        assert "git_workflow" in topic_names
        assert "web_task_contract" in topic_names
        assert "evaluator_architecture" in topic_names

    def test_search_topic_memory_full_and_filtered(self):
        # 1. 针对单一 topic 搜索
        res = mcp_server.search_topic_memory(topic="git_workflow", query="commit")
        assert len(res) == 1
        assert res[0]["topic"] == "git_workflow"
        assert res[0]["matched_count"] > 0

        # 2. 全库检索关键词
        all_res = mcp_server.search_topic_memory(query="StratisVibe")
        matched_topics = [r["topic"] for r in all_res]
        assert "web_task_contract" in matched_topics

    def test_safe_topic_path_traversal_prevention(self):
        # 试图通过 ../ 越权读取或者跳出目录必须被抛出异常
        with pytest.raises(ValueError):
            mcp_server._safe_topic_path("../../../etc/passwd")

        with pytest.raises(ValueError):
            mcp_server._safe_topic_path("sub/topic")

        with pytest.raises(ValueError):
            mcp_server._safe_topic_path("test\\hack")

    def test_record_memory_updates_topic(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # 模拟一个独立 topics 目录测试 record_memory 逻辑
            test_topic = "_test_dynamic_note"
            res = mcp_server.record_memory(
                topic=test_topic,
                note="测试自动持久化架构事实",
                section="## 99. 测试动态章节"
            )
            assert res["success"] is True

            # 验证写入成功
            search_res = mcp_server.search_topic_memory(topic=test_topic, query="测试自动持久化")
            assert len(search_res) == 1
            assert search_res[0]["matched_count"] > 0

            # 清理生成的临时测试 topic 文件并触发整理消除死链
            test_file = Path(res["file_path"])
            if test_file.exists():
                test_file.unlink()
            get_consolidator().consolidate()

    def test_record_memory_line_anchored_regex_does_not_tear_heading(self):
        """验证使用行首锚定正则插入，绝不将既有标题行撕裂拆分"""
        test_topic = "_test_heading_tear"
        TOPICS_DIR = Path(__file__).resolve().parents[1] / ".agents" / "memory" / "topics"
        target_file = TOPICS_DIR / f"{test_topic}.md"

        try:
            # 预置包含复合标题的主题文件
            initial_content = (
                f"# {test_topic} 标题测试\n\n"
                "## 1. 核心架构与隔离哲学说明\n"
                "- 原有配置条目 1\n"
                "- 原有配置条目 2\n\n"
                "## 2. 下游其它章节\n"
                "- 其它内容\n"
            )
            target_file.write_text(initial_content, encoding="utf-8")

            # 针对 "核心架构" 进行匹配插入
            res = mcp_server.record_memory(
                topic=test_topic,
                note="追加的全新架构事实条目",
                section="核心架构"
            )
            assert res["success"] is True

            updated_content = target_file.read_text(encoding="utf-8")
            # 标题必须保持完整，绝不能被切断为 "## 1. 核心架构" 和 "与隔离哲学说明"
            assert "## 1. 核心架构与隔离哲学说明" in updated_content
            # 新条目必须位于原有条目之后、第 2 章节之前
            pos_entry2 = updated_content.find("- 原有配置条目 2")
            pos_new = updated_content.find("- 追加的全新架构事实条目")
            pos_sec2 = updated_content.find("## 2. 下游其它章节")
            assert pos_entry2 < pos_new < pos_sec2
        finally:
            if target_file.exists():
                target_file.unlink()
            get_consolidator().consolidate()

    def test_mcp_server_cli_commands(self, monkeypatch, capsys):
        """验证 MCP 服务的 CLI 命令 (index, list, query, record)"""
        import sys

        # 1. list
        monkeypatch.setattr(sys, "argv", ["mcp_server", "list", "--json"])
        mcp_server.main()
        captured = capsys.readouterr()
        topics_data = json.loads(captured.out)
        assert isinstance(topics_data, list)
        assert len(topics_data) >= 5

        # 2. index
        monkeypatch.setattr(sys, "argv", ["mcp_server", "index", "--json"])
        mcp_server.main()
        captured = capsys.readouterr()
        index_data = json.loads(captured.out)
        assert index_data["exists"] is True
        assert index_data["line_count"] > 0

        # 3. query
        monkeypatch.setattr(sys, "argv", ["mcp_server", "query", "StratisVibe", "--json"])
        mcp_server.main()
        captured = capsys.readouterr()
        query_data = json.loads(captured.out)
        assert isinstance(query_data, list)
        assert any(r["topic"] == "web_task_contract" for r in query_data)


class TestConsolidateImprovements:
    """验证 consolidate 引擎优化项：正则提取、结构感知压缩与表格插入健壮性"""

    def test_extract_topic_summary_regex_preserves_numbers_and_words(self):
        root = Path(__file__).resolve().parents[1]
        consolidator = get_consolidator()

        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "sample_topic.md"
            # 测试 1: 带有数字开头的版本与日期条目
            p.write_text("# 样本模块\n- 10. 2026-11-26 3D 渲染引擎发布\n", encoding="utf-8")
            title, desc = consolidator.extract_topic_summary(p)
            assert title == "样本模块"
            assert "2026-11-26" in desc
            assert "3D" in desc

            # 测试 2: 带有 3D 词汇且无数字序号的条目
            p.write_text("# 样本模块 2\n- 3D 物理模拟管线集成\n", encoding="utf-8")
            title, desc = consolidator.extract_topic_summary(p)
            assert "3D" in desc
            assert desc.startswith("3D")

    def test_structure_aware_compaction_preserves_essential_sections_and_blank_lines(self):
        consolidator = get_consolidator()

        # 构造超过 150 行且包含必需 CommonMark 空行与三大核心章节的内容
        lines = [
            "# ab-pilot 智能体核心架构记忆索引 (MEMORY.md)",
            "",
            "> 简介说明行",
            "",
            "## 1. 细分主题记忆导航 (Topic Pointers)",
            "",
            "| 记忆主题文件 | 核心内容与关注点 | 关键约束与落地状态 |",
            "| :--- | :--- | :--- |",
            "| [git_workflow.md](topics/git_workflow.md) | Git 工作流 | 提交契约 |",
            "",
            "## 2. 系统当前已落地模块架构快照 (Architecture Snapshot)",
            "",
        ]
        # 添加 140 行快照条目
        for i in range(140):
            lines.append(f"- 模块条目 {i}: 描述细节内容")

        lines.extend([
            "",
            "## 3. 核心技术决策基线 (ADRs)",
            "",
            "1. **决策项一**：必须等待人工验收授权；",
            "2. **决策项二**：严禁未经确认删除资产。",
        ])

        long_content = "\n".join(lines)
        assert len(long_content.splitlines()) > 150

        compacted = consolidator.structure_aware_compact(long_content)

        # 必须完整保留 ADR 章节与尾部决策，绝不能被 lines[:150] 暴力砍掉
        assert "## 3. 核心技术决策基线 (ADRs)" in compacted
        assert "决策项一" in compacted
        assert "决策项二" in compacted
        # 必须保留 CommonMark 必需的单个空行
        assert "\n\n" in compacted
        assert "## 1. 细分主题记忆导航 (Topic Pointers)" in compacted

    def test_table_insertion_into_uninitialized_or_empty_table(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            mem_dir = tmp_path / ".agents" / "memory"
            topics_dir = mem_dir / "topics"
            topics_dir.mkdir(parents=True)

            # 创建两个物理 topic
            (topics_dir / "alpha_mod.md").write_text("# Alpha 模块\n- 1. Alpha 核心能力\n", encoding="utf-8")
            (topics_dir / "beta_mod.md").write_text("# Beta 模块\n- 1. Beta 核心能力\n", encoding="utf-8")

            # 创建仅包含导航章节但无表格的 MEMORY.md
            mem_file = mem_dir / "MEMORY.md"
            mem_file.write_text(
                "# Title\n\n## 1. 细分主题记忆导航 (Topic Pointers)\n\n## 2. 快照\n- 模块 1\n",
                encoding="utf-8"
            )

            import importlib.util
            root = Path(__file__).resolve().parents[1]
            spec = importlib.util.spec_from_file_location(
                "consol_mod",
                root / ".agents" / "skills" / "memory-keeper" / "scripts" / "consolidate.py"
            )
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            c = mod.MemoryConsolidator(workspace_root=tmp_path, max_lines=150)

            c.consolidate()
            new_content = mem_file.read_text(encoding="utf-8")

            # 验证新表格被自动创建并插入了缺失的主题
            assert "| [alpha_mod.md](topics/alpha_mod.md)" in new_content
            assert "| [beta_mod.md](topics/beta_mod.md)" in new_content
            assert "| :--- | :--- | :--- |" in new_content
            assert "## 2. 快照" in new_content

