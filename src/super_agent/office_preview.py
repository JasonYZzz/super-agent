"""Render supplied Office bytes without accepting a path, URL or model instruction."""

import asyncio
import hashlib
import io
import os
import shutil
import signal
import sys
import tempfile
import zipfile
from collections import OrderedDict
from pathlib import Path
from xml.sax.saxutils import escape

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.requests import ClientDisconnect

LIMIT = 50 * 1024**2
CACHE_BYTES = 128 * 1024**2
PARTS = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}
FORMATS = {"doc", "xls", "ppt", *PARTS}
OLE = bytes.fromhex("D0CF11E0A1B11AE1")


def validate(data: bytes, kind: str):
    if kind not in PARTS:
        if kind not in FORMATS or not data.startswith(OLE):
            raise HTTPException(422, "Invalid binary Office document")
        return
    try:
        if not data.startswith(b"PK"):
            raise HTTPException(422, "Invalid or encrypted Office document")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 10_000 or sum(item.file_size for item in entries) > 5 * LIMIT:
                raise HTTPException(413, "Expanded document too large")
            if PARTS[kind] not in archive.namelist() or any(
                item.flag_bits & 1 or item.filename.lower().endswith("vbaproject.bin")
                for item in entries
            ):
                raise HTTPException(422, "Invalid or protected Office document")
    except (zipfile.BadZipFile, UnicodeError, NotImplementedError) as exc:
        raise HTTPException(422, "Damaged Office document") from exc


def executable():
    configured = os.environ.get("HARNESS_SOFFICE")
    if configured:
        return shutil.which(configured)
    for name in ("soffice", "libreoffice", "/Applications/LibreOffice.app/Contents/MacOS/soffice"):
        if found := shutil.which(name):
            return found
    return None


def environment(root: Path):
    # Do not pass service credentials, a user's Office profile, or shared temp files.
    env = {k: os.environ[k] for k in ("PATH", "LANG", "SYSTEMROOT", "WINDIR") if k in os.environ}
    env.update(
        HOME=str(root), TMPDIR=str(root), TEMP=str(root), TMP=str(root), SAL_USE_VCLPLUGIN="svp"
    )
    if sys.platform == "darwin":
        # Headless fontconfig builds on macOS may ship an empty directory list.
        config = root / "fonts.conf"
        config.write_text(
            "<fontconfig><dir>/System/Library/Fonts</dir><dir>/Library/Fonts</dir>"
            f"<dir>{escape(str(Path.home() / 'Library/Fonts'))}</dir>"
            f"<cachedir>{escape(str(root / 'fonts'))}</cachedir>"
            "<alias><family>Microsoft YaHei</family><prefer><family>Heiti SC</family>"
            "</prefer></alias></fontconfig>"
        )
        env["FONTCONFIG_FILE"] = str(config)
    return env


async def convert(data: bytes, kind: str) -> bytes:
    program = executable()
    if not program:
        raise HTTPException(503, "LibreOffice is unavailable")
    with tempfile.TemporaryDirectory(prefix="office-preview-") as directory:
        root = Path(directory).resolve()
        source = root / f"document.{kind}"
        profile = root / "profile"
        user = profile / "user"
        user.mkdir(parents=True)
        (user / "registrymodifications.xcu").write_text(
            '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
            '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
            '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>'
            '<prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>'
            "</item></oor:items>"
        )
        await asyncio.to_thread(source.write_bytes, data)
        command = [
            program,
            f"-env:UserInstallation={profile.as_uri()}",
            "--headless",
            "--norestore",
            "--nodefault",
            "--nofirststartwizard",
            "--convert-to",
            "pdf",
            "--outdir",
            str(root),
            str(source),
        ]
        if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
            command[:0] = [
                "/usr/bin/sandbox-exec",
                "-p",
                "(version 1)(allow default)(deny network-outbound)",
            ]
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=root,
                env=environment(root),
                start_new_session=os.name == "posix",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as exc:
            raise HTTPException(503, "Cannot start LibreOffice") from exc
        try:
            await asyncio.wait_for(process.wait(), timeout=60)
        except TimeoutError as exc:
            raise HTTPException(504, "Office preview timed out") from exc
        finally:
            if process.returncode is None:
                try:
                    if os.name == "posix":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
        pdf = root / "document.pdf"
        if process.returncode or not pdf.is_file() or pdf.is_symlink():
            raise HTTPException(422, "Cannot render Office document")
        if pdf.stat().st_size > 2 * LIMIT:
            raise HTTPException(413, "Rendered PDF too large")
        result = await asyncio.to_thread(pdf.read_bytes)
        if not result.startswith(b"%PDF-"):
            raise HTTPException(422, "Invalid PDF output")
        return result


async def read_document(request: Request) -> bytes:
    body = bytearray()
    try:
        async with asyncio.timeout(30):
            async for part in request.stream():
                if len(body) + len(part) > LIMIT:
                    raise HTTPException(413, "Office file too large")
                body.extend(part)
    except TimeoutError as exc:
        raise HTTPException(408, "Office upload timed out") from exc
    except ClientDisconnect as exc:
        raise HTTPException(400, "Office upload interrupted") from exc
    return bytes(body)


def office_routes():
    router = APIRouter()
    slots = asyncio.Semaphore(2)
    cache = OrderedDict()
    pending = 0

    @router.post("/documents/preview/{kind}")
    async def preview(request: Request, kind: str):
        nonlocal pending
        if kind not in FORMATS or request.headers.get("content-type") != "application/octet-stream":
            raise HTTPException(415, "Unsupported preview format")
        if pending >= 6:
            raise HTTPException(429, "Preview queue is full")
        pending += 1
        try:
            async with slots:
                data = await read_document(request)
                key = (request.state.principal.owner, kind, hashlib.sha256(data).digest())
                if key not in cache:
                    await asyncio.to_thread(validate, data, kind)
                    pdf = await convert(data, kind)
                    cache[key] = pdf
                    while len(cache) > 8 or sum(map(len, cache.values())) > CACHE_BYTES:
                        cache.popitem(last=False)
                cache.move_to_end(key)
                return Response(
                    cache[key],
                    media_type="application/pdf",
                    headers={
                        "Cache-Control": "private, no-store",
                        "X-Content-Type-Options": "nosniff",
                    },
                )
        finally:
            pending -= 1

    return router
