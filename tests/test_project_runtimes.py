import asyncio
import json

import pytest

from super_agent.delegations.adapter import CliWorker, resolve_alias
from super_agent.delegations.runtimes import Capability, Probe


@pytest.mark.parametrize("runtime", ["codex", "kimi", "claude"])
async def test_cli_worker_bounded_lifecycle(runtime, tmp_path):
    exe = tmp_path / runtime
    probe = Probe(runtime=runtime, model="chosen")
    cap = Capability(runtime, "1.0", True, "chosen")

    def worker(events):
        exe.write_text(
            "#!/bin/sh\ncat >/dev/null\n"
            + "\n".join(f"echo '{json.dumps(event)}'" for event in events)
        )
        exe.chmod(0o700)
        return CliWorker(exe, cap, {})

    usage = {"input_tokens": 73, "output_tokens": 14, "cached_input_tokens": 11}
    events = [{"type": "system", "model": "chosen"}]
    if runtime == "codex":
        events += [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
            {"type": "turn.completed", "usage": usage},
        ]
    else:
        events.append({"type": "result", "result": "done", "usage": usage})
    ok = await worker(events).run(probe, "only stdin")
    assert ok.text == "done" and ok.events[-1] == "finish" and ok.usage.output_tokens == 14
    assert (await worker(events[1:]).run(probe, "")).state == "model_unverified"
    events[0]["model"] = "wrong"
    bad = await worker(events).run(probe, "")
    assert bad.state == "model_mismatch" and not bad.text
    exe.write_text("#!/bin/sh\nexec sleep 40\n")
    blocked = CliWorker(exe, cap, {})
    assert (await blocked.run(probe, "", timeout=0.1)).state == "timeout"
    assert blocked.process.returncode is not None
    task = CliWorker(exe, cap, {})
    call = asyncio.create_task(task.run(probe, ""))
    await asyncio.sleep(0.1)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert task.process.returncode is not None


def test_conflicting_model_aliases_fail_closed():
    with pytest.raises(ValueError, match="ambiguous"):
        resolve_alias("m", {"m": ["one", "two"]})
    assert resolve_alias("m", {"m": ["one"]}) == "one"


from test_collaboration import code_source  # noqa: F401


@pytest.mark.parametrize("runtime", ["codex", "kimi", "claude"])
async def test_cli_delegation_never_uses_fallback(tmp_path, code_source, runtime, monkeypatch):  # noqa: F811
    from agentscope.message import TextBlock
    from test_core_runs import answer, assistant, invoke, receipts, send, system_prompt, wait
    from test_groups import key
    from test_project_collaboration import config, post, setup
    from test_service import running

    from super_agent.demo_model import DemoModel
    from super_agent.settings import RuntimeLauncher

    exe = tmp_path / runtime
    exe.write_text("""#!/bin/sh
grep 'private change' >/dev/null || exit 1
echo '{"type":"result","model":"offline","result":"cli-final","usage":{"input_tokens":74,"output_tokens":18}}'
""")
    exe.chmod(0o700)
    cfg = config(tmp_path)
    cfg.multi_bot_runtime_probe = True
    cfg.multi_bot_launchers = {
        runtime: RuntimeLauncher(
            executable=exe, version="1", model="offline", authenticated=True, isolated=True
        )
    }
    (code_source / "role.md").write_text("cli-review")
    async with running(cfg) as (_, c):
        h = await assistant(c)
        model = (await c.get("/sessions/", params={"agent_id": h["agent_id"]})).json()["sessions"][
            0
        ]["session"]["config"]["chat_model_config"]
        url, baseline = await setup(c, code_source)
        role = {
            "name": "CLI",
            "responsibility": "read only",
            "document": "role.md",
            "runtime": runtime,
            "target": "offline",
        }
        card = (
            await post(
                c,
                url + "/roles",
                draft={"project_id": url.split("/")[-1], "baseline": baseline, "roles": [role]},
            )
        )["cards"][0]
        ready = await post(c, url + "/roles/" + card["id"], action="create", version=1, model=model)
        assert ready["state"] == "ready" and ready["context_owner"] == "native"
        goal = "check selected file"
        grant = await post(
            c,
            url + "/grants",
            role_id=card["id"],
            agent_id=ready["agent"],
            paths=["README.md"],
            goal=goal,
            baseline=baseline,
        )

        async def offline(self, model_name, messages, **kwargs):
            assert "cli-review" not in system_prompt(messages)
            if "cli-final" not in str(messages) and not receipts(messages):
                return answer(
                    invoke(
                        "delegate_work",
                        tasks=[
                            {
                                "agent_id": ready["agent"],
                                "goal": goal,
                                "grant": grant["id"],
                                "acceptance": "read",
                                "intent": "assignment",
                            }
                        ],
                    )
                )
            return answer(TextBlock(text="done"))

        monkeypatch.setattr(DemoModel, "_call_api", offline)
        rid = (await send(c, h, key(), "run"))["id"]
        row = await wait(c, rid, {"waiting_user", "succeeded"})
        step = row["collaboration"]["steps"][0]
        assert step["model"] == "offline"
        await post(
            c,
            f"/runs/{rid}/delegations/" + step["id"] + "/actions",
            action="approve",
            version=row["version"],
            reason="test",
        )
        final = await wait(c, rid, {"waiting_user", "succeeded"})
        w = (await c.get(url + "/workers")).json()
        assert final["state"] == "succeeded", (w, final["collaboration"]["steps"])
        assert (
            len(w) == 1
            and w[0]["runtime_state"] == "completed"
            and w[0]["actual_model"] == "offline"
        )
        assert final["collaboration"]["member_tokens"] == 92
