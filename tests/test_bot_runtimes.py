from dataclasses import replace

from test_core_runs import assistant
from test_delegation_recovery import member
from test_groups import key
from test_service import running

from super_agent.delegations.runtimes import Capability
from super_agent.settings import Settings


def test_preflight_fails_closed():
    ready = Capability("codex", "1.0", True, "model-a", "high", frozenset({"read"}))
    assert ready.blockers("model-a", "high", ["read"]) == []
    assert ready.blockers("alias", "low", ["write"]) == [
        "model_mismatch",
        "effort_unverified",
        "missing_tools",
    ]
    assert replace(ready, default_only=True).blockers("model-b") == ["default_only"]
    assert replace(ready, authenticated=False).blockers("model-a") == ["login_required"]
    assert "model_unverified" in replace(ready, model=None).blockers("model-a")


async def test_member_models_are_pinned_to_the_correct_sessions(tmp_path):
    async with running(Settings(data_dir=tmp_path, multi_bot_mode="on")) as (_, c):
        h = await assistant(c)
        members = [await member(c, "甲"), await member(c, "乙")]
        config = (await c.get("/sessions/", params={"agent_id": h["agent_id"]})).json()["sessions"][
            0
        ]["session"]["config"]["chat_model_config"]
        other = (
            (
                await c.post(
                    "/credential/", json={"data": {"type": "harness_demo", "name": "Member"}}
                )
            )
            .raise_for_status()
            .json()
        )
        selected = {**config, "credential_id": other["credential_id"]}
        data = {
            "leader": h["agent_id"],
            "name": "test",
            "members": members,
            "model": config,
            "member_models": {members[1]: selected},
            "request_id": key(),
        }
        url = "/workbench/teams"
        team = (await c.post(url, json=data)).raise_for_status().json()
        assert (await c.post(url, json=data)).raise_for_status().json()["id"] == team["id"]
        for aid, model in zip(members, [config, selected], strict=True):
            session = (await c.get("/sessions/", params={"agent_id": aid})).json()["sessions"][0][
                "session"
            ]
            assert session["config"]["chat_model_config"]["credential_id"] == model["credential_id"]
        data["member_models"] = {"outsider": config}
        assert (await c.post(url, json=data)).status_code == 422


def test_portable_roles_reject_private_identifiers():
    from super_agent.groups.bots import Manifest, private_role

    role = Manifest(format="super-agent.role.v1", name="editor", system_prompt="Read docs/plan.md")
    assert not private_role(role)
    for value in (
        "/Users/local/private",
        "/home/user/a",
        "~/project",
        r"C:\Users\operator",
        "name@example.org",
        "login=person",
        "credential_id: demo",
        "Bearer value",
        'token="secret"',
        "-----BEGIN PRIVATE KEY-----",
    ):
        assert private_role(role.model_copy(update={"responsibility": value}))


async def test_member_default_edit_does_not_redirect_pending_work(tmp_path, monkeypatch):
    from agentscope.message import TextBlock
    from test_core_runs import answer, invoke, receipts, send, system_prompt, wait

    from super_agent.demo_model import DemoModel

    async def model(self, model_name, messages, **kwargs):
        if "InspectionRole" in system_prompt(messages):
            if not any(r.name == "report_work" for r in receipts(messages)):
                return answer(invoke("report_work", decision="answer", text="pinned-415"))
            return answer(TextBlock(text="done"))
        if not any(
            r.name == "delegate_work" for r in receipts(messages)
        ) and "pinned-415" not in str(messages):
            return answer(
                invoke(
                    "delegate_work",
                    tasks=[{"agent_id": aid, "goal": "核验", "requires_approval": True}],
                )
            )
        return answer(TextBlock(text="复核结束"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path, multi_bot_mode="on", group_mode="on")) as (_, c):
        h = await assistant(c)
        aid = await member(c)
        rid = (await send(c, h, key(), "冻结配置"))["id"]
        root = "/runs/" + rid
        before = await wait(c, rid, {"waiting_user"})
        step = before["collaboration"]["steps"][0]
        assert step["approval_pending"]
        url = "/workbench/bots/" + aid
        bot = (await c.get(url)).raise_for_status().json()
        config = (await c.get("/sessions/", params={"agent_id": h["agent_id"]})).json()["sessions"][
            0
        ]["session"]["config"]["chat_model_config"]
        other = (
            (
                await c.post(
                    "/credential/", json={"data": {"type": "harness_demo", "name": "New default"}}
                )
            )
            .raise_for_status()
            .json()
        )
        response = await c.patch(
            url,
            json={
                "request_id": key(),
                "version": bot["version"],
                "model": {**config, "credential_id": other["credential_id"]},
            },
        )
        response.raise_for_status()
        row = (await c.get(root)).raise_for_status().json()
        (
            await c.post(
                root + "/delegations/" + step["id"] + "/actions",
                json={
                    "request_id": key(),
                    "version": row["version"],
                    "action": "approve",
                    "reason": "通过",
                },
            )
        ).raise_for_status()
        final = await wait(c, rid, {"succeeded"})
        done = final["collaboration"]["steps"][0]
        sessions = (await c.get("/sessions/", params={"agent_id": aid})).json()["sessions"]
        selected = next(s["session"] for s in sessions if s["session"]["id"] == done["session_id"])
        assert selected["config"]["chat_model_config"]["credential_id"] == config["credential_id"]
        report = root + "/delegations/" + step["id"] + "/reports/1"
        assert (await c.get(report)).status_code == 200
        version = response.json()["version"]
        for paused in (True, False):
            response = await c.patch(
                url, json={"request_id": key(), "version": version, "paused": paused}
            )
            version = response.raise_for_status().json()["version"]
            assert (await c.get(report)).status_code in {403, 409}


async def test_runtime_preflight_does_not_inherit_login_or_run_prompts(tmp_path, monkeypatch):
    from super_agent.delegations import runtimes

    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "probe.log"
    for runtime in runtimes.EXECUTABLES:
        path = bindir / runtime
        path.write_text(
            "#!/bin/sh\n"
            'test -z "$EXAMPLE_SECRET" && test "$HOME" -ef "$PWD" || exit 3\n'
            f'echo "$*" >> "{log}"\n'
            'case "$*" in\n'
            '  --version) echo "1.2.3";;\n'
            '  --help|"exec --help") printf "%s\\n" --model --print --output-format --permission-mode --json --sandbox;;\n'
            "  *) exit 5;;\nesac\n"
        )
        path.chmod(0o700)
    original = runtimes.shutil.which
    monkeypatch.setattr(
        runtimes.shutil,
        "which",
        lambda name, *a, **kw: (
            str(bindir / name) if name in runtimes.EXECUTABLES else original(name, *a, **kw)
        ),
    )
    monkeypatch.setenv("EXAMPLE_SECRET", "must-not-be-exported")
    body = [
        {"runtime": r, "model": "chosen", "effort": "high"}
        for r in ("codex", "kimi", "claude", "codex")
    ]
    route = "/workbench/bot-runtimes/preflight"
    cfg = Settings(data_dir=tmp_path / "data", group_mode="on", multi_bot_mode="on")
    async with running(cfg) as (_, c):
        assert (await c.post(route, json=body)).status_code == 403
        assert not log.exists()
    async with running(cfg.model_copy(update={"multi_bot_runtime_probe": True})) as (_, c):
        assert (await c.post(route, json=[{"runtime": "sh", "model": "bad"}])).status_code == 422
        result = (await c.post(route, json=body)).raise_for_status().json()
        assert len(result) == 4 and result[0] == result[-1]
        assert all(r["version"] == "1.2.3" and r["actual_model"] is None for r in result)
        assert all("effort_unsupported" in r["blockers"] for r in result)
        assert "cli_incompatible" in result[1]["blockers"]
        assert "cli_incompatible" not in result[0]["blockers"]
        assert sorted(log.read_text().splitlines()) == sorted(
            ["--version"] * 3 + ["--help"] * 2 + ["exec --help"]
        )


async def test_team_and_group_profile_precedence(tmp_path):
    from test_groups import BASE

    cfg = Settings(data_dir=tmp_path, multi_bot_mode="on", group_mode="on")
    async with running(cfg) as (_, c):
        h = await assistant(c)
        a, b = await member(c, "first"), await member(c, "second")
        model = (await c.get("/sessions/", params={"agent_id": h["agent_id"]})).json()["sessions"][
            0
        ]["session"]["config"]["chat_model_config"]
        other = (
            (await c.post("/credential/", json={"data": {"type": "harness_demo", "name": key()}}))
            .raise_for_status()
            .json()
        )
        default = dict(model, credential_id=other["credential_id"])
        for aid in (a, b):
            (
                await c.patch(
                    "/workbench/bots/" + aid,
                    json={"model": default, "request_id": key(), "version": 0},
                )
            ).raise_for_status()
        preview = (await c.get("/workbench/role-defaults")).raise_for_status().json()
        assert "credential_id" not in str(preview) and preview[a]["model"] == "demo"
        team = {
            "leader": h["agent_id"],
            "members": [a, b],
            "name": "native",
            "model": model,
            "member_models": {b: model},
            "request_id": key(),
        }
        (await c.post("/workbench/teams", json=team)).raise_for_status()
        for aid, expected in [(a, default), (b, model)]:
            s = (await c.get("/sessions/", params={"agent_id": aid})).json()["sessions"][0][
                "session"
            ]
            assert s["config"]["chat_model_config"]["credential_id"] == expected["credential_id"]
        group = (
            (
                await c.post(
                    BASE,
                    json={
                        "name": "room",
                        "request_id": key(),
                        "members": [
                            {"agent_id": a, "model": model, "inherit": True},
                            {"agent_id": b, "model": model},
                        ],
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        assert [x["model_source"] for x in group["members"]] == ["profile", "member"]
        assert group["members"][0]["model"]["credential_id"] == default["credential_id"]
