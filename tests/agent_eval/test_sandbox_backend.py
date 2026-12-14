from pathlib import Path

from app.agents.coder.sandbox_backend import WorktreeSandboxBackend


def test_sandbox_backend_crud_and_search(tmp_path: Path):
    backend = WorktreeSandboxBackend(tmp_path)

    # write & read
    w_res = backend.write("src/app.py", "def add(a, b):\n    return a + b\n")
    assert w_res.error is None
    assert w_res.path == "src/app.py"

    r_res = backend.read("src/app.py")
    assert r_res.error is None
    assert "def add" in r_res.file_data["content"]

    # edit
    e_res = backend.edit("src/app.py", "return a + b", "return a - b")
    assert e_res.error is None
    assert e_res.occurrences == 1

    # ls, glob, grep
    ls_res = backend.ls(".")
    assert ls_res.error is None
    assert any(e["path"] == "src" and e["is_dir"] for e in ls_res.entries)

    g_res = backend.glob("*.py")
    assert g_res.error is None
    assert any(m["path"] == "src/app.py" for m in g_res.matches)

    gr_res = backend.grep("def add")
    assert gr_res.error is None
    assert len(gr_res.matches) == 1
    assert gr_res.matches[0]["line"] == 1

    # execute
    ex_res = backend.execute("python3 -c \"print('ok')\"")
    assert ex_res.exit_code == 0
    assert "ok" in ex_res.output

    # delete
    d_res = backend.delete("src/app.py")
    assert d_res.error is None


def test_sandbox_backend_blocks_sensitive_and_traversal(tmp_path: Path):
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[core]", encoding="utf-8")

    backend = WorktreeSandboxBackend(tmp_path)
    assert backend.read("../etc/passwd").error is not None
    assert backend.read(".env").error is not None
    assert backend.write(".git/HEAD", "ref: refs/heads/evil").error is not None
    assert backend.execute("git push origin main").exit_code == 126
