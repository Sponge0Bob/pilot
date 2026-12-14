#!/usr/bin/env python3
"""
consolidate.py - ab-pilot 记忆系统整合与梦境压缩引擎 (Dreaming Engine)

功能:
1. 校验 .agents/memory/MEMORY.md 行数硬性约束 (<= 150 行)
2. 核验 MEMORY.md 中的主题链接与 .agents/memory/topics/ 物理文件的双向一致性
3. 自动去重、消除冗余空行、紧凑化表格与章节
4. 提供 CLI (--check, --fix) 与 Python API (MemoryConsolidator)
"""

import argparse
import logging
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)


class MemoryConsolidator:
    """记忆整理器，负责维持高信噪比的精简记忆索引"""

    MAX_LINES_DEFAULT = 150

    def __init__(self, workspace_root: Optional[Path] = None, max_lines: int = MAX_LINES_DEFAULT):
        if workspace_root is None:
            # 默认假设当前脚本位于 .agents/skills/memory-keeper/scripts/
            current_file = Path(__file__).resolve()
            # 向上跳 4 级到达项目根目录
            self.root = current_file.parents[4]
        else:
            self.root = Path(workspace_root).resolve()

        self.memory_dir = self.root / ".agents" / "memory"
        self.topics_dir = self.memory_dir / "topics"
        self.memory_file = self.memory_dir / "MEMORY.md"
        self.max_lines = max_lines

    def get_existing_topics(self) -> Dict[str, Path]:
        """获取物理存在的 topic 文件字典 {topic_name: Path}"""
        if not self.topics_dir.exists():
            return {}
        topics = {}
        for p in sorted(self.topics_dir.glob("*.md")):
            topics[p.stem] = p
        return topics

    def parse_referenced_topics(self, content: str) -> Set[str]:
        """从 MEMORY.md 内容中解析出引用的主题文件名"""
        # 匹配诸如 [git_workflow.md](topics/git_workflow.md) 或 topics/xxx.md
        matches = re.findall(r"topics/([a-zA-Z0-9_\-]+)\.md", content)
        return set(matches)

    def extract_topic_summary(self, topic_path: Path) -> Tuple[str, str]:
        """从主题文件中提取一级标题与一句话摘要"""
        if not topic_path.exists():
            return topic_path.stem, "未知主题"
        lines = topic_path.read_text(encoding="utf-8").splitlines()
        title = topic_path.stem
        desc = ""
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("# ") and not desc:
                title_match = stripped.lstrip("# ").strip()
                title = title_match.split("(")[0].strip() or title
            elif stripped.startswith("- ") or stripped.startswith("* ") or re.match(r"^\d+\.\s", stripped):
                if not desc:
                    desc = re.sub(r"^[\s\-*]*(?:\d+\.)?\s*", "", stripped)
                    desc = re.sub(r"[*`_]", "", desc)[:40]
        if not desc:
            desc = "核心决策与规范定义"
        return title, desc

    def check(self) -> Tuple[bool, List[str]]:
        """检查 MEMORY.md 是否合规"""
        errors = []
        if not self.memory_file.exists():
            errors.append(f"MEMORY.md 不存在: {self.memory_file}")
            return False, errors

        content = self.memory_file.read_text(encoding="utf-8")
        lines = content.splitlines()
        line_count = len(lines)

        if line_count > self.max_lines:
            errors.append(
                f"MEMORY.md 超过行数上限: 当前 {line_count} 行，上限 {self.max_lines} 行"
            )

        existing_topics = self.get_existing_topics()
        referenced_topics = self.parse_referenced_topics(content)

        # 检查死链
        for ref in referenced_topics:
            if ref not in existing_topics:
                errors.append(f"MEMORY.md 引用了不存在的主题文件: topics/{ref}.md")

        # 检查未收录的主题
        for topic_name in existing_topics:
            if topic_name not in referenced_topics:
                errors.append(f"物理主题文件未在 MEMORY.md 中建立索引: topics/{topic_name}.md")

        return len(errors) == 0, errors

    def compact_content(self, content: str) -> str:
        """消除多余空行和行内重复内容"""
        lines = content.splitlines()
        result: List[str] = []
        prev_blank = False

        for line in lines:
            is_blank = len(line.strip()) == 0
            if is_blank:
                if not prev_blank and result:
                    result.append("")
                prev_blank = True
            else:
                result.append(line.rstrip())
                prev_blank = False

        return "\n".join(result).strip() + "\n"

    def structure_aware_compact(self, content: str) -> str:
        """
        结构感知紧凑化：
        1. 折叠连续空行（保留 CommonMark 必需的单个空行）
        2. 裁剪冗长的引用说明与过长描述
        3. 坚决保留三大核心章节：导航 (Nav)、快照 (Snapshot)、技术决策 (ADRs)
        4. 严禁无脑截断末尾或抹除全部空行
        """
        compacted = self.compact_content(content)
        lines = compacted.splitlines()

        if len(lines) <= self.max_lines:
            return compacted

        # 结构化轻量精简：缩短超长说明或引用，但坚决保留空行与关键章节结构
        trimmed_lines = []
        for l in lines:
            stripped = l.strip()
            # 缩减超长引用行
            if stripped.startswith("> ") and len(l) > 100:
                trimmed_lines.append(l[:97] + "...")
            else:
                trimmed_lines.append(l)

        compacted = self.compact_content("\n".join(trimmed_lines))
        lines = compacted.splitlines()

        if len(lines) > self.max_lines:
            warning_msg = (
                f"MEMORY.md 行数 ({len(lines)}) 超过上限 ({self.max_lines})，"
                f"已执行结构化压缩并保留关键章节 (Nav, Snapshot, ADRs) 与必需空行，请注意适时精简"
            )
            logger.warning(warning_msg)
            print(f"[WARN] {warning_msg}", file=sys.stderr)

        return compacted

    def consolidate(self) -> bool:
        """执行记忆整合与修复"""
        if not self.memory_file.exists():
            return False

        content = self.memory_file.read_text(encoding="utf-8")
        existing_topics = self.get_existing_topics()
        referenced_topics = self.parse_referenced_topics(content)

        # 1. 清理死链 (引用的 topic 文件物理上已被删除)
        dead_topics = [ref for ref in referenced_topics if ref not in existing_topics]
        if dead_topics:
            lines = content.splitlines()
            cleaned_lines = []
            for l in lines:
                is_dead = False
                for d in dead_topics:
                    if f"topics/{d}.md" in l:
                        is_dead = True
                        break
                if not is_dead:
                    cleaned_lines.append(l)
            content = "\n".join(cleaned_lines)

        # 2. 补充未收录的主题 (兼容多种表格格式与初始空表状态)
        referenced_topics = self.parse_referenced_topics(content)
        missing = [t for t in sorted(existing_topics.keys()) if t not in referenced_topics]
        if missing:
            table_lines = []
            for t in missing:
                t_path = existing_topics[t]
                title, desc = self.extract_topic_summary(t_path)
                table_lines.append(f"| [{t}.md](topics/{t}.md) | {title} | {desc} |")

            lines = content.splitlines()
            sep_idx = None
            for idx, line in enumerate(lines):
                # 兼容形如 | :--- | :--- | 或 |---|---| 等各种表格分隔线
                if re.match(r"^\|(?:\s*:?-+:?\s*\|)+\s*$", line.strip()):
                    sep_idx = idx
                    break

            if sep_idx is not None:
                # 找到该表格中所有以 | 开头的连续行
                last_table_idx = sep_idx
                for idx in range(sep_idx + 1, len(lines)):
                    if lines[idx].strip().startswith("|"):
                        last_table_idx = idx
                    else:
                        break
                # 在表格末行后追加缺失主题行
                lines[last_table_idx + 1:last_table_idx + 1] = table_lines
                content = "\n".join(lines)
            else:
                # 表格尚未初始化，尝试在导航章节标题后构建标准表格
                nav_idx = None
                for idx, line in enumerate(lines):
                    if re.match(r"^##\s+.*(?:Topic Pointers|主题记忆导航|主题导航|Topics)", line.strip(), re.IGNORECASE) or re.match(r"^##\s+1\.", line.strip()):
                        nav_idx = idx
                        break

                table_header = [
                    "",
                    "| 记忆主题文件 | 核心内容与关注点 | 关键约束与落地状态 |",
                    "| :--- | :--- | :--- |"
                ] + table_lines

                if nav_idx is not None:
                    lines[nav_idx + 1:nav_idx + 1] = table_header
                    content = "\n".join(lines)
                else:
                    # 全无导航章节，在文件尾部创建导航章节与表格
                    fallback_block = [
                        "",
                        "---",
                        "",
                        "## 1. 细分主题记忆导航 (Topic Pointers)",
                    ] + table_header
                    lines.extend(fallback_block)
                    content = "\n".join(lines)

        # 3. 结构感知梦境紧凑化 (安全保留关键章节与 CommonMark 单空行)
        compacted = self.structure_aware_compact(content)

        self.memory_file.write_text(compacted, encoding="utf-8")
        return True


def main() -> int:
    parser = argparse.ArgumentParser(description="ab-pilot 记忆系统整合与梦境整理 CLI")
    parser.add_argument("--check", action="store_true", help="校验 MEMORY.md 格式与行数限制")
    parser.add_argument("--fix", action="store_true", help="自动修复并压缩 MEMORY.md")
    parser.add_argument("--max-lines", type=int, default=150, help="行数上限 (默认 150)")
    parser.add_argument("--root", type=str, default=None, help="项目根路径")

    args = parser.parse_args()
    root_path = Path(args.root) if args.root else None
    consolidator = MemoryConsolidator(workspace_root=root_path, max_lines=args.max_lines)

    if args.fix:
        success = consolidator.consolidate()
        if not success:
            print("[ERROR] 整理失败：无法读写 MEMORY.md", file=sys.stderr)
            return 1
        print("[SUCCESS] 记忆已自动整合与紧凑化。")

    # 执行检查
    passed, errors = consolidator.check()
    if not passed:
        print("[WARN] 记忆检查未通过：", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"[OK] 记忆索引合规，主题双向索引完备 (行数: {len(consolidator.memory_file.read_text(encoding='utf-8').splitlines())}/{args.max_lines})。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
