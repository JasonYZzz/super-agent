"""Read-only, operator-selected Git source. Jobs get a private snapshot of one commit."""

import os
import subprocess
import tempfile
from pathlib import Path

from fastapi import HTTPException


def repo(cfg):
    if not cfg.group_code_source or cfg.workspace != "local" or cfg.environment != "local":
        raise HTTPException(409, "source_unavailable")
    return cfg.group_code_source.resolve(strict=True)


def git(cfg, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo(cfg)), *args],
        timeout=30,
        stderr=subprocess.DEVNULL,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    )


def commit(cfg):
    try:
        return git(cfg, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(409, "source_unavailable") from exc


def materialize(cfg, sid, workdir, revision):
    root = Path(workdir).resolve(strict=True)
    expected = (cfg.workspace_dir or cfg.data_dir / "workspaces").resolve() / ("job-" + sid)
    if root != expected or root == repo(cfg) or root in repo(cfg).parents:
        raise HTTPException(409, "workspace_mismatch")
    dest = root / "source"
    marker = dest / ".source-revision"
    if dest.exists() or dest.is_symlink():
        if (
            dest.is_symlink()
            or marker.is_symlink()
            or not marker.is_file()
            or marker.read_text() != revision
        ):
            raise HTTPException(409, "workspace_mismatch")
        return
    entries = git(cfg, "ls-tree", "-rzl", revision).split(b"\0")
    count = 0
    size = 0
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp) / "source"
        stage.mkdir()
        for entry in entries:
            if not entry:
                continue
            meta, path = entry.split(b"\t", 1)
            mode, kind, oid, length = meta.split()
            rel = Path(os.fsdecode(path))
            if (
                kind != b"blob"
                or mode not in (b"100644", b"100755")
                or rel.is_absolute()
                or any(
                    n.lower() in (".git", "..", ".source-revision") or n.startswith(".env")
                    for n in rel.parts
                )
            ):
                raise HTTPException(409, "unsafe_source")
            count += 1
            size += int(length)
            if count > 2000 or size > cfg.group_snapshot_bytes:
                raise HTTPException(409, "source_too_large")
            file = stage / rel
            file.parent.mkdir(parents=True, exist_ok=True)
            with file.open("xb") as f:
                f.write(git(cfg, "cat-file", "blob", oid.decode()))
        (stage / ".source-revision").write_text(revision)
        stage.rename(dest)
