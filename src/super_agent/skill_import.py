"""Normalize local Skill uploads before they enter the personal library."""

import stat
import zipfile
import zlib
from io import BytesIO
from typing import BinaryIO

from agentscope.app._service._workspace import UploadEntry, UploadManifest
from fastapi import HTTPException, UploadFile

MAX_LIBRARY_FILES = 1000
MAX_LIBRARY_BYTES = 8 * 1024 * 1024
# Allow extra space for ZIP headers, paths, and compression overhead.
MAX_ZIP_BYTES = MAX_LIBRARY_BYTES + 2 * 1024 * 1024
MAX_ZIP_ENTRIES = MAX_LIBRARY_FILES * 10


def _validate_library_paths(paths: list[str]) -> None:
    files = set(paths)
    if len(paths) != len(files):
        raise ValueError("The skill contains duplicate paths.")
    for path in paths:
        if (
            any(part in {"", ".", ".."} for part in path.split("/"))
            or "\\" in path
            or "\x00" in path
            or len(path.encode()) > 512
        ):
            raise ValueError("The skill contains an invalid file path.")
        parent = path.rpartition("/")[0]
        while parent:
            if parent in files:
                raise ValueError("A skill path is used as a file and a directory.")
            parent = parent.rpartition("/")[0]


def _check_library_file_count(count: int) -> None:
    if count > MAX_LIBRARY_FILES:
        raise ValueError(f"A skill may contain at most {MAX_LIBRARY_FILES:,} files.")


def _check_library_size(size: int) -> None:
    if size > MAX_LIBRARY_BYTES:
        raise HTTPException(413, "A library skill may contain up to 8 MiB of files.")


def validate_library_manifest(manifest: UploadManifest, file_count: int) -> str:
    """Validate personal-library uploads and return the path of SKILL.md."""
    if not file_count or len(manifest.entries) != file_count:
        raise ValueError("The uploaded files must match the non-empty manifest.")
    _check_library_file_count(file_count)
    _check_library_size(sum(entry.size for entry in manifest.entries))

    paths = [entry.path for entry in manifest.entries]
    _validate_library_paths(paths)
    roots = {path.partition("/")[0] for path in paths}
    if len(roots) != 1 or any("/" not in path for path in paths):
        raise ValueError("All uploaded files must belong to one skill folder.")
    skill_path = f"{roots.pop()}/SKILL.md"
    if skill_path not in paths:
        raise ValueError("SKILL.md must be at the root of the skill folder.")
    return skill_path


def zip_skill_parts(source: BinaryIO) -> tuple[UploadManifest, list[UploadFile]]:
    """Read one ZIP as regular files. Reuse the folder import's tar writer."""
    if source.seek(0, 2) > MAX_ZIP_BYTES:
        raise HTTPException(413, "The uploaded ZIP exceeds the compressed size limit.")
    source.seek(0)
    try:
        with zipfile.ZipFile(source) as archive:
            members = archive.infolist()
            if len(members) > MAX_ZIP_ENTRIES:
                raise ValueError("The ZIP contains too many entries.")
            _check_library_size(sum(member.file_size for member in members))
            files = _zip_files(members)
            skill_docs = [path for path in files if path.split("/")[-1] == "SKILL.md"]
            if len(skill_docs) != 1 or skill_docs[0].count("/") > 1:
                raise ValueError(
                    "The ZIP must contain one SKILL.md at its root or one level below."
                )
            folder = skill_docs[0].rpartition("/")[0]
            prefix = folder + "/" if folder else ""
            if any(not path.startswith(prefix) for path in files):
                raise ValueError("All ZIP files must belong to the same skill folder.")
            manifest = UploadManifest(
                entries=[
                    UploadEntry(path="skill/" + path.removeprefix(prefix), size=member.file_size)
                    for path, member in files.items()
                ]
            )
            validate_library_manifest(manifest, len(files))
            uploads = [
                UploadFile(BytesIO(archive.read(member)), filename=path)
                for path, member in files.items()
            ]
            return manifest, uploads
    except NotImplementedError as exc:
        raise ValueError("The ZIP uses an unsupported feature.") from exc
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as exc:
        raise ValueError("The ZIP could not be read or is damaged.") from exc


def _zip_files(members: list[zipfile.ZipInfo]) -> dict[str, zipfile.ZipInfo]:
    files = {}
    paths = set()
    for member in members:
        name = member.orig_filename
        path = name.removesuffix("/")
        parts = path.split("/")
        if (
            any(part in {"", ".", ".."} for part in parts)
            or any(char in name for char in ("\\", ":", "\x00"))
            or len(path.encode()) > 512
            or path in paths
        ):
            raise ValueError("The ZIP contains an invalid or duplicate path.")
        paths.add(path)
        file_type = stat.S_IFMT(member.external_attr >> 16)
        if file_type not in (0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG):
            raise ValueError("The ZIP may contain only regular files and directories.")
        if member.flag_bits & 1:
            raise ValueError("Encrypted ZIP files are unsupported.")
        if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError("The ZIP must use stored or Deflate compression.")
        if not member.is_dir() and parts[0] != "__MACOSX" and parts[-1] != ".DS_Store":
            files[path] = member
    _check_library_file_count(len(files))
    return files
