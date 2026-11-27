import hashlib
import json
import logging
from typing import Literal

from agentscope.event import ModelCallEndEvent
from agentscope.middleware import MiddlewareBase
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from .records import insert_once, reports, tickets, updates

log = logging.getLogger("uvicorn.error.harness")
MAX_REPORT_BYTES = 256 * 1024


class ReportInput(BaseModel):
    text: str = Field(min_length=1, max_length=65000)


class TicketInput(BaseModel):
    number: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class UpdateInput(TicketInput):
    expected_revision: int = Field(ge=1)
    status: Literal["open", "resolved"]


class WorkspaceTools(MiddlewareBase):
    def __init__(self, engine, owner, session, workspace):
        self.engine = engine
        self.owner = owner
        self.session = session
        self.ws = workspace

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
        return [
            FunctionTool(self.publish_report, input_schema=ReportInput, is_concurrency_safe=False),
            FunctionTool(
                self.lookup_ticket,
                input_schema=TicketInput,
                is_read_only=True,
                permission=PermissionDecision(
                    behavior=PermissionBehavior.ALLOW, message="Read owned ticket"
                ),
            ),
            FunctionTool(self.update_ticket, input_schema=UpdateInput, is_concurrency_safe=False),
        ]

    async def publish_report(self, text: str) -> str:
        """Publish the confirmed UTF-8 Markdown text and return its downloadable receipt."""
        data = ReportInput(text=text).text.encode()
        digest = hashlib.sha256(data).hexdigest()
        path = f"artifacts/{self.session}/{digest}.md"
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
            if (await conn.execute(stmt)).scalar_one_or_none() is not None:
                await backend.write_file(target, data)
            actual = await read_verified(backend, target, values)
            if actual != data:
                raise ValueError("Published report verification failed")
        log.info(
            "report.published owner=%s session=%s sha256=%s bytes=%d",
            self.owner,
            self.session,
            digest,
            len(data),
        )
        return json.dumps({"path": path, "sha256": digest, "size": len(data)})

    async def lookup_ticket(self, number: str) -> str:
        """Read an owned ticket, including the revision required to change its status."""
        async with self.engine.connect() as conn:
            row = (
                (await conn.execute(select(tickets).filter_by(owner=self.owner, number=number)))
                .mappings()
                .one_or_none()
            )
        if row is None:
            return "Ticket not found"
        return json.dumps(
            {k: row[k] for k in ("number", "description", "revision", "status")}, ensure_ascii=False
        )

    async def update_ticket(self, number: str, expected_revision: int, status: str) -> str:
        """Set the status of an owned ticket at its expected revision and return an operation ID."""
        args = UpdateInput(number=number, expected_revision=expected_revision, status=status)
        operation = hashlib.sha256(
            json.dumps([self.owner, self.session, args.model_dump()], sort_keys=True).encode()
        ).hexdigest()
        async with self.engine.begin() as conn:
            stmt = insert_once(
                updates,
                {"operation": operation, "revision": expected_revision + 1},
                conn.dialect.name,
            ).returning(updates.c.operation)
            if (await conn.execute(stmt)).scalar_one_or_none() is not None:
                changed = await conn.execute(
                    update(tickets)
                    .filter_by(owner=self.owner, number=number, revision=expected_revision)
                    .values(status=status, revision=expected_revision + 1)
                )
                if changed.rowcount != 1:
                    raise ValueError("Ticket missing or its revision changed; read it again")
        log.info(
            "ticket.updated owner=%s session=%s operation=%s", self.owner, self.session, operation
        )
        return json.dumps(
            {
                "operation_id": operation,
                "number": number,
                "status": status,
                "revision": expected_revision + 1,
            }
        )


async def read_verified(backend, target, record):
    if not await backend.file_exists(target):
        raise FileNotFoundError("Published report missing")
    data = bytearray()
    async for chunk in backend.read_stream(target):
        if len(data) + len(chunk) > min(record["size"], MAX_REPORT_BYTES):
            raise ValueError("Report exceeds committed size")
        data.extend(chunk)
    if len(data) != record["size"] or hashlib.sha256(data).hexdigest() != record["digest"]:
        raise ValueError("Report content differs from committed receipt")
    return bytes(data)
