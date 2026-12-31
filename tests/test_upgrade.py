from test_core_runs import assistant, send, wait
from test_service import running

from super_agent.settings import Settings


async def test_avatar_catalog_persistence(tmp_path):
    import hashlib
    from pathlib import Path

    from super_agent.migrate import migrate

    cfg = Settings(data_dir=tmp_path)
    async with running(cfg) as (_, client):
        home = await assistant(client)
        catalog = (await client.get("/bot-avatars")).raise_for_status().json()["catalog"]
        root = Path(__file__).resolve().parents[1] / "web_ui/frontend/public/bot-avatars"
        assert (
            len(
                {
                    hashlib.sha256((root / (c["id"] + ".webp")).read_bytes()).digest()
                    for c in catalog
                }
            )
            == 25
        )
        assert [item["id"] for item in catalog[:5]] == [
            "whale",
            "tiger",
            "cat",
            "guinea-pig",
            "panda",
        ]
        put = "/bot-avatars/" + home["agent_id"]
        assert (await client.post(put, json={"avatar_id": "unknown"})).status_code == 422
        for avatar in ("whale", "tiger", "cat", "guinea-pig", "panda", "fox"):
            (await client.post(put, json={"avatar_id": avatar})).raise_for_status()
    await migrate(cfg)
    await migrate(cfg)
    async with running(cfg) as (_, client):
        assert (await client.get("/bot-avatars")).json()["choices"][home["agent_id"]] == "fox"


async def test_upgrade_legacy_local_snapshot(tmp_path):
    from super_agent.delegations import store
    from super_agent.migrate import migrate
    from super_agent.records import agent_avatars, team_receipts

    cfg = Settings(data_dir=tmp_path)
    async with running(cfg) as (app, client):
        home = await assistant(client)
        old = await send(client, home, "legacy", "你好")
        old = await wait(client, old["id"], {"succeeded"})
        # The previous release had the same native tables and neither of these two harness tables.
        async with app.state.engine.begin() as conn:
            for table in (
                store.commands,
                store.attempts,
                store.calls,
                store.plans,
                store.receipts,
                store.reviews,
                store.schema,
            ):
                await conn.run_sync(table.drop)
            await conn.run_sync(team_receipts.drop)
            await conn.run_sync(agent_avatars.drop)
    await migrate(cfg)
    await migrate(cfg)
    async with running(cfg) as (app, client):
        async with app.state.engine.connect() as conn:
            assert await store.ready(conn)
        assert (await send(client, home, "legacy", "你好"))["result"] == old["result"]
        assert len((await client.get("/bot-avatars")).raise_for_status().json()["catalog"]) == 25


async def test_group_v3_and_archived_ticket_survive_protocol_upgrade(tmp_path):
    from uuid import uuid4

    from sqlalchemy import insert, select
    from test_groups import make
    from test_groups import send as send_group
    from test_groups import wait as wait_group

    from super_agent.delegations import store
    from super_agent.groups.store import schema
    from super_agent.migrate import migrate
    from super_agent.records import runs, team_receipts

    cfg = Settings(data_dir=tmp_path, group_mode="on")
    async with running(cfg) as (app, c):
        group = await make(c)
        post = await send_group(c, group, "historic")
        await wait_group(c, group, post, ["completed"])
        h = await assistant(c)
        previous = await wait(c, (await send(c, h, "history", "你好"))["id"], {"succeeded"})
        ticket = uuid4().hex
        async with app.state.engine.begin() as conn:
            assert await conn.scalar(select(schema.c.version).filter_by(id="groups")) == 3
            row = dict(
                (await conn.execute(select(runs).filter_by(id=previous["id"]))).mappings().one()
            )
            row.update(id=ticket, request_id=uuid4().hex)
            row["data"]["request"].update(attachments=[{"filename": "old.csv"}])
            row["data"]["team"] = {
                "source": "archived",
                "revision": 2,
                "count": 1,
                "steps": {"review": {"name": "审稿", "state": "succeeded", "attempt": 1}},
            }
            await conn.execute(insert(runs).values(**row))
            await conn.execute(
                insert(team_receipts).values(
                    operation=uuid4().hex, run_id=ticket, payload={"status": "ok"}
                )
            )
            for table in (
                store.commands,
                store.attempts,
                store.calls,
                store.plans,
                store.receipts,
                store.reviews,
                store.schema,
            ):
                await conn.run_sync(table.drop)
    await migrate(cfg)
    await migrate(cfg)
    async with running(cfg) as (app, c):
        old = (await c.get("/runs/" + ticket)).raise_for_status().json()
        assert old["team"]["members"][0]["name"] == "审稿" and old["team"]["filename"] == "old.csv"
        await wait_group(c, group, post, ["completed"])
        async with app.state.engine.connect() as conn:
            assert await store.ready(conn)
            assert await conn.scalar(select(team_receipts.c.payload).filter_by(run_id=ticket)) == {
                "status": "ok"
            }
