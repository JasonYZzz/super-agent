import asyncio
import hashlib
import json
import logging
import time
from pathlib import Path

from agentscope.event import ModelCallEndEvent
from agentscope.middleware import MiddlewareBase
from agentscope.tool import FunctionTool
from agentscope.workspace import LocalWorkspace
from pydantic import BaseModel, Field

from .projects import execution
from .records import insert_once, report_labels, reports
from .run_files import MAX_PACKAGE, inside

log = logging.getLogger("uvicorn.error.harness")


class Publication(BaseModel):
    source: str | None = Field(default=None, description="For a revision only, the output/… read with for_revision=true.")


class PublishFileInput(Publication):
    path: str = Field(min_length=1, max_length=1024)


def file_bytes(root, name):
    if any(part.startswith(".") for part in Path(name).parts):
        raise ValueError("不能发布隐藏文件")
    file = inside(Path(root), name)
    if file.suffix.lower() not in {
        ".docx",
        ".doc",
        ".xlsx",
        ".xls",
        ".ppt",
        ".pptx",
        ".pdf",
        ".md",
        ".txt",
        ".html",
        ".csv",
        ".tsv",
        ".json",
        ".png",
        ".jpeg",
        ".jpg",
        ".gif",
        ".webp",
    }:
        raise ValueError("不支持此文件格式")
    with file.open("rb") as stream:
        data = stream.read(MAX_PACKAGE + 1)
    if not data or len(data) > MAX_PACKAGE:
        raise ValueError("文件不能为空或超过 64 MiB")
    return data


class ReportInput(Publication):
    text: str = Field(min_length=1, max_length=65000)


class WorkspaceTools(MiddlewareBase):
    def __init__(self, engine, owner, session, workspace, outputs=None):
        self.outputs = outputs
        self.engine = engine
        self.owner = owner
        self.session = session
        self.ws = workspace

    async def on_system_prompt(self, agent, current_prompt):
        if isinstance(self.ws, LocalWorkspace):
            current_prompt += "\n无需验收时用 publish_file 或 publish_report 交付最终文件，回复用文件名。"
        project = getattr(self.ws, "project", None)
        if not project:
            return current_prompt
        root = execution(self.ws).workdir
        return current_prompt + (
            f"\n当前项目：{project['name']}。文件工具和命令的实际工作目录是 {root}。"
            "优先在此目录处理项目文件。"
            f"\n用户提供的项目说明：{project['notes']}"
        )

    async def on_reply(self, agent, input_kwargs, next_handler):
        async for item in next_handler(**input_kwargs):
            if isinstance(item, ModelCallEndEvent):
                log.info(
                    "model.usage owner=%s session=%s reply=%s input_tokens=%d output_tokens=%d",
                    self.owner,
                    self.session,
                    item.reply_id,
                    item.input_tokens,
                    item.output_tokens,
                )
            yield item

    async def list_tools(self):
        tools = [
            FunctionTool(self.publish_report, input_schema=ReportInput, is_concurrency_safe=False),
        ]

        if isinstance(self.ws, LocalWorkspace):
            tools.append(
                FunctionTool(
                    self.publish_file, input_schema=PublishFileInput, is_concurrency_safe=False
                )
            )
        return tools

    async def publish_file(self, path: str, source: str | None = None) -> str:
        """Publish a final document or image by relative path."""
        data = await asyncio.to_thread(file_bytes, execution(self.ws).workdir, path)
        return await self._publish(data, Path(path).stem[:150], Path(path).suffix.lower(), source)

    async def publish_report(self, text: str, source: str | None = None) -> str:
        """Publish the confirmed UTF-8 Markdown text and return its downloadable receipt."""
        data = ReportInput(text=text).text.encode()
        title = text.strip().splitlines()[0].lstrip("# ").strip()[:150] if text.strip() else ""
        return await self._publish(data, title, ".md", source)

    async def _publish(self, data, title, suffix, source):
        if source and (not self.outputs or suffix != ".md"):
            raise ValueError("当前会话不能修订此文件")
        extra = {}
        if self.outputs:
            current, baseline = await self.outputs.prepare(source, suffix)
        digest = hashlib.sha256(data).hexdigest()
        path = f"artifacts/{self.session}/{digest}{suffix}"
        values = {
            "owner": self.owner,
            "session": self.session,
            "path": path,
            "digest": digest,
            "size": len(data),
        }
        backend = self.ws.get_backend()
        target = backend.join_path(self.ws.workdir, path)
        # The committed SQL receipt is the publication marker. Failed writes remain private.
        async with self.engine.begin() as conn:
            stmt = insert_once(reports, values, conn.dialect.name).returning(reports.c.path)
            created = (await conn.execute(stmt)).scalar_one_or_none() is not None
            if created:
                await backend.write_file(target, data)
                await conn.execute(
                    report_labels.insert().values(
                        owner=self.owner,
                        session=self.session,
                        path=path,
                        title=title,
                        created=time.time(),
                    )
                )
            actual = await read_verified(backend, target, values)
            if actual != data:
                raise ValueError("Published report verification failed")
            if self.outputs:
                extra = await self.outputs.record(conn, current, values, baseline, created)
        log.info(
            "report.published owner=%s session=%s sha256=%s bytes=%d",
            self.owner,
            self.session,
            digest,
            len(data),
        )
        return json.dumps({"path": path, "sha256": digest, "size": len(data), **extra})


async def read_verified(backend, target, record):
    if not await backend.file_exists(target):
        raise FileNotFoundError("Published report missing")
    data = bytearray()
    async for chunk in backend.read_stream(target):
        if len(data) + len(chunk) > min(record["size"], MAX_PACKAGE):
            raise ValueError("Report exceeds committed size")
        data.extend(chunk)
    if len(data) != record["size"] or hashlib.sha256(data).hexdigest() != record["digest"]:
        raise ValueError("Report content differs from committed receipt")
    return bytes(data)
