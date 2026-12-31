"""Protect explicitly selected files in the local operator's Git project.

No checkout, stash, clean, write, hook execution or index refresh on the source.
The two recoverable layers are the Git index and the current working tree.
"""

import hashlib
import json
import os
import stat
import subprocess
import tempfile
from pathlib import Path

from fastapi import HTTPException

from ..groups.jobs import commit, git, repo

SKIP = {
    ".git",
    ".ssh",
    ".aws",
    ".codex",
    "node_modules",
    ".venv",
    "__pycache__",
    ".cache",
    "private",
    ".source-revision",
    ".npmrc",
    "credentials",
    "id_rsa",
    "id_ed25519",
}


def allowed(name):
    parts = Path(name).parts
    if (
        not parts
        or Path(name).is_absolute()
        or str(Path(name)) != name
        or "\\" in name
        or any(
            n in {"..", "."}
            or n.casefold() in SKIP
            or n.casefold().startswith(".env")
            or n.lower().endswith((".key", ".pem", ".p12", ".pfx", ".kdbx"))
            for n in parts
        )
        or any(ord(c) < 32 for c in name)
    ):
        raise HTTPException(422, "unsafe_source")
    return parts


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True).encode()


def read(root, name, limit):
    parts = allowed(name)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for index, part in enumerate(parts):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if index < len(parts) - 1:
                flags |= os.O_DIRECTORY
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise HTTPException(409, "unsafe_source")
        if before.st_size > limit:
            raise HTTPException(409, "source_too_large")
        with os.fdopen(fd, "rb", closefd=False) as f:
            data = f.read(limit + 1)
        if len(data) != before.st_size or before.st_mtime_ns != os.fstat(fd).st_mtime_ns:
            raise HTTPException(409, "source_changed")
        return data, "100755" if before.st_mode & stat.S_IXUSR else "100644"
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        raise HTTPException(409, "unsafe_source") from exc
    finally:
        os.close(fd)


def inventory(cfg):
    files = {}
    for entry in git(cfg, "ls-tree", "-rzl", "HEAD").split(b"\0"):
        if entry:
            head, name = entry.split(b"\t", 1)
            mode, _kind, oid, size = head.split()
            files[os.fsdecode(name)] = {
                "head": oid.decode(),
                "bytes": int(size) if size.isdigit() else 0,
                "mode": mode.decode(),
            }
    for entry in git(cfg, "ls-files", "--stage", "-z").split(b"\0"):
        if entry:
            meta, name = entry.split(b"\t", 1)
            mode, oid, stage = meta.split()
            files.setdefault(os.fsdecode(name), {}).update(
                index=oid.decode(), index_mode=mode.decode(), conflict=stage != b"0"
            )
    return files


def preview(cfg):
    # A local project may be a plain folder or an unborn Git repository.
    # Resolve HEAD through the same controlled error path as inspect_selection.
    head = commit(cfg)
    files = inventory(cfg)
    total = sum(f.get("bytes", 0) for f in files.values())
    return {
        "head": head,
        "files": sum("head" in f for f in files.values()),
        "bytes": total,
        "limit": cfg.group_snapshot_bytes,
        "excess": max(0, total - cfg.group_snapshot_bytes),
        "staged": sum(
            f.get("head") != f.get("index") or f.get("mode") != f.get("index_mode")
            for f in files.values()
        ),
        "untracked": len(
            [
                n
                for n in git(cfg, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0")
                if n
            ]
        ),
    }


def capture(cfg, names, write=None, reused=None):
    if not 1 <= len(names) <= 2000 or len({n.casefold() for n in names}) != len(names):
        raise HTTPException(422, "invalid_selection")
    source = repo(cfg)
    identity = source.stat()
    head = commit(cfg)
    files = inventory(cfg)
    remaining = cfg.group_snapshot_bytes
    saved = set()
    entries = {}

    def save(data):
        nonlocal remaining
        key = sha(data)
        if key not in saved:
            remaining -= len(data)
            if remaining < 0:
                raise HTTPException(409, "source_too_large")
            saved.add(key)
            if write and key not in (reused or {}):
                (write / key).write_bytes(data)
        return key

    expanded = 0
    staged = {}
    for name in sorted(names):
        allowed(name)
        entry = dict(files.get(name, {}))
        if entry.get("conflict") or entry.get("index_mode", "100644") not in {"100644", "100755"}:
            raise HTTPException(409, "unsupported_index")
        data, mode = read(source, name, cfg.group_snapshot_bytes)
        if data is not None:
            expanded += len(data)
            if expanded > cfg.group_snapshot_bytes:
                raise HTTPException(409, "source_too_large")
            entry.update(
                work=save(data), work_mode=mode, size=len(data), binary=b"\0" in data[:8192]
            )
        elif not entry:
            raise HTTPException(409, "selection_missing")
        if oid := entry.get("index"):
            if oid not in staged:
                if int(git(cfg, "cat-file", "-s", oid)) > cfg.group_snapshot_bytes:
                    raise HTTPException(409, "source_too_large")
                staged[oid] = save(git(cfg, "cat-file", "blob", oid))
            entry["staged"] = staged[oid]
        entries[name] = entry
    current = repo(cfg).stat()
    if commit(cfg) != head or (identity.st_dev, identity.st_ino) != (
        current.st_dev,
        current.st_ino,
    ):
        raise HTTPException(409, "source_changed")
    return {
        "head": head,
        "project": sha(encode([str(source), identity.st_dev, identity.st_ino])),
        "size": expanded,
        "protected_bytes": cfg.group_snapshot_bytes - remaining,
        "files": entries,
    }


def inspect_selection(cfg, names):
    """Report only the selected names. Infer moves only for unique identical content."""
    manifest = capture(cfg, names)
    entries = manifest["files"]
    changes = {}
    for name, item in entries.items():
        changes[name] = {
            "size": item.get("size", 0),
            "binary": item.get("binary", False),
            "mode": item.get("work_mode"),
            "index_mode": item.get("index_mode"),
        }
    for layer, old, new, old_mode, new_mode in (
        ("index", "head", "index", "mode", "index_mode"),
        ("work", "staged", "work", "index_mode", "work_mode"),
    ):
        removed, added = {}, {}
        for name, item in entries.items():
            status = "unchanged"
            if old in item and new not in item:
                status = "deleted"
                removed.setdefault(item[old], []).append(name)
            elif new in item and old not in item:
                status = "untracked" if layer == "work" else "added"
                added.setdefault(item[new], []).append(name)
            elif item.get(old) != item.get(new):
                status = "modified"
            elif item.get(old_mode) != item.get(new_mode):
                status = "mode"
            changes[name][layer] = status
        for key in removed.keys() & added.keys():
            if len(removed[key]) == len(added[key]) == 1:
                changes[added[key][0]][layer + "_from"] = removed[key][0]
    return {
        "head": manifest["head"],
        "fingerprint": sha(encode(manifest)),
        "size": manifest["size"],
        "protected_bytes": manifest["protected_bytes"],
        "changes": changes,
    }


def location(base, manifest, ref):
    # References always point directly to the owning batch, never through a chain.
    origin = manifest.get("reused", {}).get(ref)
    if origin is None:
        return base
    if len(origin) != 64 or set(origin) - set("0123456789abcdef"):
        raise HTTPException(409, "snapshot_changed")
    parent = base.parent / origin
    if parent.is_symlink() or not parent.is_dir():
        raise HTTPException(409, "snapshot_changed")
    return parent


def protect(cfg, owner, names, fingerprint=None, previous=None):
    base = cfg.data_dir.resolve() / "baselines" / sha(owner.encode())
    if base.resolve().is_relative_to(repo(cfg)):
        raise HTTPException(409, "backup_inside_source")
    reused = {}
    if previous:
        _, prior = verify(cfg, owner, previous)
        for entry in prior["files"].values():
            for layer in ("staged", "work"):
                if ref := entry.get(layer):
                    reused[ref] = prior.get("reused", {}).get(ref, previous)
    try:
        base.mkdir(exist_ok=True, parents=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            stage = Path(tmp) / "batch"
            stage.mkdir(mode=0o700)
            manifest = capture(cfg, names, stage, reused)
            if fingerprint and sha(encode(manifest)) != fingerprint:
                raise HTTPException(409, "selection_changed")
            if capture(cfg, names) != manifest:
                raise HTTPException(409, "source_changed")
            if reused:
                refs = {
                    item[layer]
                    for item in manifest["files"].values()
                    for layer in ("work", "staged")
                    if layer in item
                }
                shared = {ref: reused[ref] for ref in refs if ref in reused}
                if shared:
                    manifest["reused"] = shared
            raw = encode(manifest)
            key = sha(raw)
            (stage / "manifest").write_bytes(raw)
            target = base / key
            if not target.exists():
                try:
                    stage.rename(target)
                except OSError:
                    if not target.is_dir():
                        raise
            verify(cfg, owner, key)
            return key
    except (OSError, subprocess.SubprocessError) as exc:
        import errno

        if getattr(exc, "errno", None) in {errno.ENOSPC, errno.EDQUOT}:
            raise HTTPException(409, "snapshot_disk_full") from exc
        raise HTTPException(409, "protection_failed") from exc


def verify(cfg, owner, key, *, managed=None):
    if len(key) != 64 or set(key) - set("0123456789abcdef"):
        raise HTTPException(422, "invalid_snapshot")
    base = cfg.data_dir.resolve() / "baselines" / sha(owner.encode()) / key
    if not base.is_dir() or base.is_symlink():
        raise HTTPException(404, "snapshot_missing")
    raw, _ = read(base, "manifest", 8 * 1024 * 1024)
    if not raw or sha(raw) != key:
        raise HTTPException(409, "snapshot_changed")
    manifest = json.loads(raw)
    if managed != manifest.get("managed"):
        raise HTTPException(409, "project_changed")
    if not managed:
        source = repo(cfg)
        identity = source.stat()
        if sha(encode([str(source), identity.st_dev, identity.st_ino])) != manifest["project"]:
            raise HTTPException(409, "project_changed")
    if manifest["size"] > cfg.group_snapshot_bytes:
        raise HTTPException(409, "source_too_large")
    for entry in manifest["files"].values():
        for layer in ("staged", "work"):
            if ref := entry.get(layer):
                blob, _ = read(location(base, manifest, ref), ref, cfg.group_snapshot_bytes)
                if blob is None or sha(blob) != ref:
                    raise HTTPException(409, "snapshot_changed")
    return base, manifest


def restore(cfg, owner, key, destination, *, index=False):
    """Only materialize in a new directory. Rebuild an isolated index for recovery drills."""
    base, manifest = verify(cfg, owner, key)
    dest = Path(destination)
    if dest.exists() or dest.is_symlink() or dest.resolve().is_relative_to(repo(cfg)):
        raise HTTPException(409, "unsafe_destination")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "source"
        stage.mkdir()

        def local(*args, data=None):
            return subprocess.check_output(
                ["git", "-C", str(stage), *args],
                input=data,
                timeout=30,
                env={
                    "PATH": os.environ["PATH"],
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull,
                },
            )

        if index:
            local("init", "-q", "--template=")
        for name, entry in manifest["files"].items():
            allowed(name)
            for layer in ("work", "staged") if index else ("work",):
                ref = entry.get(layer)
                if not ref:
                    continue
                blob, _ = read(location(base, manifest, ref), ref, cfg.group_snapshot_bytes)
                if blob is None or sha(blob) != ref:
                    raise HTTPException(409, "snapshot_changed")
                if layer == "staged":
                    oid = local("hash-object", "-w", "--stdin", data=blob).decode().strip()
                    if oid != entry["index"]:
                        raise HTTPException(409, "index_changed")
                    local("update-index", "--add", "--cacheinfo", entry["index_mode"], oid, name)
                else:
                    target = stage / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("xb") as f:
                        f.write(blob)
                    target.chmod(0o755 if entry["work_mode"] == "100755" else 0o644)
        if index:
            actual = local("ls-files", "--stage", "-z").split(b"\0")
            expected = [
                f"{item['index_mode']} {item['index']} 0\t{name}".encode()
                for name, item in manifest["files"].items()
                if "index" in item
            ]
            if sorted(actual[:-1]) != sorted(expected):
                raise HTTPException(409, "index_changed")
        for name, item in manifest["files"].items():
            data, mode = read(stage, name, cfg.group_snapshot_bytes)
            if (sha(data) if data is not None else None) != item.get("work") or mode != item.get(
                "work_mode"
            ):
                raise HTTPException(409, "workspace_changed")
        stage.rename(dest)
    return manifest


def drill(cfg, owner, key):
    """Prove both layers can be recovered before a human signs off protection."""
    with tempfile.TemporaryDirectory(dir=cfg.data_dir.resolve() / "baselines") as temp:
        manifest = restore(cfg, owner, key, Path(temp) / "restored", index=True)
        return {
            "head": manifest["head"],
            "count": len(manifest["files"]),
            "manifest": key,
            "layers": ["staged", "work"],
        }


def materialize(cfg, owner, sid, workdir, key):
    root = Path(workdir).resolve(strict=True)
    expected = (cfg.workspace_dir or cfg.data_dir / "workspaces").resolve() / ("job-" + sid)
    if root != expected or root.is_relative_to(repo(cfg)) or repo(cfg).is_relative_to(root):
        raise HTTPException(409, "workspace_mismatch")
    dest = root / "source"
    _, manifest = verify(cfg, owner, key)
    if not dest.exists():
        restore(cfg, owner, key, dest)
    if dest.is_symlink() or not dest.is_dir():
        raise HTTPException(409, "workspace_mismatch")
    expected_names = {name for name, item in manifest["files"].items() if "work" in item}
    if any(
        path.is_symlink()
        or (not path.is_dir() and str(path.relative_to(dest)) not in expected_names)
        for path in dest.rglob("*")
    ):
        raise HTTPException(409, "workspace_changed")
    for name in expected_names:
        data, mode = read(dest, name, cfg.group_snapshot_bytes)
        entry = manifest["files"][name]
        if data is None or sha(data) != entry["work"] or mode != entry["work_mode"]:
            raise HTTPException(409, "workspace_changed")


def excerpt(cfg, owner, key, path, offset, *, managed=None):
    """Resolve only manifest entries in the immutable batch. Never open a supplied path."""
    base, manifest = verify(cfg, owner, key, managed=managed)
    files = manifest["files"]
    if not path:
        return {"paths": sorted(files)[offset : offset + 50], "count": len(files), "offset": offset}
    entry = files.get(path)
    if not entry or not entry.get("work"):
        raise HTTPException(403, "outside_selection")
    ref = entry["work"]
    result = {"sha256": ref, "bytes": entry["size"], "binary": entry["binary"]}
    if not entry["binary"]:
        data, _ = read(location(base, manifest, ref), ref, cfg.group_snapshot_bytes)
        if data is None or sha(data) != ref:
            raise HTTPException(409, "snapshot_changed")
        text = data.decode()
        result.update(offset=offset, text=text[offset : offset + 8000], characters=len(text))
    return result


def protect_upload(cfg, owner, project, contents):
    import errno

    try:
        return _protect_upload(cfg, owner, project, contents)
    except OSError as exc:
        if exc.errno in {errno.ENOSPC, errno.EDQUOT}:
            raise HTTPException(507, "snapshot_disk_full") from exc
        raise HTTPException(409, "protection_failed") from exc


def _protect_upload(cfg, owner, project, contents):
    """For hosted projects use selected text bytes only, never a path on the server."""
    from ..run_credentials import contains_credential

    entries = {}
    blobs = {}
    size = 0
    for name, value in sorted(contents.items()):
        allowed(name)
        raw = value.encode()
        if contains_credential(value) or b"\x00" in raw:
            raise HTTPException(422, "private_material")
        size += len(raw)
        if size > cfg.group_snapshot_bytes:
            raise HTTPException(409, "source_too_large")
        ref = sha(raw)
        blobs[ref] = raw
        entries[name] = {"work": ref, "size": len(raw), "binary": False, "work_mode": "100644"}
    manifest = {
        "files": entries,
        "managed": project,
        "head": sha(encode(entries)),
        "size": size,
        "protected_bytes": sum(map(len, blobs.values())),
    }
    base = cfg.data_dir.resolve() / "baselines" / sha(owner.encode())
    base.mkdir(exist_ok=True, parents=True, mode=0o700)
    raw = encode(manifest)
    key = sha(raw)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        stage = Path(tmp) / "batch"
        stage.mkdir(mode=0o700)
        for ref, data in blobs.items():
            (stage / ref).write_bytes(data)
        (stage / "manifest").write_bytes(raw)
        if not (base / key).exists():
            stage.rename(base / key)
    verify(cfg, owner, key, managed=project)
    return key, manifest
