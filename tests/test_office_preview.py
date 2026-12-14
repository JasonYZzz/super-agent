import io
import zipfile
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, Request

from super_agent import office_preview as office
from super_agent.identity import Principal


def document(*names):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name in names:
            archive.writestr(name, b"<document/>")
    return buf.getvalue()


@pytest.fixture
async def client():
    app = FastAPI()

    @app.middleware("http")
    async def principal(request: Request, call_next):
        request.state.principal = Principal(request.headers.get("test-user", "one"), False)
        return await call_next(request)

    app.include_router(office.office_routes())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost/documents/preview/",
        headers={"content-type": "application/octet-stream"},
    ) as session:
        yield session


@pytest.mark.parametrize("kind", sorted(office.FORMATS))
async def test_office_cache_per_user_and_content(client, monkeypatch, kind):
    render = AsyncMock(return_value=b"%PDF-preview")
    monkeypatch.setattr(office, "convert", render)
    data = document(office.PARTS[kind]) if kind in office.PARTS else office.OLE
    for _ in range(2):
        response = await client.post(kind, content=data)
        assert response.status_code == 200
        assert response.content == b"%PDF-preview"
        assert response.headers["content-type"] == "application/pdf"
        assert "no-store" in response.headers["cache-control"]
    render.assert_awaited_once_with(data, kind)
    await client.post(kind, content=data, headers={"test-user": "two"})
    await client.post(kind, content=data + b"new version")
    assert render.await_count == 3


async def test_reject_before_conversion(client, monkeypatch):
    render = AsyncMock()
    monkeypatch.setattr(office, "convert", render)
    assert (await client.post("pdf", content=b"%PDF")).status_code == 415
    assert (await client.post("doc", content=b"/etc/hosts")).status_code == 422
    assert (await client.post("pptx", content=b"PK")).status_code == 422
    assert (await client.post("xlsx", content=document("word/document.xml"))).status_code == 422
    macros = document("ppt/presentation.xml", "ppt/vbaProject.bin")
    assert (await client.post("pptx", content=macros)).status_code == 422
    monkeypatch.setattr(office, "LIMIT", 4)

    async def chunks():
        yield b"123"
        yield b"45"

    assert (await client.post("xls", content=chunks())).status_code == 413
    render.assert_not_awaited()


async def test_missing_engine_can_retry(client, monkeypatch):
    monkeypatch.setenv("HARNESS_SOFFICE", "missing-office-test-program")
    assert (await client.post("ppt", content=office.OLE)).status_code == 503
    monkeypatch.setattr(office, "convert", AsyncMock(return_value=b"%PDF-preview"))
    assert (await client.post("ppt", content=office.OLE)).status_code == 200
