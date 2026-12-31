"""Revisioned task state, idempotent admission and replayable public history."""

import time
from contextlib import nullcontext

from fastapi import HTTPException
from sqlalchemy import insert, select, update

from .records import insert_once, run_events, runs, source_events, source_policies

TERMINAL = {"succeeded", "failed", "canceled"}


class RunStore:
    def __init__(self, engine):
        self.engine = engine

    async def one(self, **keys):
        async with self.engine.connect() as conn:
            row = (await conn.execute(select(runs).filter_by(**keys))).mappings().one_or_none()
            return dict(row) if row else None

    @staticmethod
    async def lock_source_policy(conn, owner, source):
        version = source["policy_version"]
        result = await conn.execute(
            update(source_policies)
            .filter_by(owner=owner, version=version, mode="observe")
            .values(version=version)
        )
        return bool(result.rowcount)

    async def source_authorized(self, owner, source):
        if not source:
            return True
        async with self.engine.connect() as conn:
            return bool(
                await conn.scalar(
                    select(source_policies.c.version).filter_by(
                        owner=owner, version=source["policy_version"], mode="observe"
                    )
                )
            )

    async def create(self, values):
        now = time.time()
        values.update(version=1, created=now, updated=now, next_check=now)
        async with self.engine.begin() as conn:
            stmt = insert_once(runs, values, conn.dialect.name).returning(runs.c.id)
            accepted = (await conn.execute(stmt)).scalar_one_or_none()
            if accepted:
                if ref := values["data"].get("delegation"):
                    from .delegations.store import link

                    await link(conn, values, ref)
                if values["data"].get("item_link"):
                    from .groups.items import link_run

                    await link_run(conn, values)
                source = values["data"].get("source_event")
                if source:
                    # Serialize acceptance with policy edits, also on SQLite.
                    valid = await self.lock_source_policy(conn, values["owner"], source)
                    linked = await conn.execute(
                        update(source_events)
                        .filter_by(owner=values["owner"], id=source["id"], run_id=None)
                        .values(run_id=accepted)
                    )
                    if not valid or not linked.rowcount:
                        raise HTTPException(409, "来源规则或事件已改变，请刷新后重新确认")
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

    async def move(
        self,
        row,
        state,
        detail,
        *,
        delay=0,
        event_detail=None,
        verify_source=False,
        silent=False,
        transaction=None,
        **changes,
    ):
        now = time.time()
        data = dict(row["data"], **changes, detail=detail)
        if data.get("delegation") and len(data.get("supplements", [])) > len(
            row["data"].get("supplements", [])
        ):
            data.pop("member_report", None)
        if data.get("collaboration") and len(data.get("supplements", [])) > len(
            row["data"].get("supplements", [])
        ):
            plan = dict(
                data["collaboration"],
                phase="waiting_members",
                review_id=None,
                command={"action": "supplement", "actor": "owner"},
                version=data["collaboration"]["version"] + 1,
            )
            plan.pop("partial", None)
            plan.pop("resolution", None)
            data.update(collaboration=plan, review_sent=None, review_input=None)
        if (state in {"verifying", "succeeded"} or "outputs" in changes) and data.get("collaboration"):
            from .delegations.protocol import releasable

            if not releasable(data):
                raise HTTPException(409, "协作结果尚未复核")
            plan = data["collaboration"]
            if state == "succeeded" and plan.get("partial"):
                gaps = [s for s in plan["steps"] if s["state"] not in {"accepted", "notified"}]
                data["result"] = dict(
                    data["result"],
                    quality="partial",
                    missing=[
                        {"id": s["id"], "name": s["name"], "reason": s["state"]} for s in gaps
                    ],
                )
        if state in TERMINAL:
            data.pop("credential_envelope", None)
        if data["request"].get("conversation"):
            dialogue = list(data.get("dialogue", []))
            if len(data.get("supplements", [])) > len(row["data"].get("supplements", [])):
                dialogue.append({"role": "user", "text": data["supplements"][-1]})
            elif (
                state == "waiting_user"
                and data.get("reason") not in {None, "budget", "approval", "members"}
                and (row["state"] != state or row["data"].get("reason") != data.get("reason"))
            ):
                dialogue.append({"role": "assistant", "text": detail})
            elif data["request"].get("remote_consent") and not row["data"]["request"].get(
                "remote_consent"
            ):
                dialogue.append({"role": "user", "text": "同意本次远程处理及可能产生的费用。"})
            data["dialogue"] = dialogue
        seq = row["version"] + 1
        # A report publication and the corresponding version edge commit together.
        scope = self.engine.begin() if transaction is None else nullcontext(transaction)
        async with scope as conn:
            if data.get("collaboration") and ("usage" in changes or state in TERMINAL):
                from .delegations.meter import totals

                data["leader_usage"] = await totals(conn, row, leader=True)
            if (
                verify_source
                and data.get("source_event")
                and not await self.lock_source_policy(conn, row["owner"], data["source_event"])
            ):
                return None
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
            if data.get("collaboration") and len(data.get("supplements", [])) > len(
                row["data"].get("supplements", [])
            ):
                from .delegations.store import snapshot

                await snapshot(conn, row, data["collaboration"])
            if state == "succeeded" and data.get("collaboration"):
                from .delegations.store import publish

                await publish(conn, row, data)
            if data.get("project_job") and state in TERMINAL | {"running","waiting_user","waiting_reconciliation"}:
                from .delegations.workspace import finish_worker
                await finish_worker(conn,row,state,data)
            if data.get("delegation") and state in TERMINAL | {
                "waiting_user",
                "waiting_reconciliation",
            }:
                await conn.execute(
                    update(runs)
                    .filter_by(id=data["delegation"]["root"], owner=row["owner"])
                    .values(next_check=now)
                )
            if not silent:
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

    async def recent(self, owner, session_id=None, before=None, open_only=False):
        stmt = select(runs).filter_by(owner=owner)
        if session_id:
            stmt = stmt.filter_by(session_id=session_id)
        if open_only:
            stmt = stmt.filter(runs.c.state.not_in(TERMINAL))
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
