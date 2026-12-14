"""
mcp_server.py - 基于 Python 原生 FastMCP 的项目架构记忆服务
特性:
1. 100% 原生支持 Python mcp 框架 (FastMCP)，收敛于 uv 虚拟环境
2. 提供对 .agents/memory/ 体系的标准化读、查、记、列举工具
3. 严格安全审计，绝对防范路径穿越 (Path Traversal)
4. 深度联动 Dreaming 机制与 consolidate 压缩引擎
"""

import argparse
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
from mcp.server.fastmcp import FastMCP

logger = logging.getLogger(__name__)

# 初始化 FastMCP 服务实例
mcp = FastMCP(
    "Memory-Keeper-MCP",
    dependencies=["pydantic>=2.14.0"]
)

# 定位项目根路径与记忆目录
PROJECT_ROOT = Path(__file__).resolve().parents[3]
MEMORY_DIR = PROJECT_ROOT / ".agents" / "memory"
TOPICS_DIR = MEMORY_DIR / "topics"
INDEX_FILE = MEMORY_DIR / "MEMORY.md"


def _safe_topic_path(topic_name: str) -> Path:
    """安全解析主题文件路径，严防跨目录越权访问"""
    raw = topic_name.strip()
    if "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError(f"非法主题标识符: 禁止包含路径分隔符或父级跳转 '{raw}'")

    clean_name = raw if raw.endswith(".md") else f"{raw}.md"
    target = (TOPICS_DIR / clean_name).resolve()
    topics_resolved = TOPICS_DIR.resolve()

    if not str(target).startswith(str(topics_resolved)):
        raise ValueError(f"安全越权违规: 路径试图脱离 topics 目录 '{raw}'")

    return target


@mcp.tool()
def read_memory_index() -> Dict[str, Any]:
    """
    读取 ab-pilot 项目的全局记忆总索引 (MEMORY.md)。
    用于在智能体启动或任务开始前快速获取已落地模块快照与规则导航。
    """
    if not INDEX_FILE.exists():
        return {
            "exists": False,
            "path": str(INDEX_FILE),
            "line_count": 0,
            "max_lines": 150,
            "content": "",
            "error": "MEMORY.md 索引文件不存在"
        }

    content = INDEX_FILE.read_text(encoding="utf-8")
    lines = content.splitlines()
    line_count = len(lines)

    return {
        "exists": True,
        "path": str(INDEX_FILE),
        "line_count": line_count,
        "max_lines": 150,
        "is_within_limit": line_count <= 150,
        "content": content
    }


@mcp.tool()
def list_topics() -> List[Dict[str, Any]]:
    """
    列举当前 .agents/memory/topics/ 中所有可用的细分主题记忆。
    """
    if not TOPICS_DIR.exists():
        return []

    results = []
    for p in sorted(TOPICS_DIR.glob("*.md")):
        content = p.read_text(encoding="utf-8")
        lines = content.splitlines()
        title = p.stem
        desc = ""
        for line in lines:
            s = line.strip()
            if s.startswith("# ") and not desc:
                title = s.lstrip("# ").strip()
            elif (s.startswith("- ") or s.startswith("1. ")) and not desc:
                desc = re.sub(r"^[\s\-*]*(?:\d+\.)?\s*", "", s)
                desc = re.sub(r"[*`_]", "", desc).strip()[:80]

        results.append({
            "topic": p.stem,
            "title": title,
            "description": desc or "暂无详细描述",
            "file_name": p.name,
            "line_count": len(lines),
            "path": str(p)
        })

    return results


@mcp.tool()
def search_topic_memory(topic: Optional[str] = None, query: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    按主题或关键词检索记忆内容。
    参数:
        topic: 目标主题名 (如 git_workflow, web_task_contract 等)，留空表示全库检索
        query: 检索关键词，支持不区分大小写模糊匹配
    """
    results: List[Dict[str, Any]] = []

    # 确定待搜索的文件清单
    target_files: List[Path] = []
    if topic:
        path = _safe_topic_path(topic)
        if path.exists():
            target_files.append(path)
        else:
            return [{"topic": topic, "error": f"主题文件不存在: {topic}.md", "matches": []}]
    else:
        if TOPICS_DIR.exists():
            target_files = sorted(TOPICS_DIR.glob("*.md"))

    q_lower = query.strip().lower() if query else ""

    for file_path in target_files:
        content = file_path.read_text(encoding="utf-8")
        lines = content.splitlines()

        if not q_lower:
            # 没有关键词，返回完整文件
            results.append({
                "topic": file_path.stem,
                "file_name": file_path.name,
                "path": str(file_path),
                "full_content": content,
                "matched_count": len(lines),
                "snippets": lines[:30]
            })
        else:
            # 关键词过滤
            matched_snippets = []
            for i, line in enumerate(lines, 1):
                if q_lower in line.lower():
                    # 抓取上下文行
                    start = max(0, i - 2)
                    end = min(len(lines), i + 2)
                    snippet = "\n".join(lines[start:end])
                    matched_snippets.append({"line_num": i, "snippet": snippet})

            if matched_snippets:
                results.append({
                    "topic": file_path.stem,
                    "file_name": file_path.name,
                    "path": str(file_path),
                    "matched_count": len(matched_snippets),
                    "snippets": matched_snippets
                })

    return results


@mcp.tool()
def record_memory(topic: str, note: str, section: Optional[str] = None) -> Dict[str, Any]:
    """
    记录或更新新的架构事实、接口变更或技术决策到对应主题记忆中。
    参数:
        topic: 目标主题名 (如 git_workflow, evaluator_architecture, 或新主题名)
        note: 记录的正文或条目说明 (Markdown 格式)
        section: 指定写入的 Markdown 二级标题 (如 '## 核心架构'，若不存在则追加)
    """
    TOPICS_DIR.mkdir(parents=True, exist_ok=True)
    target_path = _safe_topic_path(topic)

    note_clean = note.strip()
    if not note_clean:
        return {"success": False, "error": "记录内容不能为空"}

    if not target_path.exists():
        # 新建主题文件
        header = f"# {topic} 架构与决策记忆 ({topic})\n\n"
        if section:
            sec_header = section if section.startswith("#") else f"## {section}"
            body = f"{header}{sec_header}\n- {note_clean}\n"
        else:
            body = f"{header}## 1. 架构记录\n- {note_clean}\n"
        target_path.write_text(body, encoding="utf-8")
    else:
        # 已有主题文件
        old_content = target_path.read_text(encoding="utf-8")
        lines = old_content.splitlines(keepends=True)

        inserted_successfully = False
        if section:
            clean_sec = section.lstrip("#").strip()
            # 严格以行首标题模式搜索，避免撕裂标题行
            sec_pattern = re.compile(r"^#{1,6}\s+.*?" + re.escape(clean_sec), re.IGNORECASE)

            heading_idx = None
            for idx, line in enumerate(lines):
                if sec_pattern.match(line.strip()):
                    heading_idx = idx
                    break

            if heading_idx is not None:
                # 寻找该 section 结束位置（下一个同级或更高级标题、水平线或文件末尾）
                next_sec_idx = len(lines)
                for idx in range(heading_idx + 1, len(lines)):
                    if re.match(r"^#{1,6}\s+", lines[idx].strip()) or re.match(r"^---\s*$", lines[idx].strip()):
                        next_sec_idx = idx
                        break

                # 寻找该 section 下的最后一个非空列表项行
                last_content_idx = heading_idx
                for idx in range(heading_idx + 1, next_sec_idx):
                    if lines[idx].strip():
                        last_content_idx = idx

                # 在最后内容后干净追加列表项，决不撕裂标题行
                insert_line = f"- {note_clean}\n"
                lines.insert(last_content_idx + 1, insert_line)
                inserted_successfully = True

        if not inserted_successfully:
            if section:
                sec_header = section if section.startswith("#") else f"## {section}"
                new_block = f"\n\n{sec_header}\n- {note_clean}\n"
                new_content = "".join(lines).rstrip() + new_block
            else:
                new_content = "".join(lines).rstrip() + f"\n- {note_clean}\n"
            target_path.write_text(new_content, encoding="utf-8")
        else:
            target_path.write_text("".join(lines), encoding="utf-8")

    # 尝试触发 consolidate 保持一致性
    try:
        from .scripts_importer import get_consolidator
        consolidator = get_consolidator()
        consolidator.consolidate()
    except Exception as e:
        logger.warning(f"自动 Consolidate 警告 (不影响记录持久化): {e}")

    return {
        "success": True,
        "topic": topic,
        "file_path": str(target_path),
        "note_length": len(note_clean)
    }


def main():
    """CLI 入口，支持终端命令行交互与 FastMCP 服务端模式"""
    # 无参数调用时默认启动 FastMCP stdio 服务
    if len(sys.argv) == 1:
        mcp.run()
        return

    parser = argparse.ArgumentParser(
        description="ab-pilot 项目架构记忆服务 CLI / FastMCP 服务端",
        prog="mcp_server"
    )
    subparsers = parser.add_subparsers(dest="subcommand", help="子命令")

    # 1. index
    p_index = subparsers.add_parser("index", help="读取全局记忆总索引 (MEMORY.md)")
    p_index.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 2. list
    p_list = subparsers.add_parser("list", help="列举所有细分主题记忆")
    p_list.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 3. query
    p_query = subparsers.add_parser("query", help="按主题或关键词检索记忆")
    p_query.add_argument("query", nargs="?", default=None, help="检索关键词")
    p_query.add_argument("-q", "--query-str", dest="query_opt", default=None, help="检索关键词")
    p_query.add_argument("-t", "--topic", default=None, help="指定主题名 (可选)")
    p_query.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 4. record
    p_record = subparsers.add_parser("record", help="记录/追加架构记忆到指定主题")
    p_record.add_argument("topic", nargs="?", default=None, help="目标主题名")
    p_record.add_argument("note", nargs="?", default=None, help="记录正文")
    p_record.add_argument("-t", "--topic-opt", dest="topic_opt", default=None, help="目标主题名")
    p_record.add_argument("-n", "--note-opt", dest="note_opt", default=None, help="记录正文")
    p_record.add_argument("-s", "--section", default=None, help="指定二级标题章节 (可选)")
    p_record.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    # 5. serve
    subparsers.add_parser("serve", help="以 FastMCP stdio 模式启动服务端")

    args = parser.parse_args()

    if args.subcommand == "serve":
        mcp.run()
        return

    if args.subcommand == "index":
        res = read_memory_index()
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            if not res.get("exists"):
                print(f"[ERROR] {res.get('error')}", file=sys.stderr)
                sys.exit(1)
            print(f"=== MEMORY.md (行数: {res['line_count']}/150, 合规: {res['is_within_limit']}) ===\n")
            print(res["content"])
        return

    if args.subcommand == "list":
        topics = list_topics()
        if args.json:
            print(json.dumps(topics, ensure_ascii=False, indent=2))
        else:
            print(f"=== 细分主题记忆清单 (共 {len(topics)} 项) ===")
            for t in topics:
                print(f"- {t['topic']}: {t['title']} ({t['line_count']} 行)")
                print(f"  {t['description']}")
        return

    if args.subcommand == "query":
        query_text = args.query_opt or args.query
        res = search_topic_memory(topic=args.topic, query=query_text)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"=== 检索结果 (共 {len(res)} 个主题匹配) ===")
            for item in res:
                if "error" in item:
                    print(f"[!] {item['topic']}: {item['error']}")
                else:
                    print(f"[{item['topic']}] 匹配数: {item.get('matched_count', 0)}")
                    for s in item.get("snippets", []):
                        if isinstance(s, dict):
                            print(f"  L{s['line_num']}:\n{s['snippet']}\n")
                        else:
                            print(f"  {s}")
        return

    if args.subcommand == "record":
        topic_name = args.topic_opt or args.topic
        note_text = args.note_opt or args.note
        if not topic_name or not note_text:
            print("[ERROR] record 命令必须指定 topic 与 note 参数", file=sys.stderr)
            parser.print_help(sys.stderr)
            sys.exit(1)
        res = record_memory(topic=topic_name, note=note_text, section=args.section)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            if res.get("success"):
                print(f"[SUCCESS] 已记录到主题 {res['topic']} ({res['file_path']})")
            else:
                print(f"[ERROR] 记录失败: {res.get('error')}", file=sys.stderr)
                sys.exit(1)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
