"""
skills.py - 平台预设可控 Skills 加载器（不加载目标仓库外部不可控 Skills）
"""
from __future__ import annotations

import re
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)


def _parse_frontmatter(raw_text: str) -> tuple[dict[str, str], str]:
    match = _FRONTMATTER_RE.match(raw_text)
    if not match:
        return {}, raw_text.strip()

    meta_block, body = match.group(1), match.group(2).strip()
    meta: dict[str, str] = {}
    for line in meta_block.splitlines():
        if ":" in line:
            key, val = line.split(":", 1)
            meta[key.strip()] = val.strip().strip('"').strip("'")
    return meta, body


def list_platform_skills() -> list[dict[str, str]]:
    """读取平台内置的所有 Markdown 技能文件并解析 YAML Frontmatter"""
    if not SKILLS_DIR.is_dir():
        return []

    skills: list[dict[str, str]] = []
    for path in sorted(SKILLS_DIR.glob("*.md")):
        raw_text = path.read_text(encoding="utf-8")
        meta, body = _parse_frontmatter(raw_text)
        skills.append({
            "name": meta.get("name") or path.stem,
            "description": meta.get("description") or "",
            "path": str(path),
            "content": body,
        })
    return skills


def get_skill_paths() -> list[str]:
    """返回平台预设技能文件路径列表，用于对接 deepagents 或提示词注入"""
    if not SKILLS_DIR.is_dir():
        return []
    return [str(p) for p in sorted(SKILLS_DIR.glob("*.md"))]


def format_skills_for_prompt(names: list[str] | None = None) -> str:
    """将指定（或全部）平台技能格式化为可注入系统提示词的文本块"""
    skills = list_platform_skills()
    if names is not None:
        allowed = set(names)
        skills = [s for s in skills if s["name"] in allowed]

    if not skills:
        return ""

    sections = []
    for s in skills:
        sections.append(f"### Skill: {s['name']}\n> {s['description']}\n\n{s['content']}")
    return "\n\n---\n\n".join(sections)
