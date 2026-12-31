"""A single, deterministic audience resolver for drafts and accepted messages."""

import re
from typing import Literal

from agentscope.app.storage import ChatModelConfig
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .store import digest


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    request_id: str = Field(min_length=1, max_length=128)


class Member(BaseModel):
    agent_id: str
    model: ChatModelConfig
    inherit: bool = False
    paused: bool = False


class Origin(BaseModel):
    agent_id: str
    session_id: str


class GroupEdit(Command):
    origin: Origin | None = None
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    members: list[Member] = Field(min_length=1, max_length=32)
    mode: Literal["bot", "all", "mentions"] = "bot"
    default: str | None = None
    revision: int = 0
    archived: bool = False
    relay: bool = False
    position: int = Field(default=0, ge=0, le=1000000)


class Mention(BaseModel):
    start: int
    end: int
    member_id: str


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(default="", max_length=32000)
    assets: list[str] = Field(default_factory=list, max_length=6)
    mentions: list[Mention] = Field(default_factory=list, max_length=128)
    group_revision: int


class Send(Draft, Command):
    route_digest: str


class Control(Command):
    version: int
    action_id: str | None = None
    decision: Literal["allow", "deny", "reply", "failed", "stopped"] | None = None
    note: str = Field(default="", max_length=4000)


class Stop(Command):
    group_revision: int
    member_id: str | None = None


MASK = re.compile(
    r"(?ms)^(?:[ \t]*>.*?$| {4}[^\n]*$)|```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)|"
    r'`[^`\n]*`|“[^”]*”|「[^」]*」|"[^"\n]*"|@"[^"]*"|@(?:/|~|\\|[a-zA-Z]:)\S+'
)
END = re.compile(r"(?=$|[\s\.,:;!?，。！？、：；）)\]】])")
START = re.compile(r"(?<![\w.@])@")
GAP = re.compile(r"^[\s,:，、：]*$")


def valid_name(name):
    return (
        name.strip() == name
        and name.casefold() != "everyone"
        and bool(name)
        and not re.search(r'[@\r\n`"<>]', name)
    )


def resolve(draft, row):
    config = row["config"]
    if row["revision"] != draft.group_revision or config["archived"]:
        raise HTTPException(409, "group_changed")
    if not draft.text.strip() and not draft.assets:
        raise HTTPException(422, "empty_post")
    members = config["members"]
    source = draft.text
    prose = MASK.sub(lambda m: " " * len(m[0]), source)
    ids = []
    spans = []
    end = 0
    leading = True
    broadcast = False
    for hit in START.finditer(prose):
        i = hit.start()
        if i < end:
            continue
        leading = leading and bool(GAP.fullmatch(source[end:i]))
        tail = prose[i + 1 :]
        names = [
            m
            for m in members
            if tail[: len(m["name"])].casefold() == m["name"].casefold()
            and END.match(tail, len(m["name"]))
        ]
        if tail[:8].lower() == "everyone" and END.match(tail, 8):
            broadcast = True
            ids.extend(m["id"] for m in members)
            end = i + 9
        elif names:
            best = max(names, key=lambda m: len(m["name"]))
            if sum(len(m["name"]) == len(best["name"]) for m in names) > 1:
                raise HTTPException(422, "ambiguous_mention")
            ids.append(best["id"])
            end = i + 1 + len(best["name"])
            spans.append((i, end, best["id"]))
        elif leading:
            raise HTTPException(422, "unknown_mention")
    offsets = [0]
    for ch in source:
        offsets.append(offsets[-1] + (2 if ord(ch) > 65535 else 1))
    found = [{"start": offsets[a], "end": offsets[b], "member_id": mid} for a, b, mid in spans]
    if draft.mentions and [m.model_dump() for m in draft.mentions] != found:
        raise HTTPException(409, "mention_changed")
    reason = "explicit" if ids else config["mode"]
    if not ids:
        ids = [
            m["id"]
            for m in members
            if reason == "all" or (reason == "bot" and m["agent_id"] == config["default"])
        ]
    targets = [next(m for m in members if m["id"] == mid) for mid in dict.fromkeys(ids)]
    if any(m["paused"] for m in targets):
        raise HTTPException(409, "member_paused")
    return targets, {
        "targets": [m["id"] for m in targets],
        "reason": reason,
        "mentions": found,
        "broadcast": broadcast,
        "route_digest": digest([row["id"], row["revision"], source, draft.assets, targets, found]),
    }
