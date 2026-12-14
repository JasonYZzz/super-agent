"""Regression coverage for records created by releases before role delegation."""

import time
import uuid

from test_core_runs import assistant, wait
from test_service import running

from super_agent.identity import owner_id
from super_agent.runs import NewRun
from super_agent.settings import Settings
from super_agent.team_runs import plan
from super_agent.ticket_review import read_tickets

CSV = b"ticket_id,expected,actual,evidence\nA,10.00,9.00,receipt-1\nA,1,1,\n"


async def uploaded(client, data=CSV):
    return (
        (await client.post("/run-inputs", files={"file": ("tickets.csv", data, "text/csv")}))
        .raise_for_status()
        .json()
    )


async def test_archived_delegation_completes_after_restart(tmp_path):
    cfg = Settings(data_dir=tmp_path)
    async with running(cfg) as (app, client):
        home = await assistant(client)
        asset = await uploaded(client)
        core = app.state.core_runs
        owner = owner_id("local", "development", "operator")
        rid = uuid.uuid4().hex
        request = NewRun(
            **home, request_id="archived", conversation=True, goal="review", attachments=[asset]
        )
        rows = read_tickets(core, owner, [asset])
        team = plan(owner, rid, rows, request.goal, asset["asset"])
        await core.store.create(
            {
                "id": rid,
                "owner": owner,
                **home,
                "active_session": home["session_id"],
                "request_id": "archived",
                "fingerprint": "0" * 64,
                "goal": request.goal,
                "state": "queued",
                "data": {
                    "request": request.model_dump(),
                    "skills": {},
                    "message_ids": [],
                    "team": team,
                    "initial_attachments": [asset],
                    "tokens": 0,
                    "round": 0,
                    "usage": {},
                    "detail": "archived",
                    "token_limit": 600000,
                    "round_limit": 16,
                    "deadline": time.time() + 300,
                },
            }
        )
        draft = await wait(client, rid, {"waiting_user"})
        assert draft["reason"] == "team_approval"
    async with running(cfg) as (_, client):
        result = await client.post(
            f"/runs/{rid}/approve", json={"version": draft["version"], "request_id": "approve"}
        )
        assert result.raise_for_status().json()["state"] == "succeeded"
        received = await client.get(f"/runs/{rid}/files", params={"path": "ticket-review.md"})
        assert received.raise_for_status().content
        denied = await client.post(
            f"/runs/{rid}/retry", json={"version": draft["version"] + 1, "request_id": "another"}
        )
        assert denied.status_code == 410
