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
    from super_agent.migrate import migrate
    from super_agent.records import agent_avatars, team_receipts

    cfg = Settings(data_dir=tmp_path)
    async with running(cfg) as (app, client):
        home = await assistant(client)
        old = await send(client, home, "legacy", "你好")
        old = await wait(client, old["id"], {"succeeded"})
        # The previous release had the same native tables and neither of these two harness tables.
        async with app.state.engine.begin() as conn:
            await conn.run_sync(team_receipts.drop)
            await conn.run_sync(agent_avatars.drop)
    await migrate(cfg)
    await migrate(cfg)
    async with running(cfg) as (_, client):
        assert (await send(client, home, "legacy", "你好"))["result"] == old["result"]
        assert len((await client.get("/bot-avatars")).raise_for_status().json()["catalog"]) == 25
