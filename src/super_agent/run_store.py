"""Revisioned task state, idempotent admission and replayable public history."""

import time

from fastapi import HTTPException
from sqlalchemy import insert, select, update

from .records import insert_once, run_events, runs

TERMINAL = {"succeeded", "failed", "canceled"}


class RunStore:
    def __init__(self, engine):
        self.engine = engine

    async def one(self, **keys):
        async with self.engine.connect() as conn:
            row = (await conn.execute(select(runs).filter_by(**keys))).mappings().one_or_none()
            return dict(row) if row else None

    async def create(self, values):
        now = time.time()
        values.update(version=1, created=now, updated=now, next_check=now)
        async with self.engine.begin() as conn:
            stmt = insert_once(runs, values, conn.dialect.name).returning(runs.c.id)
            accepted = (await conn.execute(stmt)).scalar_one_or_none()
            if accepted:
                await self.event(conn, accepted, 1, values["state"], values["data"]["detail"], now)
        row = await self.one(owner=values["owner"], request_id=values["request_id"])
        if not row:
            raise HTTPException(409, "此会话已有执行中的任务")
        if row["fingerprint"] != values["fingerprint"]:
            raise HTTPException(409, "该请求编号已经用于其他输入")
        return row

    @staticmethod
    async def event(conn, rid, seq, state, detail, now):
        await conn.execute(
            insert(run_events).values(run_id=rid, seq=seq, state=state, detail=detail, created=now)
        )

    async def move(self, row, state, detail, *, delay=0, event_detail=None, **changes):
        now = time.time()
        data = dict(row["data"], **changes, detail=detail)
        if state in TERMINAL:
            data.pop("credential_envelope", None)
        if data["request"].get("conversation"):
            dialogue = list(data.get("dialogue", []))
            if len(data.get("supplements", [])) > len(row["data"].get("supplements", [])):
                dialogue.append({"role": "user", "text": data["supplements"][-1]})
            elif (
                state == "waiting_user"
                and data.get("reason")
                and (row["state"] != state or row["data"].get("reason") != data.get("reason"))
            ):
                dialogue.append({"role": "assistant", "text": detail})
            elif data["request"].get("remote_consent") and not row["data"]["request"].get(
                "remote_consent"
            ):
                dialogue.append({"role": "user", "text": "同意本次远程处理及可能产生的费用。"})
            data["dialogue"] = dialogue
        seq = row["version"] + 1
        async with self.engine.begin() as conn:
            changed = await conn.execute(
                update(runs)
                .filter_by(id=row["id"], version=row["version"])
                .values(
                    state=state,
                    data=data,
                    updated=now,
                    next_check=now + delay,
                    version=seq,
                    active_session=None if state in TERMINAL else row["session_id"],
                )
            )
            if not changed.rowcount:
                return None
            await self.event(conn, row["id"], seq, state, event_detail or detail, now)
        return dict(row, state=state, data=data, version=seq, updated=now)

    async def command_result(self, updated, row, request_id, key):
        if updated:
            return updated
        # A concurrent replay can win the version check while this caller is awaiting I/O.
        latest = await self.one(id=row["id"], owner=row["owner"])
        if latest and latest["data"].get("commands", {}).get(request_id) == key:
            return latest
        raise HTTPException(409, "任务已更新，请刷新状态")

    async def due(self):
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                select(runs)
                .where(
                    runs.c.state.not_in(TERMINAL | {"waiting_reconciliation"}),
                    runs.c.next_check <= time.time(),
                )
                .order_by(runs.c.next_check)
                .limit(64)
            )
            return [dict(row) for row in rows.mappings()]

    async def later(self, row, seconds):
        async with self.engine.begin() as conn:
            await conn.execute(
                update(runs)
                .filter_by(id=row["id"], version=row["version"])
                .values(next_check=time.time() + seconds)
            )

    async def history(self, rid, after):
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                select(run_events)
                .where(run_events.c.run_id == rid, run_events.c.seq > after)
                .order_by(run_events.c.seq)
                .limit(200)
            )
            return [dict(r) for r in rows.mappings()]

    async def recent(self, owner, session_id, before=None):
        stmt = select(runs).filter_by(owner=owner)
        if session_id:
            stmt = stmt.filter_by(session_id=session_id)
        if before:
            cursor = await self.one(id=before, owner=owner)
            if not cursor or (session_id and cursor["session_id"] != session_id):
                raise HTTPException(404, "消息游标不存在")
            stmt = stmt.where(
                (runs.c.created < cursor["created"])
                | ((runs.c.created == cursor["created"]) & (runs.c.id < cursor["id"]))
            )
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                stmt.order_by(runs.c.created.desc(), runs.c.id.desc()).limit(100)
            )
            return [dict(r) for r in rows.mappings()]
