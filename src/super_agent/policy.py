"""How a run is allowed to spend, and what ends a round of work."""

import hashlib
import json
from typing import NamedTuple

AUTONOMOUS = "autonomous"
CAPPED = "capped"
POLICY_VERSION = 1
# Runs recorded before policies existed keep the budgets they were admitted with.
LEGACY_POLICY = {"name": CAPPED, "version": 0}
# Settings whose explicit values are an operator's caps, kept for every new run.
CAP_SETTINGS = frozenset(
    {
        "token_budget",
        "run_token_budget",
        "run_max_replies",
        "run_auto_extensions",
        "run_continuation_limit",
    }
)
LENGTH_NOTE = "上一条回答因输出长度上限中断，请从已输出内容的结尾接着写，不要重复已输出的文字"
ITERATION_NOTE = "上一轮回复达到了单次回复的最大步数"


def pinned_policy(cfg, request):
    """The policy a run is created with. Later setting changes leave the run alone."""
    explicit = any(request.get(key) is not None for key in ("token_limit", "round_limit"))
    capped = (
        not request.get("conversation")
        or explicit
        or cfg.run_policy == CAPPED
        or bool(CAP_SETTINGS & cfg.model_fields_set)
    )
    return {
        "name": CAPPED if capped else AUTONOMOUS,
        "version": POLICY_VERSION,
        "stall_rounds": cfg.run_stall_rounds,
        "length_continuations": cfg.run_length_continuations,
        "continuation_limit": cfg.run_continuation_limit,
    }


def policy_of(data):
    return data.get("policy") or LEGACY_POLICY


def autonomous(data):
    return policy_of(data)["name"] == AUTONOMOUS


class Verdict(NamedTuple):
    outcome: str  # delivered | continue | await_user
    reason: str | None
    quality: str | None


DELIVERED = Verdict("delivered", None, "complete")
PARTIAL = Verdict("delivered", None, "partial")
STOPPED = Verdict("await_user", "stalled", None)
INCOMPLETE = Verdict("continue", "incomplete", None)


def assess_completion(
    policy,
    finished,
    *,
    owed,
    progress,
    answer,
    idle=0,
    segments=0,
    continuations=0,
    repeats=0,
    limit=2,
    collaboration_ready=True,
):
    """Whether a finished round delivered, may safely continue, or has nothing left to try.

    ``finished`` is the reply's end reason, ``owed`` what an acceptance still demands,
    ``progress`` whether the round did new work, ``answer`` whether it ended in text or media,
    ``idle`` the idle rounds before this one, ``segments`` the cut answers already kept.
    """
    if not collaboration_ready:
        return INCOMPLETE
    stop = finished in {"exceed_max_iters", "length"}
    plain_delivery = not owed and answer
    if policy["name"] == CAPPED:
        if plain_delivery and (not stop or not progress):
            return PARTIAL if stop else DELIVERED
        return STOPPED if repeats >= 3 or continuations > limit else INCOMPLETE
    if plain_delivery and finished == "completed":
        return DELIVERED
    if finished == "length" and plain_delivery and not progress:
        if segments >= policy["length_continuations"]:
            return PARTIAL
        return Verdict("continue", "length", None)
    if progress:
        return Verdict("continue", "iteration_cap" if stop else "incomplete", None)
    if stop and plain_delivery:
        # The step limit closed a reply that was going in circles: its closing text is the answer.
        return PARTIAL
    return STOPPED if idle + 1 >= policy["stall_rounds"] else INCOMPLETE


def join_segments(parts):
    """The text of an answer written over several rounds, without the join written twice."""
    whole = ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if not whole:
            whole = part
            continue
        # A model often picks up by restating where it stopped.
        overlap = 0
        for size in range(min(len(whole), len(part), 400), 5, -1):
            if whole.endswith(part[:size]):
                overlap = size
                break
        rest = part[overlap:].lstrip()
        if not rest:
            continue
        # At a seam the text simply goes on; without one the model started a new passage.
        whole = whole + rest if overlap else whole + "\n\n" + rest
    return whole


def round_keys(msg):
    """What a round's successful tool calls were: one digest per tool and arguments."""
    calls = {call.id: call for call in msg.get_content_blocks("tool_call")}
    keys = []
    for block in msg.get_content_blocks("tool_result"):
        call = calls.get(block.id)
        if block.state != "success" or call is None:
            continue
        raw = json.dumps([call.name, call.input], ensure_ascii=False).encode()
        keys.append(hashlib.sha256(raw).hexdigest()[:16])
    return keys


def made_progress(keys, seen):
    """New work is a call no earlier round made; one call repeated all round is not work."""
    if not keys or (len(keys) >= 3 and all(key == keys[0] for key in keys)):
        return False
    return any(key not in seen for key in keys)
