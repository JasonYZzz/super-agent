"""Offline acceptance: real HTTP, service restarts and an offline snapshot restore and the native HITL protocol."""

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import httpx


def build_demo_app():
    from .app import build_app

    return build_app(enable_demo=True)


@contextmanager
def server(
    directory,
    *,
    web_ui=False,
    local_rag=True,
    scheduler=False,
    groups=False,
    extensions=False,
    multi_bot=False,
    project_collaboration=False,
    snapshot_source=None,
    ui_origin="http://127.0.0.1:5173",
):
    """A throwaway service on a spare port. ``ui_origin`` is the dev server it admits."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.listen()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("HARNESS_", "OTEL_"))}
        env["HARNESS_DATA_DIR"] = str(directory)
        if project_collaboration:
            env.update(
                HARNESS_MULTI_BOT_PROJECTS="true",
                HARNESS_MULTI_BOT_HANDOFF="true",
                HARNESS_MULTI_BOT_OPERATIONS="true",
                HARNESS_MULTI_BOT_SNAPSHOTS="true",
                HARNESS_MULTI_BOT_CHANNELS="true",
                HARNESS_GROUP_CONNECTORS='["slack"]',
            )
        if multi_bot:
            env["HARNESS_MULTI_BOT_MODE"] = "on"
            if groups:
                env["HARNESS_MULTI_BOT_KNOWLEDGE"] = "true"
                if snapshot_source:
                    env["HARNESS_MULTI_BOT_SNAPSHOTS"] = "true"
                    env["HARNESS_GROUP_CODE_SOURCE"] = str(snapshot_source)
        if groups:
            env["HARNESS_GROUP_MODE"] = "on"
        if groups and extensions:
            env.update(
                HARNESS_GROUP_AUTOMATIONS="true",
                HARNESS_GROUP_CONNECTORS='["slack","github","linear","webhook","google"]',
                HARNESS_GROUP_REMOTE="true",
            )
        env["HARNESS_SCHEDULER"] = str(scheduler).lower()
        if web_ui:
            env["HARNESS_ALLOWED_ORIGINS"] = json.dumps([ui_origin])
            env["HARNESS_LOCAL_RAG"] = str(local_rag).lower()
        with (directory / "server.log").open("a") as log:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "super_agent.demo:build_demo_app",
                    "--factory",
                    "--fd",
                    str(sock.fileno()),
                    "--no-access-log",
                ],
                env=env,
                stdout=log,
                stderr=log,
                pass_fds=(sock.fileno(),),
            )
            try:
                with httpx.Client(
                    base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=15
                ) as client:
                    for _ in range(200):
                        if proc.poll() is not None:
                            raise RuntimeError(f"Server exited; see {directory}/server.log")
                        try:
                            if client.get("/health", timeout=0.5).status_code == 200:
                                break
                        except httpx.TransportError:
                            pass
                        time.sleep(0.1)
                    else:
                        raise RuntimeError("Server startup timed out")
                    yield client
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def post(client, path, payload, **kwargs):
    response = client.post(path, json=payload, **kwargs)
    if response.is_error:
        raise RuntimeError(f"{path} returned {response.status_code}: {response.text[:600]}")
    return response.json()


def wait_state(client, ids, expected):
    url = f"/sessions/{ids['session_id']}/status"
    for _ in range(120):
        state = client.get(url, params={"agent_id": ids["agent_id"]}).raise_for_status().json()
        if state["status"] == expected:
            return
        time.sleep(0.1)
    raise RuntimeError(f"Session did not reach {expected}; last status {state}")


def provision(client, directory):
    template = Path(__file__).with_name("templates") / "project-assistant.v1.json"
    aid = post(client, "/agent/", json.loads(template.read_text()))["agent_id"]
    cid = post(client, "/credential/", {"data": {"type": "harness_demo", "name": "Offline"}})[
        "credential_id"
    ]
    sid = post(
        client,
        "/sessions/",
        {
            "agent_id": aid,
            "name": "项目进展",
            "chat_model_config": {
                "credential_id": cid,
                "model": "demo",
                "type": "harness_demo_model",
                "parameters": {},
            },
        },
    )["session_id"]
    return {"agent_id": aid, "session_id": sid}


def run(directory):
    started = time.monotonic()
    with server(directory) as client:
        ids = provision(client, directory)
        aid, sid = ids["agent_id"], ids["session_id"]
        views = (
            client.get("/sessions/", params={"agent_id": aid}).raise_for_status().json()["sessions"]
        )
        binding = next(
            v["session"]["config"]["workspace_id"] for v in views if v["session"]["id"] == sid
        )
        workdir = client.get("/workspace/status", params=ids).raise_for_status().json()["workdir"]
        trigger = post(
            client,
            "/chat/",
            {
                **ids,
                "input": {
                    "name": "operator",
                    "role": "user",
                    "content": [{"type": "text", "text": "整理项目进展并生成简报。会议记录：客户端联调推迟到周五。"}],
                },
            },
        )
        if trigger["status"] != "queued":
            raise RuntimeError("Expected queued input")
        # The native replay buffer also covers the race between submitting and subscribing.
        with client.stream("GET", f"/sessions/{sid}/stream", params={"agent_id": aid}) as stream:
            stream.raise_for_status()
            for line in stream.iter_lines():
                if line.startswith("data:"):
                    event = json.loads(line[5:])
                    if event.get("type") == "REQUIRE_USER_CONFIRM":
                        break
            else:
                raise RuntimeError("Missing native approval event")
        wait_state(client, ids, "awaiting_permission")
        if event["tool_calls"][0]["name"] != "publish_report":
            raise RuntimeError(f"Unexpected pending tool: {event['tool_calls'][0]['name']}")
        pending = {
            "type": "USER_CONFIRM_RESULT",
            "reply_id": event["reply_id"],
            "confirm_results": [{"confirmed": True, "tool_call": c} for c in event["tool_calls"]],
        }
    # Reopen from durable parked state, with new API process and new in-memory bus.
    with server(directory) as client:
        wait_state(client, ids, "awaiting_permission")
        post(client, "/chat/", {**ids, "input": pending})
        for _ in range(120):
            listing = client.get(
                "/workspace/directories",
                params={**ids, "path": f"artifacts/{sid}", "exports_only": True},
            ).json()
            if listing["entries"]:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError(f"Report not completed; see {directory}/server.log")
        path = f"artifacts/{sid}/" + listing["entries"][0]["name"]
        params = {**ids, "path": path}
        token = post(client, "/workspace/files/download-token", {}, params=params)["token"]
        data = (
            client.get("/workspace/files", params={**params, "token": token})
            .raise_for_status()
            .content
        )
        digest = hashlib.sha256(data).hexdigest()
        if path.split("/")[-1] != digest + ".md" or "客户端联调" not in data.decode():
            raise RuntimeError("Report verification failed")
        wait_state(client, ids, "idle")
        messages = client.get(f"/sessions/{sid}/messages", params={"agent_id": aid}).json()
        views = (
            client.get("/sessions/", params={"agent_id": aid}).raise_for_status().json()["sessions"]
        )
        tasks = views[0]["session"]["state"]["tasks_context"]["tasks"]
        if not any(t["state"] == "completed" for t in tasks):
            raise RuntimeError("Missing completed native task")
        if digest not in json.dumps(messages):
            raise RuntimeError("Missing receipt in conversation")
    with server(directory) as client:
        response = client.get("/workspace/files", params={**params, "token": token})
        new_token = post(client, "/workspace/files/download-token", {}, params=params)["token"]
        remount = client.get("/workspace/status", params=ids).raise_for_status().json()["workdir"]
        if (
            remount != workdir
            or client.get("/workspace/files", params={**params, "token": new_token})
            .raise_for_status()
            .content
            != data
        ):
            raise RuntimeError("Remounted report does not match the original")
        if response.raise_for_status().content != data:
            raise RuntimeError("Post-restart content mismatch")
    # Restore a consistent offline snapshot into a different data root.
    restore = directory / "restored"
    restore.mkdir()
    for name in ("service.sqlite3", "download.key"):
        shutil.copy2(directory / name, restore / name)
    shutil.copytree(directory / "workspaces", restore / "workspaces")
    with server(restore) as client:
        restored_token = post(client, "/workspace/files/download-token", {}, params=params)["token"]
        restored = client.get("/workspace/files", params={**params, "token": restored_token})
        if restored.raise_for_status().content != data:
            raise RuntimeError("Snapshot report mismatch")
    (directory / "report.md").write_bytes(data)
    result = {
        **ids,
        "workspace_id": binding,
        "workdir": workdir,
        "queue_item_id": trigger["queue_item_id"],
        "path": path,
        "sha256": digest,
        "bytes": len(data),
        "seconds": round(time.monotonic() - started, 2),
        "verified": [
            "queued_input",
            "native_task",
            "sse",
            "tool_confirmation",
            "parked_restart",
            "download",
            "message_receipt",
            "published_restart",
            "snapshot_restore",
        ],
    }
    (directory / "acceptance.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def startup_command(directory):
    """Serves a prepared directory interactively, with the offline project assistant."""
    return (
        "HARNESS_GROUP_MODE=on HARNESS_ALLOWED_ORIGINS='[\"http://127.0.0.1:5173\"]' HARNESS_LOCAL_RAG=true HARNESS_SCHEDULER=true "
        f"HARNESS_DATA_DIR='{directory}' "
        "uv run --frozen --extra local-rag uvicorn super_agent.demo:build_demo_app "
        "--factory --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path(".runtime/acceptance"))
    parser.add_argument("--prepare", action="store_true", help="仅准备一个可交互的本地服务数据目录")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="run-", dir=args.output)).resolve()
    print(f"验收目录 {directory}", flush=True)
    if args.prepare:
        with server(directory) as client:
            ids = provision(client, directory)
        (directory / "session.json").write_text(json.dumps(ids, indent=2))
        print(json.dumps(ids, indent=2))
        print(startup_command(directory))
    else:
        print(json.dumps(run(directory), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
