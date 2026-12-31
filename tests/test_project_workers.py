"""Non-destructive project baseline and worker-copy verification."""

import subprocess

import pytest
from fastapi import HTTPException
from test_collaboration import code_source, current, post  # noqa: F401
from test_groups import make, send
from test_service import running

from super_agent.delegations import snapshots
from super_agent.settings import Settings


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def config(tmp_path, source):
    return Settings(
        data_dir=tmp_path / "data",
        group_mode="on",
        multi_bot_mode="on",
        multi_bot_snapshots=True,
        group_code_source=source,
    )


async def test_selected_worker_copy(tmp_path, code_source):  # noqa: F811
    cfg = config(tmp_path, code_source)
    size = 35990157 - len("committed")
    for i in range(712):
        (code_source / f"asset-{i}").write_bytes(b"x" * (size // 712 + (i < size % 712)))
    git(code_source, "add", "--", "asset-*")
    git(
        code_source,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-m",
        "assets",
    )
    roles = [f"role{i}.md" for i in range(4)]
    for name in roles:
        (code_source / name).write_text(name)
    (code_source / ".env").write_text("do not include")
    async with running(cfg) as (_, c):
        url = "/workbench/project-snapshots"
        preview = (await c.get(url + "/preview")).raise_for_status().json()
        assert preview["files"] == 713 and preview["bytes"] == 35990157
        assert preview["excess"] == 35990157 - 33554432
        detail = await post(c, url + "/inspect", head=preview["head"], names=roles)
        assert sorted(detail["changes"]) == roles
        assert all(x["work"] == "untracked" for x in detail["changes"].values())
        batch = await post(
            c, url, head=preview["head"], names=roles, fingerprint=detail["fingerprint"]
        )
        assert sorted(batch["files"]) == roles
        g = await make(c, mode="mentions")
        p = await send(c, g, "讨论")
        seen = set()
        for m in g["members"]:
            item = await post(
                c,
                "/workbench/posts/" + p["post_id"] + "/assign",
                goal="你好",
                member_id=m["id"],
                revision=1,
                baseline=batch["id"],
            )
            result = await current(c, item["id"], {"succeeded"})
            root = cfg.data_dir / "workspaces" / ("job-" + result["session"]) / "source"
            assert sorted(p.name for p in root.iterdir()) == roles
            assert [(root / name).read_text() for name in roles] == roles
            seen.add(root)
        assert len(seen) == 3
    assert (code_source / "README.md").read_text() == "private change"


def test_recover_index_worktree_binary_delete_and_no_source_changes(tmp_path, code_source):  # noqa: F811
    cfg = config(tmp_path, code_source)
    f = code_source / "README.md"
    f.write_text("index")
    deleted = code_source / "deleted"
    deleted.write_text("old")
    git(code_source, "add", "README.md", "deleted")
    deleted.unlink()
    f.write_bytes(b"working\0copy")
    f.chmod(0o755)
    (code_source / "role.md").write_text("role")
    index = code_source / ".git/index"
    before = index.read_bytes()
    names = ["README.md", "deleted", "role.md"]
    key = snapshots.protect(cfg, "a", names)
    assert snapshots.protect(cfg, "a", names) == key
    dest = tmp_path / "restored"
    manifest = snapshots.restore(cfg, "a", key, dest, index=True)
    assert git(dest, "ls-files", "--stage") == git(code_source, "ls-files", "--stage")
    assert (dest / "README.md").read_bytes() == f.read_bytes()
    assert (dest / "README.md").stat().st_mode == f.stat().st_mode
    assert not (dest / "deleted").exists() and (dest / "role.md").read_text() == "role"
    assert index.read_bytes() == before
    with pytest.raises(HTTPException):
        snapshots.restore(cfg, "b", key, tmp_path / "other")
    base, _ = snapshots.verify(cfg, "a", key)
    (base / manifest["files"]["role.md"]["work"]).write_text("tampered")
    with pytest.raises(HTTPException):
        snapshots.restore(cfg, "a", key, tmp_path / "corrupt")
    assert not (tmp_path / "corrupt").exists()


def test_selection_blocks_escapes_and_drift(tmp_path, code_source, monkeypatch):  # noqa: F811
    cfg = config(tmp_path, code_source)
    (code_source / "away").symlink_to(tmp_path)
    for name in (".env", "../README.md", "away/data", "/tmp/x", ".git/config"):
        with pytest.raises(HTTPException):
            snapshots.protect(cfg, "a", [name])
    original = snapshots.capture

    def race(*args):
        result = original(*args)
        (code_source / "README.md").write_text("concurrent edit")
        return result

    monkeypatch.setattr(snapshots, "capture", race)
    with pytest.raises(HTTPException, match="source_changed"):
        snapshots.protect(cfg, "a", ["README.md"])


def test_incremental_snapshot_and_selection_review(tmp_path, code_source):  # noqa: F811
    cfg = config(tmp_path, code_source)
    f = code_source / "README.md"
    f.write_bytes(b"new staged\0")
    git(code_source, "add", "README.md")
    f.rename(code_source / "renamed.md")
    (code_source / "role.md").write_text("v1")
    names = ["README.md", "renamed.md", "role.md"]
    preview = snapshots.inspect_selection(cfg, names)
    changes = preview["changes"]
    assert changes["README.md"]["index"] == "modified"
    assert changes["README.md"]["work"] == "deleted"
    assert changes["renamed.md"]["work_from"] == "README.md"
    assert changes["renamed.md"]["binary"] and changes["role.md"]["work"] == "untracked"
    first = snapshots.protect(cfg, "a", names, preview["fingerprint"])
    (code_source / "role.md").write_text("v2")
    with pytest.raises(HTTPException, match="selection_changed"):
        snapshots.protect(cfg, "a", names, preview["fingerprint"])
    second = snapshots.protect(cfg, "a", names, previous=first)
    base, manifest = snapshots.verify(cfg, "a", second)
    ref = manifest["files"]["renamed.md"]["work"]
    assert manifest["reused"][ref] == first
    assert not (base / ref).exists()
    (code_source / "role.md").write_text("v3")
    third = snapshots.protect(cfg, "a", names, previous=second)
    dest = tmp_path / "restored-three"
    latest = snapshots.restore(cfg, "a", third, dest, index=True)
    assert latest["reused"][ref] == first
    assert git(dest, "ls-files", "--stage") == git(code_source, "ls-files", "--stage")
    assert (dest / "role.md").read_text() == "v3"
    assert (dest / "renamed.md").read_bytes() == b"new staged\0"
    with pytest.raises(HTTPException, match="snapshot_missing"):
        snapshots.protect(cfg, "b", names, previous=first)
    (base.parent / first / ref).write_bytes(b"corrupt")
    with pytest.raises(HTTPException, match="snapshot_changed"):
        snapshots.verify(cfg, "a", third)


def test_protection_disk_full_keeps_source_unchanged(tmp_path, code_source, monkeypatch):  # noqa: F811
    import errno
    from pathlib import Path

    cfg = config(tmp_path, code_source)
    index = (code_source / ".git/index").read_bytes()
    head = git(code_source, "rev-parse", "HEAD")
    branch = git(code_source, "symbolic-ref", "HEAD")
    evidence = code_source / "acceptance"
    evidence.mkdir()
    (evidence / "original").write_text("unchanged")
    write = Path.write_bytes

    def disk_full(path, data):
        if path.name == "manifest":
            raise OSError(errno.ENOSPC, "simulated")
        return write(path, data)

    monkeypatch.setattr(Path, "write_bytes", disk_full)
    with pytest.raises(HTTPException, match="snapshot_disk_full"):
        snapshots.protect(cfg, "a", ["README.md"])
    assert not list((cfg.data_dir / "baselines").rglob("manifest"))
    assert git(code_source, "rev-parse", "HEAD") == head
    assert git(code_source, "symbolic-ref", "HEAD") == branch
    assert (code_source / ".git/index").read_bytes() == index
    assert (code_source / "README.md").read_text() == "private change"
    assert (evidence / "original").read_text() == "unchanged"


async def test_selected_job_rejects_shell_and_cross_batch_reads(
    tmp_path,
    code_source,  # noqa: F811
    monkeypatch,
):
    from agentscope.message import TextBlock
    from test_core_runs import answer, invoke, receipts, system_prompt

    from super_agent.demo_model import DemoModel

    seen = []
    original = DemoModel._call_api

    async def model(self, model_name, messages, **kwargs):
        if "read_baseline" not in system_prompt(messages):
            return await original(self, model_name, messages, **kwargs)
        observations = receipts(messages)
        if not observations:
            return answer(invoke("read_baseline", path="role.md"))
        if len(observations) == 1:
            return answer(invoke("read_baseline", path="README.md"))
        if len(observations) == 2:
            return answer(invoke("Bash", command="echo outside-selection"))
        seen.extend(observations)
        return answer(TextBlock(text="材料已检查"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    cfg = config(tmp_path, code_source)
    (code_source / "role.md").write_text("selected-only")
    async with running(cfg) as (_, c):
        url = "/workbench/project-snapshots"
        head = (await c.get(url + "/preview")).json()["head"]
        await post(c, url, head=head, names=["README.md"])
        batch = await post(c, url, head=head, names=["role.md"])
        g = await make(c, mode="mentions")
        p = await send(c, g, "讨论")
        item = await post(
            c,
            "/workbench/posts/" + p["post_id"] + "/assign",
            goal="只读核对",
            member_id=g["members"][0]["id"],
            revision=1,
            baseline=batch["id"],
        )
        result = await current(c, item["id"], {"succeeded"})
        assert result["read_until"] and len(seen) == 3
        assert "selected-only" in str(seen[0].output)
        assert "private change" not in str(seen)
        assert seen[1].state != "success"
        assert seen[2].state == "denied"


async def test_read_grant_checked_again_after_read(tmp_path, code_source, monkeypatch):  # noqa: F811
    import time
    from types import SimpleNamespace

    from agentscope.message import TextBlock
    from test_core_runs import answer, invoke, receipts, system_prompt

    from super_agent.demo_model import DemoModel
    from super_agent.groups import items

    cfg = config(tmp_path, code_source)
    (code_source / "role.md").write_text("no-late-read")
    observed = []
    original = DemoModel._call_api
    read = snapshots.excerpt

    def delayed(*args):
        data = read(*args)
        monkeypatch.setattr(items, "time", SimpleNamespace(time=lambda: time.time() + 3700))
        return data

    async def model(self, model_name, messages, **kwargs):
        if "read_baseline" not in system_prompt(messages):
            return await original(self, model_name, messages, **kwargs)
        if not receipts(messages):
            return answer(invoke("read_baseline", path="role.md"))
        observed.extend(receipts(messages))
        return answer(TextBlock(text="授权到期"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    monkeypatch.setattr(snapshots, "excerpt", delayed)
    async with running(cfg) as (_, c):
        url = "/workbench/project-snapshots"
        head = (await c.get(url + "/preview")).json()["head"]
        batch = await post(c, url, head=head, names=["role.md"])
        g = await make(c, mode="mentions")
        p = await send(c, g, "讨论")
        item = await post(
            c,
            "/workbench/posts/" + p["post_id"] + "/assign",
            goal="只读核对",
            member_id=g["members"][0]["id"],
            revision=1,
            baseline=batch["id"],
        )
        await current(c, item["id"], {"succeeded"})
        assert len(observed) == 1 and observed[0].state != "success"
        assert "no-late-read" not in str(observed)
