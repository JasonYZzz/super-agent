import base64
import shutil

from test_collaboration import code_source  # noqa: F401
from test_core_runs import assistant
from test_delegation_recovery import member
from test_groups import key
from test_project_collaboration import config, post, run_worker, setup
from test_project_sharing import actors  # noqa: F401
from test_service import running


async def test_return_proofs_suggestions_and_revoke(tmp_path, code_source, monkeypatch, actors):  # noqa: F811
    (code_source / "role.md").write_text("role")
    cfg = config(tmp_path)
    async with running(cfg) as (_, c):
        h = await assistant(c)
        aid = await member(c)
        url, baseline = await setup(c, code_source)
        wid, grant, root = await run_worker(c, h, url, aid, baseline, monkeypatch)
        base = url + "/workers/" + wid
        patch = (await c.get(base + "/patch")).json()
        review = {
            "action": "return",
            "patch": patch["digest"],
            "reason": "补充草丛遮挡对照日志",
            "version": patch["version"],
            "suggest": True,
        }
        sent = await post(c, base + "/review", **review)
        previous = sent["delivery"]
        first = (await c.get(url + "/deliveries/" + previous)).raise_for_status().json()
        assert not first["tested"] and first["report_data"]["limitations"] == "未实测"
        proofs = []
        version = sent["version"]
        for value in (b"baseline", b"regression"):
            data = {
                "name": "output.log",
                "kind": "test",
                "coverage": "automated",
                "environment": "fixture",
                "content": base64.b64encode(value).decode(),
                "version": version,
            }
            item = await post(c, base + "/evidence", **data)
            version = item["worker_version"]
            proofs.append(item["id"])
        second = await post(c, base + "/review", **dict(review, version=version, action="accept"))
        assert sent["suggestion"] == second["suggestion"]
        target = url + "/deliveries/" + second["delivery"]
        accepted = (await c.get(target)).raise_for_status().json()
        assert accepted["tested"] and accepted["previous"] == previous and accepted["root"] == root
        assert accepted["proofs"][0]["sha256"] != accepted["proofs"][1]["sha256"]
        acl = await post(
            c,
            url + "/access",
            role="observer",
            subject=actors("reader"),
            resources=[second["delivery"]],
            history=True,
        )
        reader = {"test-user": "reader"}
        assert (await c.get(url + "/deliveries/" + previous, headers=reader)).status_code in {
            403,
            409,
        }
        for i, proof in enumerate(proofs):
            link = target + "/evidence/" + proof
            res = await c.get(link, headers=reader)
            assert "no-store" in res.headers["Cache-Control"]
            assert res.content == (b"baseline", b"regression")[i]
        await post(c, url + "/access/" + acl["id"] + "/revoke", version=1)
        assert (await c.get(link, headers=reader)).status_code == 403
        path = (
            cfg.data_dir
            / "project-evidence"
            / url.split("/")[-1]
            / wid
            / accepted["proofs"][1]["sha256"]
        )
        path.write_text("broken")
        assert (await c.get(link)).status_code == 409
        note = url + "/knowledge/" + sent["suggestion"]
        await post(c, note, version=1, action="approve")
        notes = (await c.get(url + "/shared")).json()["knowledge"]
        assert len(notes) == 1 and notes[0]["active"] and notes[0]["role"] == aid
        await post(c, note, version=2, action="revoke")
        await post(c, url + "/grants/" + grant["id"] + "/revoke", version=2)
        assert (await c.get(target)).status_code == 409


async def test_project_boundary_and_two_workers(tmp_path, code_source, monkeypatch):  # noqa: F811
    (code_source / "role.md").write_text("role")
    other = shutil.copytree(code_source, tmp_path / "copy")
    cfg = config(tmp_path)
    async with running(cfg) as (_, c):
        h = await assistant(c)
        aid = await member(c)
        url, baseline = await setup(c, code_source)
        alternate, second = await setup(c, other)
        assert second != baseline
        bad = {
            "request_id": key(),
            "agent_id": aid,
            "baseline": baseline,
            "mode": "read",
            "paths": ["README.md"],
            "goal": "read",
        }
        assert (await c.post(alternate + "/grants", json=bad)).status_code == 404
        assert (
            await c.post(url + "/grants", json=dict(bad, paths=["../copy/README.md"]))
        ).status_code == 403
        workers = []
        for person in (aid, await member(c, "Second")):
            wid, _, _ = await run_worker(c, h, url, person, baseline, monkeypatch)
            worker = url + "/workers/" + wid
            assert (await c.get(alternate + "/workers/" + wid + "/patch")).status_code == 404
            patch = (await c.get(worker + "/patch")).json()
            review = await post(
                c,
                worker + "/review",
                version=patch["version"],
                action="accept",
                patch=patch["digest"],
                reason="approved",
            )
            workers.append(
                (
                    worker,
                    {
                        "version": review["version"],
                        "patch": patch["digest"],
                        "paths": ["README.md"],
                    },
                )
            )
        await post(c, workers[0][0] + "/handoff", **workers[0][1])
        assert (
            await c.post(workers[1][0] + "/handoff", json=dict(workers[1][1], request_id=key()))
        ).status_code == 409
        assert (code_source / "README.md").read_text() == "private change"
        moved = code_source.rename(tmp_path / "moved")
        assert (await c.get(workers[1][0] + "/patch")).status_code in {404, 409}
        moved.rename(code_source)
        (
            await c.patch("/projects/" + url.split("/")[-1], json={"archived": True})
        ).raise_for_status()
        assert (await c.get(workers[0][0] + "/patch")).status_code == 404
        assert (await c.get(alternate + "/workers")).json() == []
