import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

import pytest
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatResponse, ChatUsage, FinishedReason
from test_service import create, running

from super_agent.run_files import PPT, REPORT, report_result
from super_agent.settings import Settings


async def wait(client, rid, expected, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = (await client.get("/runs/" + rid)).raise_for_status().json()
        if row["state"] in expected:
            return row
        if row["state"] in {"failed", "canceled", "waiting_reconciliation"}:
            pytest.fail(str(row))
        await asyncio.sleep(0.15)
    pytest.fail(str(row))


async def assistant(client, **parameters):
    """The built-in assistant's first session, set to the offline model."""
    home = (await client.post("/assistant")).raise_for_status().json()
    cid = (
        await client.post("/credential/", json={"data": {"type": "harness_demo", "name": "Offline"}})
    ).raise_for_status().json()["credential_id"]
    (
        await client.patch(
            "/sessions/" + home["session_id"],
            params={"agent_id": home["agent_id"]},
            json={
                "chat_model_config": {
                    "credential_id": cid,
                    "model": "demo",
                    "type": "harness_demo_model",
                    "parameters": parameters,
                }
            },
        )
    ).raise_for_status()
    return home


async def send(client, home, key, text, **parts):
    return (
        await client.post(
            "/assistant/messages",
            json={"session_id": home["session_id"], "request_id": key, "text": text, **parts},
        )
    ).raise_for_status().json()


async def details(client, rid):
    return [e["detail"] for e in (await client.get(f"/runs/{rid}/events")).json()]


def system_prompt(messages):
    return "\n".join(
        b.text for m in messages if m.role == "system" for b in m.get_content_blocks("text")
    )


def receipts(messages):
    """Every tool receipt the conversation holds so far."""
    return [b for m in messages for b in m.get_content_blocks("tool_result")]


def offered(kwargs):
    """The tool schemas a hosted model's adapter would actually send."""
    only = getattr(kwargs.get("tool_choice"), "tools", None)
    return [
        tool.get("function", {})
        for tool in kwargs.get("tools") or []
        if not only or tool.get("function", {}).get("name") in only
    ]


def invoke(tool, **arguments):
    return ToolCallBlock(
        id=uuid.uuid4().hex, name=tool, input=json.dumps(arguments, ensure_ascii=False)
    )


def answer(*blocks):
    return ChatResponse(
        content=list(blocks), is_last=True, usage=ChatUsage(input_tokens=4, output_tokens=1, time=0)
    )


async def test_single_submit_crosses_budget(tmp_path):
    async with running(Settings(data_dir=tmp_path, token_budget=1)) as (_, client):
        cid = (
            await client.post(
                "/credential/", json={"data": {"type": "harness_demo", "name": "Offline"}}
            )
        ).json()["credential_id"]
        body = {
            "goal": "验证一次提交",
            "request_id": "once",
            "chat_model_config": {
                "credential_id": cid,
                "model": "demo",
                "type": "harness_demo_model",
                "parameters": {},
            },
        }
        a, b = await asyncio.gather(*(client.post("/runs", json=body) for _ in range(2)))
        assert a.raise_for_status().json()["id"] == b.raise_for_status().json()["id"]
        rid = a.json()["id"]
        assert (await client.post("/runs", json={**body, "goal": "other"})).status_code == 409
        run = await wait(client, rid, {"succeeded"})
        # Past its budget a reply may still submit its conclusion, so one submit delivers in the
        # same round instead of being cut off and re-dispatched.
        assert run["round"] == 1
        assert run["result"]["evidence"][0]["quote"] == body["goal"]
        events = (await client.get(f"/runs/{rid}/events")).json()
        assert [e["state"] for e in events].count("succeeded") == 1
        assert [e["seq"] for e in events] == list(range(1, run["version"] + 1))
        assert "已达到预算上限，本轮只能提交结论" in [e["detail"] for e in events]


async def test_reopen_missing_model_and_cancel(tmp_path):
    cfg = Settings(data_dir=tmp_path)
    async with running(cfg) as (_, client):
        row = (
            (await client.post("/runs", json={"request_id": "same", "goal": "分析"}))
            .raise_for_status()
            .json()
        )
        rid = row["id"]
        await wait(client, rid, {"waiting_user"})
    async with running(cfg) as (_, client):
        row = (await client.get("/runs/" + rid)).json()
        cmd = {"request_id": "stop", "version": row["version"]}
        (await client.post(f"/runs/{rid}/cancel", json=cmd)).raise_for_status()
        await wait(client, rid, {"canceled"})
        assert (await client.post(f"/runs/{rid}/cancel", json=cmd)).is_success


@pytest.fixture
def report_skill(tmp_path):
    root = tmp_path / "trusted"
    (root / "scripts").mkdir(parents=True)
    (root / "SKILL.md").write_text(
        "---\nname: research-landscape-report\ndescription: offline fixture\n---\nVerify files."
    )
    (root / "scripts/run_report.py").write_text("""import argparse,hashlib,json,time
from pathlib import Path
p=argparse.ArgumentParser()
for k in ['source','domain','output-dir']: p.add_argument('--'+k)
for k in ['check','remote-consent']: p.add_argument('--'+k,action='store_true')
a=p.parse_args()
if a.check:
 print(json.dumps({'status':'ready','rows':3}));raise SystemExit
out=Path(a.output_dir);out.mkdir()
(out/'status.json').write_text(json.dumps({'phase':'engine','status':'running','run_id':'fixture'}))
time.sleep(1)
report=out/'report';report.mkdir();txt=b'reproducible evidence'
(report/'summary.md').write_bytes(txt)
digest=hashlib.sha256(txt).hexdigest()
e=dict(files={},entries=[{'id':'CH01','title':'测试章节','locator':'完整文件','path':'summary.md','sha256':digest}],report='summary.md',report_sha256=digest,
 run_id='fixture',schema_version=2,source_sha256=hashlib.sha256(Path(a.source).read_bytes()).hexdigest(),
 analysis_corpus_sha256='b'*64,coverage={'n_analyzed':3},limitations=[],validation={},reading_formats={})
e['validation']={'structure':'passed','metrics':'passed','interpretation':'human_review_required'}
(report/'09_maturity').mkdir()
for title, extra in [('筛选后语料',{'n_analyzed':3}),('簇属性总表',{'wp0':{'n':3}}),('四层战略坐标',{'n':3}),('关键词成熟度定位',{'corpus_papers':3}),('被引前5事实',{'n_papers':3})]:
 path='09_maturity/'+title+'-v1.json'
 (report/path).write_text(json.dumps({'analysis_corpus_sha256':'b'*64,**extra}))
 e['files'][path]=hashlib.sha256((report/path).read_bytes()).hexdigest()
(report/'evidence.json').write_text(json.dumps(e))
(out/'status.json').write_text(json.dumps({'phase':'published','status':'completed_with_warnings','warnings':['Word missing'],'run_id':'fixture'}))
""")
    return root


async def test_job_recovery_and_verified_download(tmp_path, report_skill, monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "offline-fixture")
    ppt = tmp_path / "ppt"
    (ppt / "scripts").mkdir(parents=True)
    (ppt / "SKILL.md").write_text("PPT offline fixture")
    (ppt / "scripts/make_ppt.py").write_text("raise SystemExit(7)")
    cfg = Settings(
        data_dir=tmp_path / "data",
        report_skill_dir=report_skill,
        report_python=sys.executable,
        ppt_skill_dir=ppt,
        ppt_python=sys.executable,
    )
    async with running(cfg) as (_, client):
        asset = (
            await client.post("/run-inputs", files={"file": ("rows.csv", b"sample\nA")})
        ).json()["asset"]
        body = {
            "goal": "报告",
            "request_id": "report",
            "skill_refs": [REPORT],
            "filename": "rows.csv",
            "asset": asset,
            "domain": "sleep",
        }
        row = (await client.post("/runs", json=body)).raise_for_status().json()
        rid = row["id"]
        wait_user = await wait(client, rid, {"waiting_user"})
        (
            await client.post(
                f"/runs/{rid}/input",
                json={
                    "request_id": "agree",
                    "version": wait_user["version"],
                    "remote_consent": True,
                },
            )
        ).raise_for_status()
        marker = cfg.data_dir / "core-runs" / "jobs" / rid / "execute" / "started.json"
        for _ in range(80):
            if marker.exists():
                break
            await asyncio.sleep(0.1)
        assert marker.is_file()
    async with running(cfg) as (_, client):
        done = await wait(client, rid, {"succeeded"})
        assert done["result"]["quality"] == "with_warnings"
        url = f"/runs/{rid}/files"
        assert (
            await client.get(url, params={"path": "summary.md"})
        ).content == b"reproducible evidence"
        assert (await client.get(url, params={"path": "../process.log"})).status_code == 404
        with pytest.raises(ValueError, match="必交格式"):
            report_result(marker.parent, ["docx"])
        bundle = await client.get(f"/runs/{rid}/archive")
        assert bundle.content.startswith(b"PK")
        child = (
            (
                await client.post(
                    "/runs",
                    json={
                        "goal": "全文制作 PPT",
                        "request_id": "ppt",
                        "skill_refs": [PPT],
                        "report_parent": rid,
                        "ppt_mode": "full_text",
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        await wait(client, child["id"], {"failed"})
        assert (await client.get(f"/runs/{rid}")).json()["state"] == "succeeded"
        (marker.parent / "output" / "report" / "summary.md").write_text("corrupt")
        assert (await client.get(url, params={"path": "summary.md"})).status_code == 409


def test_replica_process_crashes_with_postgres_redis(tmp_path, report_skill):
    """Run isolated real database, bus and API processes when the binaries are available."""
    import os
    import shutil
    import socket
    import subprocess
    from contextlib import ExitStack

    import httpx

    pg = shutil.which("pg_ctl")
    redis = shutil.which("redis-server")
    if not pg or not redis:
        pytest.skip("requires local pg_ctl, initdb and redis-server binaries")

    def port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    pgport, busport = port(), port()
    pgdata = tmp_path / "pg"
    dbin = str(Path(pg).parent / "initdb")
    with ExitStack() as stack:
        log = stack.enter_context((tmp_path / "process.log").open("w"))

        def execute(cmd):
            subprocess.run(cmd, check=True, stdout=log, stderr=log)

        execute(
            [dbin, "-D", str(pgdata), "-U", "harness", "-A", "trust", "--locale=C", "-E", "UTF8"]
        )
        execute(
            [
                pg,
                "-D",
                str(pgdata),
                "-l",
                str(tmp_path / "pg.log"),
                "-o",
                f"-h 127.0.0.1 -p {pgport} -c unix_socket_directories=",
                "-w",
                "start",
            ]
        )
        stack.callback(execute, [pg, "-D", str(pgdata), "-m", "fast", "-w", "stop"])

        def launch(cmd, env=None):
            proc = subprocess.Popen(cmd, cwd=tmp_path, stdout=log, stderr=log, env=env)

            def stop():
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=10)

            stack.callback(stop)
            return proc

        launch(
            [
                redis,
                "--bind",
                "127.0.0.1",
                "--port",
                str(busport),
                "--save",
                "",
                "--appendonly",
                "no",
            ]
        )
        data = tmp_path / "data"
        env = {k: v for k, v in os.environ.items() if not k.startswith("HARNESS_")}
        env.update(
            HARNESS_DATA_DIR=str(data),
            HARNESS_DATABASE_URL=f"postgresql+asyncpg://harness@127.0.0.1:{pgport}/postgres",
            HARNESS_REDIS_URL=f"redis://127.0.0.1:{busport}/0",
            HARNESS_REPORT_SKILL_DIR=str(report_skill),
            HARNESS_REPORT_PYTHON=sys.executable,
            SILICONFLOW_API_KEY="offline-fixture",
        )

        def server():
            address = port()
            proc = launch(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "super_agent.demo:build_demo_app",
                    "--factory",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(address),
                ],
                env,
            )
            api = stack.enter_context(
                httpx.Client(base_url=f"http://127.0.0.1:{address}", trust_env=False)
            )
            for _ in range(250):
                assert proc.poll() is None, (tmp_path / "process.log").read_text()[-2500:]
                try:
                    if api.get("/readyz").is_success:
                        return proc, api
                except httpx.TransportError:
                    pass
                time.sleep(0.1)
            pytest.fail("API readiness timeout")

        first, a = server()
        second, b = server()
        digest = (
            a.post("/run-inputs", files={"file": ("sample.csv", b"offline")})
            .raise_for_status()
            .json()["asset"]
        )
        req = {
            "request_id": "hard-crash",
            "goal": "报告",
            "skill_refs": [REPORT],
            "asset": digest,
            "domain": "测试",
            "filename": "sample.csv",
            "remote_consent": True,
        }
        rid = a.post("/runs", json=req).raise_for_status().json()["id"]
        assert b.post("/runs", json=req).raise_for_status().json()["id"] == rid
        job = data / "core-runs" / "jobs" / rid / "execute"
        for _ in range(180):
            if (job / "started.json").is_file():
                break
            time.sleep(0.1)
        assert (job / "started.json").is_file(), b.get("/runs/" + rid).text
        first.kill()
        second.kill()
        first.wait(timeout=10)
        second.wait(timeout=10)
        for _ in range(180):
            if (job / "exit.json").exists():
                break
            time.sleep(0.1)
        assert (job / "exit.json").is_file()
        _, recovered = server()
        for _ in range(140):
            if recovered.get("/runs/" + rid).json()["state"] == "succeeded":
                break
            time.sleep(0.1)
        history = recovered.get(f"/runs/{rid}/events").raise_for_status().json()
        assert [e["state"] for e in history].count("succeeded") == 1, history
        assert recovered.get(f"/runs/{rid}/archive").raise_for_status().content.startswith(b"PK")


async def test_pinned_markdown_skill_and_material(tmp_path):
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        cid = (
            (
                await client.post(
                    "/credential/", json={"data": {"type": "harness_demo", "name": "test"}}
                )
            )
            .raise_for_status()
            .json()["credential_id"]
        )
        text = "首轮预算耗尽。\n后台阶段仍在运行。\n一次网络错误。"
        asset = (
            await client.post("/run-inputs", files={"file": ("evidence.txt", text.encode())})
        ).json()["asset"]
        body = {
            "request_id": "with-skill",
            "goal": "分析材料中的三个事件",
            "asset": asset,
            "skill_refs": ["evidence-analysis"],
            "chat_model_config": {
                "credential_id": cid,
                "type": "harness_demo",
                "model": "demo",
                "parameters": {},
            },
        }
        row = (await client.post("/runs", json=body)).raise_for_status().json()
        done = await wait(client, row["id"], {"succeeded"}, timeout=35)
        assert [
            item["quote"] for item in done["result"]["evidence"] if item["source"] == "input"
        ] == text.splitlines()
        assert len(done["plan"]) == len(done["result"]["checks"]) == 3
        version = done["skill_versions"]["evidence-analysis"]
        assert (app.state.core_runs.files / "snapshots" / version / "SKILL.md").is_file()


async def test_budget_extension_and_owner_boundary(tmp_path, monkeypatch):
    import json
    import uuid

    from agentscope.message import TextBlock, ToolCallBlock
    from agentscope.model import ChatResponse, ChatUsage

    from super_agent.demo_model import DemoModel
    from super_agent.identity import Identity, Principal, owner_id

    prompts = []

    async def model(self, model_name, messages, **kwargs):
        prompts.append(system_prompt(messages))
        # The first reply ends before submitting anything; only the resumed reply delivers.
        block = (
            ToolCallBlock(
                id=uuid.uuid4().hex,
                name="submit_conclusion",
                input=json.dumps(
                    {
                        "conclusion": "低预算下完成",
                        "evidence": [{"source": "goal", "quote": "低预算"}],
                        "limitations": "",
                    }
                ),
            )
            if "续跑说明" in prompts[-1]
            else TextBlock(text="材料还没读完。")
        )
        return ChatResponse(content=[block], is_last=True, usage=ChatUsage(input_tokens=4, output_tokens=1, time=0))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    cfg = Settings(data_dir=tmp_path, run_max_replies=1)
    async with running(cfg) as (_, client):
        cid = (
            await client.post(
                "/credential/", json={"data": {"type": "harness_demo", "name": "offline"}}
            )
        ).json()["credential_id"]
        row = (
            (
                await client.post(
                    "/runs",
                    json={
                        "request_id": "extend",
                        "goal": "低预算",
                        "chat_model_config": {
                            "credential_id": cid,
                            "type": "harness_demo",
                            "model": "demo",
                            "parameters": {},
                        },
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        rid = row["id"]
        blocked = await wait(client, rid, {"waiting_user"})
        cmd = {"request_id": "more", "version": blocked["version"]}
        assert blocked["reason"] == "budget"

        async def identity(self, request):
            return Principal(
                owner_id("local", "development", request.headers.get("x-test", "operator")), True
            )

        monkeypatch.setattr(Identity, "authenticate", identity)
        for method, path in [
            ("GET", ""),
            ("GET", "/events"),
            ("GET", "/archive"),
            ("GET", "/files?path=summary.md"),
            ("POST", "/extend"),
            ("POST", "/cancel"),
        ]:
            r = await client.request(
                method,
                f"/runs/{rid}" + path,
                headers={"x-test": "other"},
                **({"json": cmd} if method == "POST" else {}),
            )
            assert r.status_code == 404
        assert (await client.post(f"/runs/{rid}/extend", json=cmd)).is_success
        assert (await client.post(f"/runs/{rid}/extend", json=cmd)).is_success
        extended = await wait(client, rid, {"succeeded"})
        assert extended["round"] == 2
        # The resumed reply was told why it was woken and what the run still owed.
        assert "现已追加预算" in prompts[-1] and "submit_conclusion" in prompts[-1]


async def test_report_in_standard_conversation(tmp_path, report_skill, monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "offline-fixture")
    cfg = Settings(
        data_dir=tmp_path / "data", report_skill_dir=report_skill, report_python=sys.executable
    )
    async with running(cfg) as (_, client):
        homes = await asyncio.gather(client.post("/assistant"), client.post("/assistant"))
        home = homes[0].raise_for_status().json()
        assert homes[1].json() == home
        sid = home["session_id"]

        async def send(key, text, **parts):
            return (
                (
                    await client.post(
                        "/assistant/messages",
                        json={"request_id": key, "session_id": sid, "text": text, **parts},
                    )
                )
                .raise_for_status()
                .json()
            )

        row = await send("initial", "按 research-landscape-report 生成科研报告")
        rid = row["id"]
        assert (await wait(client, rid, {"waiting_user"}))["reason"] == "file"
        asset = (
            (await client.post("/run-inputs", files={"file": ("sample.csv", b"test")}))
            .raise_for_status()
            .json()
        )
        await send("file", "", attachments=[asset], reply_to=rid)
        assert (await wait(client, rid, {"waiting_user"}))["reason"] == "domain"
        await send("field", "人工智能", reply_to=rid)
        assert (await wait(client, rid, {"waiting_user"}))["reason"] == "consent"
        updated = await send("format", "Word也要", reply_to=rid)
        duplicate = await send("format", "Word也要", reply_to=rid)
        assert sum(item["text"] == "Word也要" for item in duplicate["dialogue"]) == 1
        (
            await client.post(
                f"/runs/{rid}/input",
                json={
                    "request_id": "approve",
                    "version": updated["version"],
                    "remote_consent": True,
                },
            )
        ).raise_for_status()
        result = await wait(client, rid, {"failed"})
        assert "必交格式" in result["detail"] and result["result"] is None
        assert (await send("initial", "按 research-landscape-report 生成科研报告"))["id"] == rid
        assert len((await client.get("/runs", params={"session_id": sid})).json()) == 1


async def test_chat_answer_and_automatic_report_selection(tmp_path, report_skill):
    cfg = Settings(
        data_dir=tmp_path / "data", report_skill_dir=report_skill, report_python=sys.executable
    )
    async with running(cfg) as (_, client):
        home = (await client.post("/assistant")).raise_for_status().json()
        sid = home["session_id"]
        specialist = await create(client)
        foreign = await client.post(
            "/assistant/messages",
            json={
                "session_id": specialist["session_id"],
                "text": "你好",
                "request_id": "wrong-agent",
            },
        )
        assert foreign.status_code == 404
        cid = (
            await client.post(
                "/credential/", json={"data": {"type": "harness_demo", "name": "Offline"}}
            )
        ).json()["credential_id"]
        model = {"credential_id": cid, "model": "demo", "type": "harness_demo", "parameters": {}}
        (
            await client.patch(
                "/sessions/" + sid,
                params={"agent_id": home["agent_id"]},
                json={"chat_model_config": model},
            )
        ).raise_for_status()

        async def send(key, text):
            return (
                (
                    await client.post(
                        "/assistant/messages",
                        json={"session_id": sid, "text": text, "request_id": key},
                    )
                )
                .raise_for_status()
                .json()
            )

        greeting = await send("hello", "你好")
        done = await wait(client, greeting["id"], {"succeeded"})
        assert done["result"]["kind"] == "answer" and done["round"] == 1
        report = await send("report", "生成科研态势报告")
        pending = await wait(client, report["id"], {"waiting_user"})
        assert pending["reason"] == "file" and REPORT in pending["skill_versions"]
        assert (await send("report", "生成科研态势报告"))["id"] == report["id"]


async def test_chat_skill_uses_native_tool_approval_and_receipt(tmp_path, monkeypatch):
    """A skill must be able to call ordinary tools, resume approval and verify actual output."""
    import json
    import uuid

    from agentscope.message import TextBlock, ToolCallBlock
    from agentscope.model import ChatResponse, ChatUsage
    from test_service import status

    from super_agent.demo_model import DemoModel
    from super_agent.identity import owner_id

    original = DemoModel._call_api
    seen = set()

    async def model(self, model_name, messages, **kwargs):
        names = {t["function"]["name"] for t in kwargs.get("tools") or []}
        if "submit_conclusion" not in names:
            return await original(self, model_name, messages, **kwargs)
        seen.update(names)
        results = {b.name: b for m in messages for b in m.get_content_blocks("tool_result")}
        rule = {"source": "skill/reporting/SKILL.md", "quote": "等待用户确认"}
        if "plan_delivery" not in results:
            name, payload = "plan_delivery", {"rules": [rule]}
        elif "publish_report" not in results:
            name, payload = "publish_report", {"text": "# 示例报告\n\n来源已核对。"}
        elif "submit_conclusion" not in results:
            output = results["publish_report"].output
            text = output if isinstance(output, str) else "\n".join(b.text for b in output)
            source = text.split("本次工具回执来源：")[1].strip()
            receipt = json.loads(text.split("本次工具回执来源：")[0].strip())
            name, payload = (
                "submit_conclusion",
                {
                    "conclusion": "报告已发布",
                    "limitations": "",
                    "evidence": [rule, {"source": source, "quote": receipt["sha256"]}],
                    "checks": [{"rule": 1, "finding": "文件已核验", "evidence_index": 2}],
                },
            )
        else:
            name, payload = None, {}
        block = (
            ToolCallBlock(id=uuid.uuid4().hex, name=name, input=json.dumps(payload))
            if name
            else TextBlock(text="完成")
        )
        return ChatResponse(
            content=[block], is_last=True, usage=ChatUsage(input_tokens=3, output_tokens=2, time=0)
        )

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        ids = (await client.post("/assistant")).raise_for_status().json()
        credential = (
            (
                await client.post(
                    "/credential/", json={"data": {"type": "harness_demo", "name": "Offline"}}
                )
            )
            .raise_for_status()
            .json()
        )
        await client.patch(
            "/sessions/" + ids["session_id"],
            params={"agent_id": ids["agent_id"]},
            json={
                "chat_model_config": {
                    "credential_id": credential["credential_id"],
                    "model": "demo",
                    "type": "harness_demo",
                    "parameters": {},
                }
            },
        )
        row = (
            (
                await client.post(
                    "/assistant/messages",
                    json={
                        "session_id": ids["session_id"],
                        "request_id": "publish",
                        "text": "使用 reporting 发布报告",
                        "client_builtin_tools": ["AskUser"],
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        await status(client, ids, "awaiting_permission")
        owner = owner_id("local", "development", "operator")
        record = await app.state.storage.get_session(owner, ids["agent_id"], ids["session_id"])
        pending = next(
            b
            for m in record.state.context
            for b in m.get_content_blocks("tool_call")
            if b.state == "asking"
        )
        assert pending.name == "publish_report"
        (
            await client.post(
                "/chat/",
                json={
                    **ids,
                    "input": {
                        "type": "USER_CONFIRM_RESULT",
                        "reply_id": record.state.reply_id,
                        "confirm_results": [
                            {"confirmed": True, "tool_call": pending.model_dump(mode="json")}
                        ],
                    },
                },
            )
        ).raise_for_status()
        done = await wait(client, row["id"], {"succeeded"})
        assert {"AskUser", "weather_forecast", "publish_report"} <= seen
        assert done["result"]["evidence"][1]["source"].startswith("observation/")
        (path,) = done["result"]["delivery"]
        assert (
            (await client.get("/runs/" + row["id"] + "/files", params={"path": path}))
            .raise_for_status()
            .content.decode()
            .startswith("# 示例报告")
        )


async def test_assistant_inherits_native_toolset_and_multimodal_turns(tmp_path, monkeypatch):
    import base64
    import uuid

    from agentscope.message import Base64Source, DataBlock, TextBlock, ToolCallBlock
    from agentscope.model import ChatResponse, ChatUsage
    from test_service import status

    from super_agent.demo_model import DemoModel
    from super_agent.identity import owner_id

    original_list = DemoModel.list_models

    def media_models(cls, custom_yaml_dir=None):
        return [
            c.model_copy(
                update={
                    "input_types": ["text/plain", "image/png"],
                    "output_types": ["text/plain", "image/png"],
                }
            )
            for c in original_list(custom_yaml_dir)
        ]

    monkeypatch.setattr(DemoModel, "list_models", classmethod(media_models))
    toolsets = {}
    received = []
    original = DemoModel._call_api
    # One transparent PNG; the fixture verifies transport, independent of model vision quality.
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+cWZkAAAAASUVORK5CYII="

    async def respond(self, model_name, messages, **kwargs):
        tools = {item["function"]["name"] for item in kwargs.get("tools") or []}
        if "generate_structured_output" in tools:
            return await original(self, model_name, messages, **kwargs)
        users = [message for message in messages if message.role == "user"]
        media = [b for m in users for b in m.get_content_blocks("data")]
        # The run tools, among them submit_conclusion, are what set the assistant apart.
        if "submit_conclusion" not in tools:
            toolsets["standard"] = tools
            block = TextBlock(text="普通回复")
        elif len(media) == 2:
            received[:] = [(b.name, b.source.media_type, b.source.data) for b in media]
            block = DataBlock(
                name="result.png", source=Base64Source(media_type="image/png", data=png)
            )
        elif any(m.get_content_blocks("tool_result") for m in messages):
            block = TextBlock(text="等待第二张图片")
        else:
            toolsets["assistant"] = tools
            block = ToolCallBlock(
                id=uuid.uuid4().hex, name="request_details", input='{"question":"请补充第二张图片"}'
            )
        return ChatResponse(
            content=[block], is_last=True, usage=ChatUsage(input_tokens=4, output_tokens=1, time=0)
        )

    monkeypatch.setattr(DemoModel, "_call_api", respond)

    async with running(Settings(data_dir=tmp_path)) as (app, client):
        ordinary = await create(client)
        home = (await client.post("/assistant")).raise_for_status().json()
        owner = owner_id("local", "development", "operator")
        template = await app.state.storage.get_session(
            owner, ordinary["agent_id"], ordinary["session_id"]
        )
        (
            await client.patch(
                "/sessions/" + home["session_id"],
                params={"agent_id": home["agent_id"]},
                json={
                    "chat_model_config": template.config.chat_model_config.model_dump(mode="json")
                },
            )
        ).raise_for_status()
        client_tools = {"client_builtin_tools": ["AskUser"]}
        (
            await client.post(
                "/chat/",
                json={
                    **ordinary,
                    **client_tools,
                    "input": {
                        "role": "user",
                        "name": "user",
                        "content": [{"type": "text", "text": "测试"}],
                    },
                },
            )
        ).raise_for_status()
        for _ in range(200):
            if "standard" in toolsets:
                break
            await asyncio.sleep(0.05)
        upload = (
            (
                await client.post(
                    "/run-inputs", files={"file": ("a.png", base64.b64decode(png), "image/png")}
                )
            )
            .raise_for_status()
            .json()
        )

        def attachment(name):
            return {"asset": upload["asset"], "filename": name, "model_media_type": "image/png"}

        body = {
            "session_id": home["session_id"],
            **client_tools,
            "text": "检查这两张图片",
            "attachments": [attachment("first.png")],
            "request_id": "media1",
        }
        row = (await client.post("/assistant/messages", json=body)).raise_for_status().json()
        await wait(client, row["id"], {"waiting_user"})
        await status(client, home, "idle")
        (
            await client.post(
                "/assistant/messages",
                json={
                    **body,
                    "text": "补充第二张",
                    "attachments": [attachment("second.png")],
                    "reply_to": row["id"],
                    "request_id": "media2",
                },
            )
        ).raise_for_status()
        done = await wait(client, row["id"], {"succeeded"})
        assert toolsets["standard"] <= toolsets["assistant"]
        assert "AskUser" in toolsets["standard"] and "weather_forecast" in toolsets["assistant"]
        assert received == [(name, "image/png", png) for name in ("first.png", "second.png")]
        reply = await app.state.storage.get_message(
            owner, home["session_id"], done["message_ids"][-1]
        )
        assert reply.get_content_blocks("data")[0].source.data == png
        assert done["round"] == 2


async def test_assistant_standard_session_when_durable_admission_disabled(tmp_path):
    async with running(Settings(data_dir=tmp_path, core_runs=False)) as (_, client):
        home = (await client.post("/assistant")).raise_for_status().json()
        sessions = (
            (await client.get("/sessions/", params={"agent_id": home["agent_id"]}))
            .raise_for_status()
            .json()
        )
        assert home["session_id"] in [v["session"]["id"] for v in sessions["sessions"]]
        assert (
            await client.post(
                "/assistant/messages",
                json={"request_id": "paused", "session_id": home["session_id"], "text": "test"},
            )
        ).status_code == 503


async def test_retry_equipped_report_after_operator_registers_release(
    tmp_path, report_skill, monkeypatch
):
    import json
    import shutil

    from super_agent.identity import owner_id
    from super_agent.run_files import freeze

    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    updated = tmp_path / "release"
    shutil.copytree(report_skill, updated)
    with (updated / "scripts/run_report.py").open("a") as script:
        script.write("\n# compatible, reviewed release\n")
    cfg = Settings(
        data_dir=tmp_path / "data", report_skill_dir=report_skill, report_python=sys.executable
    )
    async with running(cfg) as (app, client):
        home = (await client.post("/assistant")).raise_for_status().json()
        aid, sid = home["agent_id"], home["session_id"]
        owner = owner_id("local", "development", "operator")
        session = await app.state.storage.get_session(owner, aid, sid)
        ws = await app.state.workspaces.get_workspace(owner, aid, sid, session.config.workspace_id)
        await ws.add_skill(str(updated), agent_id=aid)
        asset = (
            (await client.post("/run-inputs", files={"file": ("sleep.xlsx", b"fixture")}))
            .raise_for_status()
            .json()
        )
        row = (
            (
                await client.post(
                    "/assistant/messages",
                    json={
                        "session_id": sid,
                        "request_id": "sleep",
                        "text": '使用文档的输入数据 生成 睡眠领域的 科研态势分析报告\n\nSkill to use: "research-landscape-report"',
                        "attachments": [asset],
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        assert row["state"] == "failed" and "尚未登记" in row["detail"] and row["round"] == 0
        core = app.state.core_runs
        key = freeze(updated, tmp_path / "operator-snapshots")
        registry = core.files / "registered-versions"
        registry.mkdir()
        (registry / (REPORT + ".json")).write_text(json.dumps([key]))
        retry = (
            (
                await client.post(
                    "/runs/" + row["id"] + "/retry",
                    json={"request_id": "retry-sleep", "version": row["version"]},
                )
            )
            .raise_for_status()
            .json()
        )
        ready = await wait(client, retry["id"], {"waiting_user"})
        assert ready["reason"] == "consent" and ready["skill_versions"][REPORT] == key
        assert "SILICONFLOW_API_KEY" in ready["detail"]
        job = json.loads((core.folder(retry, "check") / "job.json").read_text())
        assert job["domain"] == "睡眠" and job["source_sha256"] == asset["asset"]


@pytest.mark.parametrize("consent_first", [False, True])
async def test_report_credential_in_conversation(
    tmp_path, report_skill, monkeypatch, consent_first
):
    import hashlib
    import uuid

    from cryptography.fernet import InvalidToken

    from super_agent.run_credentials import KEY_NAME, run_cipher

    monkeypatch.delenv(KEY_NAME, raising=False)
    value = "sk-" + uuid.uuid4().hex
    # Only a digest is present in the fixture. The script cannot pass without the supplied key.
    script = report_skill / "scripts/run_report.py"
    script.write_text(
        script.read_text().replace(
            "if a.check:",
            f"""
import os
if a.check:
 assert {KEY_NAME!r} not in os.environ
else:
 assert hashlib.sha256(os.environ[{KEY_NAME!r}].encode()).hexdigest() == {hashlib.sha256(value.encode()).hexdigest()!r}
if a.check:""",
        )
    )
    cfg = Settings(
        data_dir=tmp_path / "data", report_skill_dir=report_skill, report_python=sys.executable
    )
    async with running(cfg) as (app, client):
        home = (await client.post("/assistant")).raise_for_status().json()
        asset = (await client.post("/run-inputs", files={"file": ("sample.csv", b"test")})).json()
        sid = home["session_id"]
        initial = await client.post(
            "/assistant/messages",
            json={
                "session_id": sid,
                "request_id": "initial",
                "text": "按 research-landscape-report 生成报告，领域：睡眠",
                "attachments": [asset],
            },
        )
        rid = initial.raise_for_status().json()["id"]
        row = await wait(client, rid, {"waiting_user"})
        assert row["credential_input"]["name"] == KEY_NAME and row["reason"] == "consent"
        base = {"session_id": sid, "reply_to": rid}
        question = await client.post(
            "/assistant/messages", json={**base, "request_id": "ask", "text": "我怎么配置密钥？"}
        )
        row = question.raise_for_status().json()
        assert "密钥框" in row["dialogue"][-1]["text"]
        plain = await client.post(
            "/assistant/messages",
            json={**base, "request_id": "plain", "text": KEY_NAME + "=" + value},
        )
        assert plain.status_code == 422 and value not in plain.text
        approval = {**base, "request_id": "consent", "text": "同意本次远程处理及可能产生的费用。"}
        if consent_first:
            row = (
                (await client.post("/assistant/messages", json=approval)).raise_for_status().json()
            )
            for _ in range(50):
                if row["reason"] == "credential":
                    break
                await asyncio.sleep(0.1)
                row = (await client.get("/runs/" + rid)).json()
            assert row["reason"] == "credential"
        endpoint = f"/runs/{rid}/credential"
        invalid = await client.post(
            endpoint, json={"version": row["version"], "value": value + " invalid"}
        )
        assert invalid.status_code == 422 and value not in invalid.text
        response = (
            await client.post(endpoint, json={"version": row["version"], "value": value})
        ).raise_for_status()
        assert value not in response.text and response.json()["credential_input"] is None
        assert response.json()["reason"] == (None if consent_first else "consent")
        core = app.state.core_runs
        stored = await core.store.one(id=rid)
        assert value not in str(stored)
        envelope = stored["data"]["credential_envelope"]
        for other in ({"owner": "other"}, {"id": "other"}):
            with pytest.raises(InvalidToken):
                run_cipher(core.secret, {**stored, **other}).decrypt(envelope)
        assert not (
            await client.post(endpoint, json={"version": row["version"], "value": value})
        ).is_success
    async with running(cfg) as (app, client):
        if not consent_first:
            waiting = (await client.get("/runs/" + rid)).json()
            assert waiting["reason"] == "consent" and waiting["credential_input"] is None
            (await client.post("/assistant/messages", json=approval)).raise_for_status()
        result = await wait(client, rid, {"succeeded"})
        assert result["result"]["coverage"]["n_analyzed"] == 3
        assert "credential_envelope" not in (await app.state.core_runs.store.one(id=rid))["data"]
        assert value not in (await client.get(f"/runs/{rid}/events")).text
        assert value not in (await client.get("/runs", params={"session_id": sid})).text
        for path in (cfg.data_dir / "core-runs" / "jobs" / rid).rglob("*"):
            if path.is_file():
                assert value.encode() not in path.read_bytes()


async def test_budget_guard_discounts_cache_reads_and_keeps_the_completion_tool():
    """Usage is weighted like its price, and a spent budget never removes the way to finish a task."""
    from types import SimpleNamespace

    from agentscope.event import ModelCallEndEvent, ReplyStartEvent
    from agentscope.message import AssistantMsg, HintBlock
    from agentscope.tool import ToolChoice

    from super_agent.budget import CALLS, FORCED, BudgetGuard, weighted

    usage = ChatUsage(input_tokens=13_007, output_tokens=101, cache_input_tokens=12_000, time=0)
    assert weighted(usage, 0.2) == 3_508
    assert weighted(usage, 1) == 13_108  # the former raw accounting
    assert weighted(None, 0.2) == 0

    agent = SimpleNamespace(
        name="a",
        state=SimpleNamespace(
            reply_id="r1",
            context=[AssistantMsg(id="r1", name="a", content=[])],
            middle_context={},
        ),
    )
    forced, choices = [], []

    async def note_forced():
        forced.append(True)

    async def reply_events(**kwargs):
        yield ReplyStartEvent(session_id="s", reply_id="r1", name="a")
        yield ModelCallEndEvent(
            reply_id="r1", input_tokens=13_007, output_tokens=101, cache_input_tokens=12_000
        )

    async def reasoning(**kwargs):
        choices.append(kwargs["tool_choice"])
        yield "event"

    def hints():
        return [b for m in agent.state.context for b in m.content if isinstance(b, HintBlock)]

    guard = BudgetGuard(
        10_000, 0.2, 0.7, done_tools=["submit_conclusion"], task=True, on_forced=note_forced
    )
    async for _ in guard.on_reply(agent, {}, reply_events):
        pass
    assert agent.state.middle_context["BudgetGuard"] == {"r1": 3_508, CALLS: 1}

    # Below the soft threshold nothing changes for the model.
    async for _ in guard.on_reasoning(agent, {"tool_choice": ToolChoice(mode="auto")}, reasoning):
        pass
    assert choices[-1] == ToolChoice(mode="auto") and not hints()

    # Near the limit a hint is added once, and tools stay available.
    agent.state.middle_context["BudgetGuard"]["r1"] = 8_000
    for _ in range(2):
        async for _ in guard.on_reasoning(agent, {"tool_choice": ToolChoice(mode="auto")}, reasoning):
            pass
    assert choices[-1] == ToolChoice(mode="auto")
    assert len(hints()) == 1 and "约 70%" in hints()[0].hint

    # Past the limit only the completion tool is left, and the model is told once.
    agent.state.middle_context["BudgetGuard"]["r1"] = 10_000
    for _ in range(2):
        async for _ in guard.on_reasoning(agent, {"tool_choice": ToolChoice(mode="auto")}, reasoning):
            pass
    assert choices[-1] == ToolChoice(mode="auto", tools=["submit_conclusion"])
    assert forced == [True] and len(hints()) == 2
    assert "submit_conclusion" in hints()[-1].hint and "不要再输出正文" in hints()[-1].hint
    assert agent.state.middle_context["BudgetGuard"][FORCED] == "r1"

    # A reply with no completion tool is closed with text only.
    seen = []

    async def plain(**kwargs):
        seen.append(kwargs["tool_choice"])
        yield "event"

    agent.state.middle_context["BudgetGuard"]["r1"] = 5
    async for _ in BudgetGuard(1, 0.2, 0.7).on_reasoning(
        agent, {"tool_choice": ToolChoice(mode="auto")}, plain
    ):
        pass
    assert seen == [ToolChoice(mode="none")]

    # The next reply starts afresh: the earlier hints are retired with the message that carried them.
    agent.state.reply_id = "r2"

    async def next_reply(**kwargs):
        yield ReplyStartEvent(session_id="s", reply_id="r2", name="a")

    async for _ in guard.on_reply(agent, {}, next_reply):
        pass
    assert agent.state.context == [] and not hints()
    assert agent.state.middle_context["BudgetGuard"] == {"r2": 0, CALLS: 0}


async def test_plain_chat_ends_with_the_models_final_text(tmp_path, monkeypatch):
    """Ordinary conversation needs no completion tool: the model's final text is the delivery."""
    from super_agent.demo_model import DemoModel

    prompts = []

    async def model(self, model_name, messages, **kwargs):
        prompts.append(system_prompt(messages))
        if any(m.get_content_blocks("tool_result") for m in messages):
            return answer(TextBlock(text="## 结论\n\n委托只有一句话。"))
        # Narration that precedes a tool call is not the answer.
        return answer(TextBlock(text="先读一下委托。"), invoke("read_source", source="goal"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home = await assistant(client)
        row = await send(client, home, "plain", "帮我看看委托")
        done = await wait(client, row["id"], {"succeeded"})
        assert done["round"] == 1 and done["plan"] == []
        assert done["result"] == {
            "kind": "answer",
            "quality": "complete",
            "conclusion": "## 结论\n\n委托只有一句话。",
            "origin": "reply",
        }
        assert done["usage"]["model_calls"] == 2 and done["usage"]["tool_calls"] == 1
        # Ordinary conversation runs until it is delivered: there is no budget to show or pause on.
        assert done["policy"] == "autonomous" and done["limits"] == {"rounds": None, "tokens": None}
        assert "做完直接给出最终回答" in prompts[-1] and "需要验收交付" not in prompts[-1]
        # An empty session workspace is stated rather than left for the model to search for.
        assert "该目录目前没有项目文件" in prompts[-1]
        trail = await details(client, row["id"])
        assert "续跑" not in "".join(trail) and "回复已保存" in trail


async def test_length_limited_chat_returns_partial_content(tmp_path, monkeypatch):
    from super_agent.demo_model import DemoModel

    async def model(self, model_name, messages, **kwargs):
        return ChatResponse(
            content=[TextBlock(text="这是被截断的部分回答。")],
            is_last=True,
            finished_reason=FinishedReason.LENGTH,
            usage=ChatUsage(input_tokens=4, output_tokens=1, time=0),
        )

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home = await assistant(client)
        row = await send(client, home, "length", "生成回答")
        done = await wait(client, row["id"], {"succeeded"})
        assert done["result"] == {
            "kind": "answer",
            "quality": "partial",
            "conclusion": "这是被截断的部分回答。",
            "origin": "reply",
        }
        assert "模型输出达到长度上限" in done["detail"]


async def test_length_limited_tool_call_has_no_business_side_effect(tmp_path, monkeypatch):
    from sqlalchemy import select

    from super_agent.demo_model import DemoModel
    from super_agent.records import reports

    async def model(self, model_name, messages, **kwargs):
        return ChatResponse(
            content=[invoke("publish_report", text="不得发布")],
            is_last=True,
            finished_reason=FinishedReason.LENGTH,
            usage=ChatUsage(input_tokens=4, output_tokens=1, time=0),
        )

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        home = await assistant(client)
        row = await send(client, home, "length-tool", "使用 evidence-analysis 核对材料")
        stalled = await wait(client, row["id"], {"waiting_user"})
        assert stalled["reason"] == "stalled"
        async with app.state.engine.connect() as conn:
            assert not (await conn.execute(select(reports))).all()


async def test_selected_working_directory_reaches_the_prompt(tmp_path, monkeypatch):
    """The directory the user picked for the session is handed to the model."""
    from super_agent.demo_model import DemoModel

    prompts = []

    async def model(self, model_name, messages, **kwargs):
        prompts.append(system_prompt(messages))
        return answer(TextBlock(text="好的。"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    project = tmp_path / "project"
    project.mkdir()
    (project / "README.md").write_text("# project")
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home = await assistant(client)
        (
            await client.patch(
                "/sessions/" + home["session_id"],
                params={"agent_id": home["agent_id"]},
                json={"cwd": str(project)},
            )
        ).raise_for_status()
        row = await send(client, home, "bound", "看看项目")
        await wait(client, row["id"], {"succeeded"})
        assert f"用户为本次会话选定的目录是 {project}。" in prompts[-1]
        assert "该目录目前没有项目文件" not in prompts[-1]


async def test_tool_task_runs_in_one_reply_and_only_pauses_on_budget(tmp_path, monkeypatch):
    """Many steps no longer meet a per-reply wall; the task budget pauses a run and the resume says why."""
    from super_agent.demo_model import DemoModel
    from super_agent.identity import owner_id

    steps, prompts = 10, []
    workdir = ""
    wanted = [f"step {i}" for i in range(1, steps + 1)]

    async def model(self, model_name, messages, **kwargs):
        prompts.append(system_prompt(messages))
        done = receipts(messages)
        passed = [b for b in done if b.state == "success"]
        forced = list(getattr(kwargs.get("tool_choice"), "tools", None) or []) == ["submit_conclusion"]
        if forced:
            # An ordinary tool is refused past the budget; the model then reports where it stopped.
            if all(b.state == "success" for b in done):
                block = invoke("Bash", command="echo late")
            else:
                block = TextBlock(text=f"预算用完：已完成 {len(passed)} 步。")
        elif len(passed) < steps:
            block = invoke("Bash", command=f"echo {wanted[len(passed)]} >> steps.txt")
        elif len(passed) == steps:
            block = invoke("Read", file_path=workdir + "/steps.txt")
        else:
            block = TextBlock(text=f"全部完成，共 {steps} 步。")
        return ChatResponse(
            content=[block], is_last=True, usage=self._usage(offered(kwargs), messages, block)
        )

    monkeypatch.setattr(DemoModel, "_call_api", model)

    async def prepare(client):
        home = await assistant(client, usage="realistic")
        (
            await client.patch(
                "/sessions/" + home["session_id"],
                params={"agent_id": home["agent_id"]},
                json={"permission_mode": "bypass"},
            )
        ).raise_for_status()
        return home, (await client.get("/workspace/status", params=home)).raise_for_status().json()[
            "workdir"
        ]

    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home, workdir = await prepare(client)
        row = await send(client, home, "steps", "分十步记录步骤，然后读出来")
        done = await wait(client, row["id"], {"succeeded"})
        assert done["round"] == 1 and done["result"]["conclusion"] == "全部完成，共 10 步。"
        assert done["usage"]["model_calls"] == 12 and done["usage"]["tool_calls"] == 11
        # The one reply re-sent more than the former 32K per-reply budget and was still not cut off.
        assert done["usage"]["input_tokens"] > 32_000
        assert done["limits"] == {"rounds": None, "tokens": None}
        trail = await details(client, row["id"])
        assert not [d for d in trail if "预算" in d or "续跑" in d]
        assert (Path(workdir) / "steps.txt").read_text().splitlines() == wanted

    # About 5.5K weighted tokens per call here: one budget covers roughly seven calls, an extension
    # covers the rest.
    async with running(Settings(data_dir=tmp_path / "small", run_token_budget=40_000, run_auto_extensions=0)) as (app, client):
        home, workdir = await prepare(client)
        row = await send(client, home, "steps", "分十步记录步骤，然后读出来")
        paused = await wait(client, row["id"], {"waiting_user"})
        assert paused["reason"] == "budget" and paused["round"] == 1 and paused["result"] is None
        assert 0 < paused["usage"]["tool_calls"] < steps
        trail = await details(client, row["id"])
        assert "已达到预算上限，本轮只能提交结论" in trail
        assert "已达到任务预算，可追加预算以继续本次任务" in trail
        owner = owner_id("local", "development", "operator")
        message = await app.state.storage.get_message(
            owner, home["session_id"], paused["message_ids"][-1]
        )
        # The stored message keeps the refusal's state; its reason went to the model's context.
        refused = [b for b in message.get_content_blocks("tool_result") if b.state == "denied"]
        assert [b.name for b in refused] == ["Bash"]
        context = (await app.state.storage.get_session(owner, home["agent_id"], home["session_id"])).state.context
        assert "执行预算已用完，本轮只能提交结论。" in json.dumps(
            [b.model_dump(mode="json") for m in context for b in m.get_content_blocks("tool_result")],
            ensure_ascii=False,
        )
        (
            await client.post(
                f"/runs/{row['id']}/extend",
                json={"request_id": "more", "version": paused["version"]},
            )
        ).raise_for_status()
        resumed = await wait(client, row["id"], {"succeeded"})
        assert resumed["round"] == 2 and resumed["result"]["conclusion"] == "全部完成，共 10 步。"
        assert "现已追加预算" in prompts[-1] and "不要重复之前已经输出过的文字" in prompts[-1]
        assert (Path(workdir) / "steps.txt").read_text().splitlines() == wanted

    async with running(Settings(data_dir=tmp_path / "auto", run_token_budget=40_000)) as (_, client):
        home, workdir = await prepare(client)
        row = await send(client, home, "auto", "分十步记录步骤，然后读出来")
        done = await wait(client, row["id"], {"succeeded", "waiting_user"})
        assert done["state"] == "succeeded" and done["round"] == 2
        assert (Path(workdir) / "steps.txt").read_text().splitlines() == wanted


@pytest.mark.parametrize(
    ("mode", "tool", "outcome"),
    [
        ("bypass", "Bash", "done"),
        ("accept_edits", "Write", "done"),
        ("explore", "Bash", "refused"),
        ("dont_ask", "Bash", "refused"),
        ("accept_edits", "Bash", "asking"),
    ],
)
async def test_switching_mode_rechecks_the_call_a_task_waits_on(
    tmp_path, monkeypatch, mode, tool, outcome
):
    """The confirmation a task waits on follows the mode the user picks while it waits."""
    from super_agent.demo_model import DemoModel
    from super_agent.identity import owner_id

    workdir = ""

    async def model(self, model_name, messages, **kwargs):
        done = receipts(messages)
        passed = [b for b in done if b.state == "success"]
        if [b for b in done if b.state != "success"]:
            block = TextBlock(text="操作被拒绝。")
        elif passed:
            block = TextBlock(text="已完成。")
        elif tool == "Write":
            block = invoke("Write", file_path=f"{workdir}/notes.txt", content="hello")
        else:
            block = invoke("Bash", command="echo hello >> notes.txt")
        return answer(block)

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        home = await assistant(client)
        ids = {"agent_id": home["agent_id"], "session_id": home["session_id"]}
        workdir = (
            (await client.get("/workspace/status", params=home)).raise_for_status().json()["workdir"]
        )
        row = await send(client, home, "switch", "写一份笔记")
        paused = await wait(client, row["id"], {"waiting_user"})
        assert paused["reason"] == "approval"
        path = "/sessions/" + home["session_id"]
        (
            await client.patch(path, params=ids, json={"permission_mode": mode})
        ).raise_for_status()
        if outcome == "asking":
            # The new mode still asks for this call: the card stays, and answering it still works.
            await asyncio.sleep(2)
            current = (await client.get("/runs/" + row["id"])).raise_for_status().json()
            assert (current["state"], current["reason"]) == ("waiting_user", "approval")
            owner = owner_id("local", "development", "operator")
            record = await app.state.storage.get_session(owner, ids["agent_id"], ids["session_id"])
            asking = [
                c
                for m in record.state.context
                for c in m.get_content_blocks("tool_call")
                if c.state == "asking"
            ]
            assert [c.name for c in asking] == ["Bash"]
            event = {
                "type": "USER_CONFIRM_RESULT",
                "reply_id": record.state.reply_id,
                "confirm_results": [
                    {"confirmed": True, "tool_call": c.model_dump(mode="json")} for c in asking
                ],
            }
            (await client.post("/chat/", json={**ids, "input": event})).raise_for_status()
        done = await wait(client, row["id"], {"succeeded"})
        assert done["result"]["conclusion"] == ("操作被拒绝。" if outcome == "refused" else "已完成。")
        history = (await client.get(path + "/messages", params=ids)).json()["messages"]
        results = [
            block
            for msg in history
            for block in msg["content"]
            if block["type"] == "tool_result"
        ]
        wanted = "denied" if outcome == "refused" else "success"
        assert [block["state"] for block in results] == [wanted]
        if outcome == "refused":
            assert mode in str(results[0]["output"]) and not (Path(workdir) / "notes.txt").exists()
        else:
            assert (Path(workdir) / "notes.txt").read_text().strip() == "hello"


async def test_switching_mode_while_the_answer_runs_leaves_the_reply_alone(tmp_path, monkeypatch):
    """Allowing the card and switching the mode at once must not disturb the running reply."""
    from super_agent.demo_model import DemoModel

    steps = 3
    entered, release = asyncio.Event(), asyncio.Event()

    async def model(self, model_name, messages, **kwargs):
        passed = [b for b in receipts(messages) if b.state == "success"]
        if passed:
            # The second call only happens once the user's answer has resumed the reply.
            entered.set()
            await release.wait()
        if len(passed) < steps:
            block = invoke("Bash", command=f"echo step {len(passed) + 1} >> steps.txt")
        else:
            block = TextBlock(text=f"全部完成，共 {steps} 步。")
        return answer(block)

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        from super_agent.identity import owner_id

        home = await assistant(client)
        ids = {"agent_id": home["agent_id"], "session_id": home["session_id"]}
        workdir = (
            (await client.get("/workspace/status", params=home)).raise_for_status().json()["workdir"]
        )
        row = await send(client, home, "steps", "分三步记录步骤")
        await wait(client, row["id"], {"waiting_user"})
        owner = owner_id("local", "development", "operator")
        record = await app.state.storage.get_session(owner, ids["agent_id"], ids["session_id"])
        asking = [
            c
            for m in record.state.context
            for c in m.get_content_blocks("tool_call")
            if c.state == "asking"
        ]
        event = {
            "type": "USER_CONFIRM_RESULT",
            "reply_id": record.state.reply_id,
            "confirm_results": [{"confirmed": True, "tool_call": c.model_dump(mode="json")} for c in asking],
        }
        (await client.post("/chat/", json={**ids, "input": event})).raise_for_status()
        await asyncio.wait_for(entered.wait(), 10)
        path = "/sessions/" + home["session_id"]
        (
            await client.patch(path, params=ids, json={"permission_mode": "bypass"})
        ).raise_for_status()
        release.set()
        done = await wait(client, row["id"], {"succeeded"})
        assert done["result"]["conclusion"] == "全部完成，共 3 步。"
        assert (Path(workdir) / "steps.txt").read_text().splitlines() == [
            f"step {i}" for i in range(1, steps + 1)
        ]
        history = (await client.get(path + "/messages", params=ids)).json()["messages"]
        assert [
            block["state"]
            for msg in history
            for block in msg["content"]
            if block["type"] == "tool_result"
        ] == ["success"] * steps


async def test_skill_without_acceptance_runs_like_plain_work(tmp_path, monkeypatch):
    """Only a skill that declares acceptance owes plan_delivery and an evidenced conclusion."""
    from super_agent.demo_model import DemoModel
    from super_agent.identity import owner_id

    prompts = []

    async def model(self, model_name, messages, **kwargs):
        prompts.append(system_prompt(messages))
        if "load_skill" in [b.name for b in receipts(messages)]:
            return answer(TextBlock(text="按 notes 技能整理：要点一、要点二。"))
        return answer(invoke("load_skill", name="notes"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    skill = tmp_path / "notes"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: notes\ndescription: 整理要点\n---\n1. 先列要点，再归类。\n")
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        home = await assistant(client)
        owner = owner_id("local", "development", "operator")
        session = await app.state.storage.get_session(owner, home["agent_id"], home["session_id"])
        ws = await app.state.workspaces.get_workspace(
            owner, home["agent_id"], home["session_id"], session.config.workspace_id
        )
        await ws.add_skill(str(skill), agent_id=home["agent_id"])
        row = await send(client, home, "notes", "使用 notes 整理要点")
        done = await wait(client, row["id"], {"succeeded"})
        assert done["round"] == 1 and done["plan"] == [] and list(done["skill_versions"]) == ["notes"]
        assert done["result"] == {
            "kind": "answer",
            "quality": "complete",
            "conclusion": "按 notes 技能整理：要点一、要点二。",
            "origin": "reply",
        }
        assert "用户选定的技能材料 skill/notes/SKILL.md" in prompts[-1]
        assert "做完直接给出最终回答" in prompts[-1] and "需要验收交付" not in prompts[-1]


async def test_acceptance_run_is_resumed_with_what_is_missing(tmp_path, monkeypatch):
    """A reply that ends before an acceptance run is delivered is followed by one that knows why."""
    from super_agent.demo_model import DemoModel

    rules = [
        "1. 逐项列出用户要解决的问题，读取相关材料并定位原文。",
        "2. 把观察到的事实与推断分开，每个关键发现都引用材料。",
        "3. 给出结论、对应建议以及现有证据仍无法判断的事项。",
    ]
    source = "skill/evidence-analysis/SKILL.md"
    prompts = []

    async def model(self, model_name, messages, **kwargs):
        prompts.append(system_prompt(messages))
        done = [b.name for b in receipts(messages)]
        if "续跑说明" not in prompts[-1]:
            return answer(TextBlock(text="我先停一下。"))  # ends the first reply early
        if "plan_delivery" not in done:
            return answer(
                invoke("plan_delivery", rules=[{"source": source, "quote": q} for q in rules])
            )
        if "submit_conclusion" not in done:
            return answer(
                invoke(
                    "submit_conclusion",
                    conclusion="已按技能核对。",
                    limitations="",
                    evidence=[{"source": source, "quote": q} for q in rules],
                    checks=[
                        {"rule": i + 1, "finding": f"第 {i + 1} 步已核对。", "evidence_index": i + 1}
                        for i in range(3)
                    ],
                )
            )
        return answer(TextBlock(text="完成。"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home = await assistant(client)
        row = await send(client, home, "strict", "使用 evidence-analysis 核对材料")
        done = await wait(client, row["id"], {"succeeded"})
        assert done["round"] == 2
        assert len(done["plan"]) == 3 and len(done["result"]["checks"]) == 3
        assert "需要验收交付" in prompts[0]
        resumed = prompts[1]
        assert "续跑说明" in resumed and "用 plan_delivery 登记所选技能的验收步骤" in resumed
        assert "本轮已结束，第 1 次续跑以完成交付" in await details(client, row["id"])


async def test_continuations_are_bounded_until_the_user_resumes(tmp_path, monkeypatch):
    """Re-dispatching a run is neither silent nor open-ended."""
    from super_agent.demo_model import DemoModel

    prompts = []

    async def model(self, model_name, messages, **kwargs):
        prompts.append(system_prompt(messages))
        return answer(TextBlock(text="还没做完。"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home = await assistant(client)
        row = await send(client, home, "strict", "使用 evidence-analysis 核对材料")
        stalled = await wait(client, row["id"], {"waiting_user"})
        # One reply and two continuations, each resumed reply told why it was woken.
        assert stalled["reason"] == "stalled" and stalled["round"] == 3
        assert "已多次续跑仍未满足交付条件" in stalled["detail"]
        assert "plan_delivery" in stalled["detail"]
        rounds = [p.split("这是本次任务的第 ")[1].split(" 轮")[0] for p in prompts if "续跑说明" in p]
        assert rounds == ["2", "3"]
        (
            await client.post(
                f"/runs/{row['id']}/resume",
                json={"request_id": "again", "version": stalled["version"]},
            )
        ).raise_for_status()
        again = await wait(client, row["id"], {"waiting_user"})
        assert again["reason"] == "stalled" and again["round"] == 6


async def test_iteration_cap_returns_the_current_conclusion(tmp_path, monkeypatch):
    """Reaching the iteration limit ends the run with what exists so far, marked partial."""
    from super_agent.demo_model import DemoModel

    async def model(self, model_name, messages, **kwargs):
        if getattr(kwargs.get("tool_choice"), "mode", None) == "none":
            return answer(TextBlock(text="步骤未全部完成，当前结论如下。"))
        return answer(invoke("read_source", source="goal"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home = await assistant(client)
        row = await send(client, home, "cap", "一直读下去")
        done = await wait(client, row["id"], {"succeeded"}, timeout=60)
        assert done["result"] == {
            "kind": "answer",
            "quality": "partial",
            "conclusion": "步骤未全部完成，当前结论如下。",
            "origin": "reply",
        }
        assert done["round"] == 1 and done["usage"]["tool_calls"] == 50


async def test_builtin_assistant_prompt_follows_the_service_template(tmp_path):
    """An assistant created by an earlier release picks up the current prompt; an edited one is kept."""
    from super_agent.identity import owner_id
    from super_agent.runs import LEGACY_PROMPTS

    template = json.loads(
        (Path(__file__).parents[1] / "src/super_agent/templates/core-agent.v1.json").read_text()
    )
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        home = (await client.post("/assistant")).raise_for_status().json()
        owner = owner_id("local", "development", "operator")
        record = await app.state.storage.get_agent(owner, home["agent_id"])
        assert record.data.system_prompt == template["system_prompt"]
        prompts = [
            next(iter(LEGACY_PROMPTS)),
            "运营方改过的提示词",
        ]
        expected = [template["system_prompt"], prompts[1]]
        for stored, wanted in zip(prompts, expected):
            data = record.data.model_copy(update={"system_prompt": stored})
            await app.state.storage.upsert_agent(owner, record.model_copy(update={"data": data}))
            (await client.post("/assistant")).raise_for_status()
            current = await app.state.storage.get_agent(owner, home["agent_id"])
            assert current.data.system_prompt == wanted
        assert current.data.name == "通用助手"


async def test_group_report_approval_and_restart(tmp_path, report_skill, monkeypatch):
    """A07 / F09. Only the private Run can take a credential or return the file."""
    import hashlib

    from test_collaboration import current, post
    from test_groups import key, make, path
    from test_groups import send as group_post

    from super_agent.run_credentials import KEY_NAME

    monkeypatch.delenv(KEY_NAME, raising=False)
    cfg = Settings(
        data_dir=tmp_path / "data",
        group_mode="on",
        report_skill_dir=report_skill,
        report_python=sys.executable,
    )
    async with running(cfg) as (_, c):
        g = await make(c, mode="mentions")
        f = (
            (await c.post(path(g) + "/assets", files={"file": ("test.csv", b"test")}))
            .raise_for_status()
            .json()
        )
        p = await group_post(c, g, "讨论材料", [f["id"]])
        item = await post(
            c,
            "/workbench/posts/" + p["post_id"] + "/assign",
            revision=1,
            goal="生成报告，领域：睡眠",
            skill=REPORT,
            files=[f["id"]],
            member_id=g["members"][0]["id"],
        )
        job = await current(c, item["id"], {"waiting_user"})
        rid = job["run"]
        row = await wait(c, rid, {"waiting_user"})
        assert row["reason"] == "consent"
        url = "/workbench/items/" + item["id"]
        body = {"request_id": key(), "version": job["version"], "run_id": rid}
        assert (await c.patch(url, json=dict(body, action="assign"))).status_code == 409
        (
            await c.patch(
                url, json=dict(body, action="comment", attachments=[f["id"]], note="仅评论")
            )
        ).raise_for_status()
        value = "sk-" + key()
        (
            await c.post(
                f"/runs/{rid}/credential", json={"version": row["version"], "value": value}
            )
        ).raise_for_status()
        assert value not in (await c.get("/workbench/items")).text
        await post(
            c,
            "/assistant/messages",
            session_id=job["session"],
            agent_id=job["agent"],
            reply_to=rid,
            text="同意本次远程处理及可能产生的费用。",
        )
        done = await wait(c, rid, {"succeeded"})
        job = await current(c, item["id"], {"succeeded"})
        assert job["comments"][0]["attachments"][0]["sha256"] == f["sha256"]
        body.update(request_id=key(), version=job["version"], action="publish", note="查验原件")
        (await c.patch(url, json=body)).raise_for_status()
    async with running(cfg) as (_, c):
        (await c.patch(url, json=body)).raise_for_status()
        job = await current(c, item["id"], {"succeeded"})
        (receipt,) = job["publications"]
        raw = (
            (await c.get(f"/runs/{rid}/files", params={"path": "summary.md"}))
            .raise_for_status()
            .content
        )
        assert (
            hashlib.sha256(raw).hexdigest()
            == receipt["files"]["summary.md"]
            == done["result"]["files"]["summary.md"]
        )
