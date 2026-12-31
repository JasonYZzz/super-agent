"""Validated delegation and receipt contracts. Identities come from the server."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..run_credentials import contains_credential


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @model_validator(mode="after")
    def no_credentials(self):
        if contains_credential(self.model_dump_json()):
            raise ValueError("请勿在委托中传递凭据")
        return self


class Work(Input):
    agent_id: str = Field(min_length=1, max_length=255)
    goal: str = Field(min_length=1, max_length=8000)
    intent: Literal["question", "assignment", "notice"] = "question"
    acceptance: str = Field(default="", max_length=2000)
    label: str = Field(default="", pattern=r"^[a-zA-Z0-9_-]{0,40}$")
    depends_on: list[str] = Field(default_factory=list, max_length=7)
    grant: str | None = Field(default=None, pattern="^[0-9a-f]{32}$")
    stage: Literal["protect", "check", "test", "proposal", "write", "review"] = "check"
    optional: bool = False
    artifacts: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(
        default_factory=list, max_length=20
    )
    requires_approval: bool = False
    timeout: int = Field(default=3600, ge=60, le=604800)
    queue_timeout: int = Field(default=3600, ge=60, le=604800)
    approval_timeout: int = Field(default=86400, ge=60, le=604800)

    @model_validator(mode="after")
    def criteria(self):
        if self.intent == "notice" and (self.depends_on or self.requires_approval or self.label):
            raise ValueError("通知不参与执行依赖")
        if self.stage in {"protect", "write"} and not self.grant:
            raise ValueError("写入步骤需要项目授权")
        if self.stage == "protect" and (self.depends_on or not self.label):
            raise ValueError("现场保护需要独立的命名步骤")
        if self.grant and (self.intent == "notice" or not self.acceptance):
            raise ValueError("项目步骤需要验收标准")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError("重复前置步骤")
        if self.intent == "assignment" and not self.acceptance:
            raise ValueError("交办必须提供验收要求")
        return self


def order(tasks, existing=()):
    known = set(existing)
    ordered, pending = [], list(tasks)
    while pending:
        work = next((w for w in pending if set(w.depends_on) <= known), None)
        if not work:
            raise ValueError("前置步骤不存在或存在循环")
        if work.label:
            if work.label in known:
                raise ValueError("步骤名称须唯一")
            known.add(work.label)
        ordered.append(work)
        pending.remove(work)
    return ordered


class Batch(Input):
    tasks: list[Work] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def ordered(self):
        self.tasks = order(self.tasks)
        return self


def prerequisites(steps, step):
    return [s for s in steps if s.get("label") in step.get("depends_on", [])]


def approval_key(steps, step):
    from ..groups.store import digest

    return digest(
        [
            step["id"],
            step["attempt"],
            step["authorization"],
            step["goal"],
            step["acceptance"],
            {
                k: step.get(k)
                for k in (
                    "project",
                    "baseline",
                    "grant",
                    "paths",
                    "access",
                    "stage",
                    "expires",
                    "artifacts",
                    "approval_revision",
                )
                if step.get(k)
            },
            [
                (s["id"], s["attempt"], s.get("digest"), s.get("delivery"))
                for s in prerequisites(steps, step)
            ],
        ]
    )


class Command(Input):
    request_id: str = Field(min_length=1, max_length=128)
    version: int = Field(ge=1)


class Submit(Command):
    # A second batch can depend on labels already persisted in the locked plan.
    tasks: list[Work] = Field(min_length=1, max_length=8)


class Action(Command):
    action: Literal[
        "cancel",
        "extend",
        "retry",
        "reassign",
        "supplement",
        "approve",
        "remind",
        "reconcile",
        "revise",
    ]
    reason: str = Field(min_length=1, max_length=2000)
    agent_id: str | None = Field(default=None, max_length=255)
    seconds: int = Field(default=3600, ge=60, le=604800)
    replacement: Work | None = None
    grant: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def check_replacement(self):
        if (self.action == "revise") != (self.replacement is not None):
            raise ValueError("修订需要完整的新步骤")
        return self


class Decision(Command):
    action: Literal["accept_partial", "reject", "resolve"]
    reason: str = Field(min_length=1, max_length=2000)


class Report(Input):
    decision: Literal["answer", "decline", "insufficient"]
    text: str = Field(min_length=1, max_length=32000)
    evidence: str = Field(default="", max_length=8000)
    source: str = Field(default="", pattern=r"^(?:observation/[a-f0-9]{64})?$")
    limitations: str = Field(default="", max_length=4000)
    findings: dict[
        Annotated[str, Field(min_length=1, max_length=64)],
        Annotated[str, Field(min_length=1, max_length=256)],
    ] = Field(default_factory=dict, max_length=16)


def conflicts(steps):
    claims = {}
    for step in steps:
        if step["state"] == "accepted":
            for key, value in step.get("findings", {}).items():
                claims.setdefault(key, []).append(
                    {
                        "step": step["id"],
                        "name": step["name"],
                        "value": value,
                        "digest": step["digest"],
                    }
                )
    return {k: v for k, v in claims.items() if len({claim["value"] for claim in v}) > 1}


def combined_cost(leader, members):
    if not leader or not members:
        return None
    return {
        currency: format(
            Decimal(leader.get(currency, "0")) + Decimal(members.get(currency, "0")), "f"
        )
        for currency in sorted(leader.keys() | members.keys())
    }


def progress(plan, root=None):
    steps = plan["steps"]
    required = [s for s in steps if s["intent"] != "notice" and not s.get("optional")]
    usage = plan.get("member_usage", {})
    uncertain = any(usage.get(k) for k in ("reserved", "unknown"))
    members = sum(s.get("tokens", 0) for s in steps) + plan.get("past_tokens", 0)
    # Per-call counters are a breakdown of the same child totals, never an extra charge.
    members = max(members, usage.get("tokens", 0))
    ledger = (root or {}).get("leader_usage", {})
    leader = root.get("tokens") if root and not root.get("unmetered") else None
    if ledger.get("unknown") or ledger.get("reserved"):
        leader = None
    # A summary outside the provider hook can add tokens. Do not infer its price.
    cost = None
    if leader is not None and leader == ledger.get("tokens") and members == usage.get("tokens"):
        cost = combined_cost(ledger.get("cost"), usage.get("cost"))
    return {
        "version": plan["version"],
        "phase": plan["phase"],
        "root_deadline": plan.get("root_deadline"),
        "required": len(required),
        "responded": sum(
            bool(s.get("digest")) and s["state"] in {"accepted", "decline", "insufficient"}
            for s in required
        ),
        "accepted": sum(s["state"] == "accepted" for s in required),
        "steps": steps,
        "review_id": plan.get("review_id"),
        "followups": plan.get("followups", []),
        "partial": bool(plan.get("partial")),
        "conflicts": conflicts(steps),
        "resolution": plan.get("resolution"),
        "member_usage": plan.get("member_usage"),
        "member_call_limit": plan.get("member_call_limit"),
        "member_token_limit": plan.get("member_token_limit"),
        "member_tokens": None if uncertain else members,
        "root_usage": {
            "leader_tokens": leader,
            "total_tokens": None if uncertain or leader is None else leader + members,
            "cost": cost,
            "leader_usage": ledger or None,
        },
    }


def digest_conflicts(plan):
    from ..groups.store import digest

    return digest(conflicts(plan["steps"]))


def releasable(data):
    plan = data.get("collaboration")
    if not plan:
        return True
    from .store import review_id

    return (
        plan["phase"] == "reviewing"
        and plan.get("review_id") == review_id(plan)
        and (
            not conflicts(plan["steps"])
            or plan.get("resolution", {}).get("evidence") == digest_conflicts(plan)
        )
        and data.get("review_sent") == plan["review_id"]
        and data.get("sent_notes", 0) == len(data.get("supplements", []))
        and (
            bool(plan.get("partial"))
            or all(
                s["state"] in {"accepted", "notified"} or s.get("optional") for s in plan["steps"]
            )
        )
    )
