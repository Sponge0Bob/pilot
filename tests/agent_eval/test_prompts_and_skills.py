from pathlib import Path

from app.agents.coder.context.skills import (
    format_skills_for_prompt,
    get_skill_paths,
    list_platform_skills,
)
from app.agents.coder.prompts import build_coder_system_prompt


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


def test_coder_prompt_and_skills_include_data_inspection_and_tmp_isolation():
    prompt = build_coder_system_prompt()
    skills_by_name = {s["name"]: s["content"] for s in list_platform_skills()}

    for target_text in (prompt, skills_by_name["code_edit"], skills_by_name["test_debug"]):
        assert "ls -lh" in target_text
        assert "head" in target_text
        assert "zcat" in target_text
        assert "wc -l" in target_text
        assert "/tmp/abpilot_eval_<task_id>/" in target_text
        assert "git diff" in target_text
        lowered = target_text.lower()
        assert "abcellar" not in lowered
        assert "vdj" not in lowered

    for skill_name in ("code_edit", "test_debug"):
        assert "rust" not in skills_by_name[skill_name].lower()

    assert "git branch -a" in prompt
    assert "conversation_history/" in prompt
    assert "--out" in prompt and "--out" in skills_by_name["test_debug"]


def test_repo_explorer_prompt_covers_prereview_and_readonly_boundary():
    from app.agents.coder.prompts import build_repo_explorer_system_prompt

    prompt = build_repo_explorer_system_prompt()
    # 定位与方案预审能力
    assert "方案预审" in prompt
    assert "上下游" in prompt and "透传" in prompt
    assert "复杂度" in prompt and "O(N^2)" in prompt
    assert "空输入" in prompt and "边界" in prompt
    assert "既有单测" in prompt and "兼容" in prompt
    # 只读安全边界
    assert "没有任何写文件与命令执行能力" in prompt
    assert "严禁尝试修改代码或运行命令" in prompt
    assert "相对路径" in prompt


def test_coder_prompt_guides_prereview_delegation_and_subagent_routing():
    from app.agents.coder.prompts import (
        build_coder_system_prompt,
        build_repo_explorer_system_prompt,
    )
    from app.agents.coder.subagents import (
        EXPLORER_TOOL_NAMES,
        FORBIDDEN_SUBAGENT_TOOLS,
        build_coder_subagents,
    )

    coder_prompt = build_coder_system_prompt()
    assert "repo-explorer" in coder_prompt
    assert "test-diagnostician" in coder_prompt
    assert "只读调用链与方案预审" in coder_prompt
    assert "把问题拦在写代码之前" in coder_prompt

    subagents = build_coder_subagents(model=object())
    by_name = {s["name"]: s for s in subagents}
    assert "repo-explorer" in by_name
    explorer = by_name["repo-explorer"]
    assert explorer["system_prompt"] == build_repo_explorer_system_prompt()
    assert set(EXPLORER_TOOL_NAMES).isdisjoint(FORBIDDEN_SUBAGENT_TOOLS | {"execute"})
