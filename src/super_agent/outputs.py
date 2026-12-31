"""Resolve a conversation's published materials without trusting paths in model text."""

import asyncio
import hashlib
import json
from pathlib import Path

from .delegations.protocol import releasable
from .projects import inventory, output_ref
from .records import receipt
from .run_files import delivery_path, digest

MAX_TEXT = 8 * 1024 * 1024


class ConversationOutputs:
    def __init__(self, tools):
        self.tools = tools
        self.owner = tools.row["owner"]
        self.session = tools.row["session_id"]
        self.files = {}

    async def load(self):
        async with self.tools.store.engine.connect() as conn:
            data = await inventory(conn, self.owner, [self.session])
        self.files = {
            f["ref"]: f
            for f in data["files"]
            if Path(f["path"]).suffix.lower() in {".md", ".txt", ".csv", ".tsv", ".json"}
        }

    def catalog(self, offset=0, limit=20):
        rows = list(self.files.values())
        result = [
            {
                "source": "output/" + f["ref"],
                "name": f["name"][:150],
                "version": f["version"],
                "document": f["document_id"],
            }
            for f in rows[offset : offset + limit]
        ]
        return json.dumps({"total": len(rows), "files": result}, ensure_ascii=False)

    async def content(self, item):
        from .plugins import read_verified

        path = item["path"]
        if item.get("run_id"):
            row = await self.tools.store.one(
                owner=self.owner, session_id=self.session, id=item["run_id"], state="succeeded"
            )
            result = row["data"]["result"] if row else {}
            expected = result.get("files", {}).get(path)
            if not expected or path not in result.get("delivery", []):
                raise ValueError("交付记录不存在")
            target = delivery_path(self.tools.core, row, path, expected)
            if target.stat().st_size > MAX_TEXT:
                raise ValueError("文本材料超过 8 MiB")
            data = await asyncio.to_thread(target.read_bytes)
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError("交付文件校验失败")
            return data
        published = await receipt(self.tools.store.engine, self.owner, self.session, path)
        if not published or published["size"] > MAX_TEXT:
            raise ValueError("文件未发布或超过 8 MiB")
        ws = self.tools.ws
        backend = ws.get_backend()
        return await read_verified(backend, backend.join_path(ws.workdir, path), published)

    async def read(self, ref, offset, for_revision):
        if not self.files:
            await self.load()
        item = self.files.get(ref)
        if not item:
            raise ValueError("当前会话没有这份材料，请核对目录")
        if for_revision and not item["path"].lower().endswith(".md"):
            raise ValueError("仅支持基于已发布的 Markdown 修订")
        data = await self.content(item)
        text = data.decode("utf-8")
        if for_revision:
            if offset != 0:
                raise ValueError("请从开头读取待修订的文件")
            current = await self.tools.active()
            source = {
                "ref": ref,
                "document_id": item["document_id"],
                "digest": hashlib.sha256(data).hexdigest(),
            }
            if not await self.tools.store.move(
                current, current["state"], "已读取待修订的报告", revision_source=source
            ):
                raise ValueError("执行已更新，请重新读取材料")
        return text[offset : offset + 12000]

    async def prepare(self, source, suffix):
        current = await self.tools.active()
        if not releasable(current["data"]):
            raise ValueError("等待成员回执后再发布文件")
        baseline = current["data"].get("revision_source")
        if source and (not baseline or source != "output/" + baseline["ref"]):
            raise ValueError("请先用 read_source 从头读取原报告，设置 for_revision=true")
        if not baseline or suffix != ".md":
            return current, None
        # Permission resumption may reconstruct middleware without rebuilding the prompt.
        await self.load()
        item = self.files.get(baseline["ref"])
        if not item or hashlib.sha256(await self.content(item)).hexdigest() != baseline["digest"]:
            raise ValueError("原版已变化，请重新核对文件")
        return current, baseline

    async def record(self, conn, current, values, baseline, created):
        outputs = list(current["data"].get("outputs", []))
        ref = output_ref(self.session, values["path"])
        unchanged = baseline and baseline["digest"] == values["digest"]
        if baseline and not created and not unchanged:
            raise ValueError("内容与已发布的其他版本相同，请核对后再提交")
        if created:
            outputs.append(
                {
                    "ref": ref,
                    "path": values["path"],
                    "digest": values["digest"],
                    "document_id": baseline["document_id"] if baseline else ref,
                    "parent_ref": baseline["ref"] if baseline else None,
                }
            )
        changes = {"outputs": outputs}
        if baseline:
            changes.update(
                revision_source=None, revision_outcome="unchanged" if unchanged else "published"
            )
        if not await self.tools.store.move(
            current,
            current["state"],
            "已核对发布回执" if created else "文件内容未变",
            transaction=conn,
            **changes,
        ):
            raise ValueError("执行已更新，请核对文件回执")
        return {"unchanged": True} if unchanged else {}


async def verify_outputs(core, row):
    """Check committed bytes again before either completion path reports success."""
    result = row["data"].get("result") or {}
    if result.get("kind") == "workspace":
        for path, expected in result["files"].items():
            target = delivery_path(core, row, path, expected)
            if await asyncio.to_thread(digest, target) != expected:
                raise ValueError("交付快照已改变")
    outputs = row["data"].get("outputs", [])
    if not outputs:
        return
    from .plugins import read_verified

    owner, aid, sid = row["owner"], row["agent_id"], row["session_id"]
    session = await core.storage.get_session(owner, aid, sid)
    if not session:
        raise ValueError("原会话已不存在")
    ws = await core.workspaces.get_workspace(owner, aid, sid, session.config.workspace_id)
    backend = ws.get_backend()
    for output in outputs:
        path = output["path"]
        published = await receipt(core.store.engine, owner, sid, path)
        if not published or published["digest"] != output["digest"]:
            raise ValueError("回执不一致")
        await read_verified(backend, backend.join_path(ws.workdir, path), published)
