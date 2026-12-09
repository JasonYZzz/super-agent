"""Paired offline acceptance measurement on the published example CSV."""

import argparse
import json
import statistics
import tempfile
import time
from pathlib import Path

from super_agent.demo import server

GOAL = (
    "逐条核查工单，按 CSV 记录次序输出 Markdown 表格。"
    "表头为记录、工单、凭据原文、应付、实付、差额、核查结果、成员评估。"
    "核查工单号重复、缺少凭据和金额不符，差额用实付减应付。"
)
# Manually reviewed expectations, independent of the report generator.
EXPECTED = {1: set(), 2: {"金额不符", "工单号重复"}, 3: {"缺少凭据", "工单号重复"}, 4: {"缺少凭据"}}
QUOTES = {1: "签收单 R-301 已核对", 2: "回款单 R-302 实收 74.50", 3: "—", 4: "—"}


def score(text):
    correct, spurious, quotes = 0, 0, 0
    seen = set()
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) != 8 or not cells[0].isdecimal():
            continue
        index = int(cells[0])
        if index not in EXPECTED or index in seen:
            continue
        seen.add(index)
        found = {f for f in ("金额不符", "工单号重复", "缺少凭据") if f in cells[6]}
        correct += len(found & EXPECTED[index])
        spurious += len(found - EXPECTED[index])
        quotes += cells[2] == QUOTES[index]
    return {
        "found_of_5": correct,
        "false_flags": spurious,
        "covered_of_4": len(seen),
        "quotes_of_4": quotes,
    }


def trial(api, home, source, mode, n):
    body = {
        "session_id": home["session_id"],
        "request_id": f"{mode}-{n}",
        "text": GOAL,
        "attachments": [source],
    }
    if mode == "team":
        body["team_profile"] = "ticket-review-v1"
    start = time.monotonic()
    run = api.post("/assistant/messages", json=body).raise_for_status().json()
    path = "/runs/" + run["id"]
    approvals = 0
    while time.monotonic() - start < 60:
        run = api.get(path).raise_for_status().json()
        if run["reason"] == "team_approval" and run["state"] == "waiting_user":
            run = (
                api.post(
                    path + "/approve",
                    json={"version": run["version"], "request_id": "approve-" + run["id"]},
                )
                .raise_for_status()
                .json()
            )
            approvals += 1
        if run["state"] == "succeeded":
            result = run["result"]
            text = result["conclusion"]
            for name in result.get("delivery", []):
                if name.endswith(".md"):
                    text += (
                        "\n"
                        + api.get(path + "/files", params={"path": name}).raise_for_status().text
                    )
            return {
                **score(text),
                "seconds": round(time.monotonic() - start, 2),
                "tokens": run["tokens"],
                "budget": run["limits"]["tokens"],
                "approvals": approvals,
            }
        if run["state"] in {"failed", "waiting_reconciliation", "canceled", "waiting_user"}:
            raise RuntimeError(run["detail"])
        time.sleep(0.15)
    raise RuntimeError("Timed out waiting for paired trial")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3, choices=range(1, 11))
    repeats = parser.parse_args().repeats
    sample = Path(__file__).resolve().parents[1] / "examples/ticket-review.csv"
    with tempfile.TemporaryDirectory() as directory, server(Path(directory), team_runs=True) as api:
        home = api.post("/assistant").raise_for_status().json()
        credential = (
            api.post("/credential/", json={"data": {"type": "harness_demo", "name": "Offline"}})
            .raise_for_status()
            .json()
        )
        config = {
            "type": "harness_demo_model",
            "model": "demo",
            "credential_id": credential["credential_id"],
            "parameters": {"usage": "realistic"},
        }
        source = (
            api.post("/run-inputs", files={"file": (sample.name, sample.read_bytes())})
            .raise_for_status()
            .json()
        )
        result = {"single": [], "team": []}
        for n in range(repeats):
            for mode in ("single", "team") if n % 2 == 0 else ("team", "single"):
                session = (
                    api.post(
                        "/sessions/",
                        json={"agent_id": home["agent_id"], "chat_model_config": config},
                    )
                    .raise_for_status()
                    .json()
                )
                result[mode].append(trial(api, session, source, mode, n))
        assert len({r["budget"] for trials in result.values() for r in trials}) == 1
        print(
            json.dumps(
                {
                    mode: {k: statistics.median(r[k] for r in rows) for k in rows[0]}
                    for mode, rows in result.items()
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
