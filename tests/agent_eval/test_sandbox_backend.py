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


def test_sandbox_backend_allows_tmp_execute_and_preserves_file_boundaries(tmp_path: Path):
    """验证 execute 支持 /tmp/abpilot_eval_* 临时脚本创建/读写/清理，同时保持文件工具与敏感路径严格隔离"""
    import uuid

    backend = WorktreeSandboxBackend(tmp_path)
    backend.write("src/app.py", "print('hello from worktree')\n")

    eval_dir = f"/tmp/abpilot_eval_{uuid.uuid4().hex[:8]}"
    try:
        # 1. 创建目录、写入脚本与数据、执行、读取、复制、清理全链路畅通
        create_res = backend.execute(
            f"mkdir -p {eval_dir} && "
            f"cat << 'EOF' > {eval_dir}/run.sh\n"
            f"#!/usr/bin/env bash\n"
            f"python3 src/app.py | tee {eval_dir}/out.txt\n"
            f"EOF\n"
            f"bash {eval_dir}/run.sh && cp src/app.py {eval_dir}/app_copy.py"
        )
        assert create_res.exit_code == 0, create_res.output
        assert "hello from worktree" in create_res.output

        read_tmp_res = backend.execute(f"cat {eval_dir}/out.txt")
        assert read_tmp_res.exit_code == 0
        assert "hello from worktree" in read_tmp_res.output

        clean_res = backend.execute(f"rm -rf {eval_dir}")
        assert clean_res.exit_code == 0
        assert not Path(eval_dir).exists()
    finally:
        backend.execute(f"rm -rf {eval_dir}")

    # 2. 文件工具 read/write/edit/delete 仍严禁直接访问 /tmp/ 绝对路径
    assert backend.read(f"{eval_dir}/out.txt").error is not None
    assert backend.write(f"{eval_dir}/evil.txt", "x").error is not None
    assert backend.edit(f"{eval_dir}/out.txt", "a", "b").error is not None
    assert backend.delete(f"{eval_dir}/out.txt").error is not None

    # 3. execute 仍严禁向 worktree 与 /tmp 之外的宿主机路径写入或利用 .. 逃逸
    assert backend.execute("echo hi > /etc/evil.conf").exit_code == 126
    assert backend.execute("echo hi > /tmp/../etc/evil.conf").exit_code == 126
    assert backend.execute("echo hi | tee ../escape.txt").exit_code == 126


def test_sandbox_backend_allows_repo_relative_tmp_and_lib_when_dir_exists(tmp_path: Path):
    """deepagents 会把 ./tmp/foo 规范化为 /tmp/foo；若工作区本身有 tmp/ 或 lib/ 目录应放行，无该目录时仍拦截宿主机绝对路径"""
    (tmp_path / "tmp" / "sub").mkdir(parents=True)
    (tmp_path / "lib").mkdir()
    backend = WorktreeSandboxBackend(tmp_path)

    w_tmp = backend.write("/tmp/sub/readme.md", "ok")
    assert w_tmp.error is None
    assert w_tmp.path == "tmp/sub/readme.md"
    assert backend.read("/tmp/sub/readme.md").file_data["content"] == "ok"

    w_lib = backend.write("/lib/helper.py", "x = 1")
    assert w_lib.error is None
    assert w_lib.path == "lib/helper.py"

    # 宿主机 /etc 等敏感前缀即便同名也不允许，不存在的 /bin/evil 仍拦截
    assert backend.write("/etc/passwd", "x").error is not None
    assert backend.write("/bin/evil", "x").error is not None
