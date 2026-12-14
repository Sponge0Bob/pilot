from pathlib import Path

from app.agents.coder.context.skills import (
    format_skills_for_prompt,
    get_skill_paths,
    list_platform_skills,
)


def test_platform_skills_loaded():
    skills = list_platform_skills()
    names = {s["name"] for s in skills}
    assert {"code_edit", "test_debug", "code_review"}.issubset(names)
    for s in skills:
        assert s["description"]
        assert s["content"]
        assert Path(s["path"]).exists()


def test_get_skill_paths():
    paths = get_skill_paths()
    assert len(paths) >= 3
    assert all(p.endswith(".md") for p in paths)


def test_format_skills_for_prompt_filters():
    prompt_text = format_skills_for_prompt(["code_edit", "code_review"])
    assert "code_edit" in prompt_text
    assert "code_review" in prompt_text
    assert "test_debug" not in prompt_text
