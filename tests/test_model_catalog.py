import httpx
from agentscope.credential import CredentialFactory

from super_agent.app import build_app
from super_agent.identity import owner_id
from super_agent.settings import Settings


async def test_catalog_uses_dashscope_credential_and_hides_saved_demo(tmp_path, monkeypatch):
    cfg = Settings(data_dir=tmp_path)
    owner = owner_id("local", "development", "operator")
    demo = build_app(cfg, enable_demo=True)
    async with demo.router.lifespan_context(demo):
        await demo.state.storage.upsert_credential(
            owner, CredentialFactory.from_dict({"type": "harness_demo", "name": "Offline"})
        )

    app = build_app(cfg)
    transport = httpx.ASGITransport(app=app)
    calls = []

    async def models(request):
        calls.append((str(request.url), request.headers["authorization"]))
        if request.headers["authorization"] == "Bearer expired":
            return httpx.Response(401)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "qwen4-max"},
                    {"id": "qwen4-max"},
                    {"id": "deepseek-v4.1-flash"},
                    {"id": "kimi-k2.7-code"},
                    {"id": "qwen-image-3.0-pro"},
                    {"id": "qwen-audio-3.0-asr-flash"},
                    {"id": "wan3.0-video"},
                ],
            },
        )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client,
    ):
        upstream = httpx.MockTransport(models)
        monkeypatch.setattr(
            httpx.AsyncClient,
            "_transport_for_url",
            lambda instance, _url: transport if instance is client else upstream,
        )
        base = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
        provider = "dashscope_credential"
        for credential_id, key, endpoint, user_id in [
            ("current", "configured", base, owner),
            ("expired", "expired", base, owner),
            ("foreign", "private", base, "other-owner"),
            ("custom", "custom", "https://gateway.example/v1", owner),
        ]:
            await app.state.storage.upsert_credential(
                user_id,
                CredentialFactory.from_dict(
                    {"id": credential_id, "type": provider, "api_key": key, "base_url": endpoint}
                ),
            )

        credentials = (await client.get("/credential/")).raise_for_status().json()["credentials"]
        assert {c["id"] for c in credentials} == {"current", "expired", "custom"}
        assert (await client.get("/model/", params={"provider": "harness_demo"})).status_code == 404

        async def list_for(credential_id):
            return await client.get(
                "/model/", params={"provider": provider, "credential_id": credential_id}
            )

        builtin = (await client.get("/model/", params={"provider": provider})).json()
        result = (await list_for("current")).raise_for_status().json()
        assert result["total"] == 3
        cards = {card["name"]: card for card in result["models"]}
        assert cards["qwen4-max"]["model_class"] == "dashscope_chat"
        assert cards["qwen4-max"]["context_size"] == 1000000
        assert cards["kimi-k2.7-code"]["output_size"] is None
        assert cards["deepseek-v4.1-flash"] == next(
            card for card in builtin["models"] if card["name"] == "deepseek-v4.1-flash"
        )
        assert (await list_for("expired")).raise_for_status().json() == builtin
        assert (await list_for("custom")).raise_for_status().json() == builtin
        assert (await list_for("foreign")).status_code == 404
        assert calls == [
            (base + "/models", "Bearer configured"),
            (base + "/models", "Bearer expired"),
        ]
