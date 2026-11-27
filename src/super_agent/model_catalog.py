"""Resolve DashScope chat models against the configured credential."""

import asyncio
import logging
import re
from datetime import UTC, date, datetime

import httpx
from agentscope.credential import DashScopeCredential
from agentscope.model import DashScopeChatModel, ModelCard
from pydantic import BaseModel, Field

log = logging.getLogger(__name__)
DASHSCOPE_PROVIDER = "dashscope_credential"
# The OpenAI-compatible catalogue also includes image, video and audio generators.
CHAT_MODEL = re.compile(
    r"(?:qwen[\d.]*(?:-(?:max|plus|flash|coder|vl|omni|long|turbo))+"
    r"|deepseek-(?:v[\d.]+-(?:pro|flash)|r1|v[\d.]+)"
    r"|(?:zhipu/)?glm-\d+(?:\.\d+)*"
    r"|kimi/kimi-k\d+(?:\.\d+)*|kimi-k\d+(?:\.\d+)*"
    r"|(?:minimax/)?minimax-m\d+(?:\.\d+)*)"
    r"(?:-(?:preview|code|highspeed|flash|turbo|\d{4}(?:-\d{2}-\d{2})?))*",
    re.IGNORECASE,
)


class DiscoveredModelCard(ModelCard):
    context_size: int | None = Field(default=None, gt=0)
    output_size: int | None = Field(default=None, gt=0)


class CatalogResponse(BaseModel):
    models: list[ModelCard | DiscoveredModelCard]
    total: int


def discovered_card(name: str, created: int | None) -> DiscoveredModelCard:
    release = date(2026, 11, 16) if name == "qwen4-max" else None
    if release is None and type(created) is int and 0 < created <= 253402214400:
        release = datetime.fromtimestamp(created, UTC).date()

    properties = DashScopeChatModel.Parameters.model_json_schema()["properties"]
    properties.pop("voice")
    is_qwen4_max = name in {"qwen4-max", "qwen4-max-preview"}
    if is_qwen4_max:
        properties["max_tokens"]["maximum"] = 262144
        properties["max_tokens"]["description"] = (
            "Maximum tokens for reasoning and the answer combined. "
            "When thinking is off, the maximum is 131072."
        )
        properties["thinking_budget"]["maximum"] = 262144
    else:
        properties.pop("thinking_enable")
        properties.pop("thinking_budget")

    return DiscoveredModelCard(
        name=name,
        label={"qwen4-max": "Qwen4-Max", "qwen4-max-preview": "Qwen4-Max-Preview"}.get(name, name),
        status="active",
        model_class=DashScopeChatModel.type,
        release_date=release,
        input_types=["text/plain", "image/*", "video/*"] if is_qwen4_max else ["text/plain"],
        output_types=["text/plain", "application/x-thinking"] if is_qwen4_max else ["text/plain"],
        context_size=1000000 if is_qwen4_max else None,
        output_size=262144 if is_qwen4_max else None,
        parameter_schema={"type": "object", "properties": properties},
        parameters_overrides={},
    )


async def dashscope_catalog(
    credential: DashScopeCredential, candidates: list[ModelCard]
) -> list[ModelCard]:
    try:
        base = httpx.URL(credential.base_url)
        host = base.host
        # Automatic discovery sends the stored key only to official DashScope endpoints.
        if (
            base.scheme != "https"
            or base.userinfo
            or base.query
            or base.fragment
            or not (
                host in {"dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com"}
                or host.endswith((".maas.aliyuncs.com", ".dashscope.aliyuncs.com"))
            )
        ):
            return candidates
        async with asyncio.timeout(5), httpx.AsyncClient(follow_redirects=False) as client:
            response = await client.get(
                base.copy_with(path=base.path.rstrip("/") + "/models"),
                headers={"Authorization": f"Bearer {credential.api_key.get_secret_value()}"},
            )
            response.raise_for_status()
            payload = response.json()
        entries = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            raise TypeError("Missing catalogue data")
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, TypeError, ValueError) as error:
        log.info(
            "DashScope model discovery unavailable (%s); using bundled cards", type(error).__name__
        )
        return candidates

    by_name = {card.name: card for card in candidates}
    models = {}
    for entry in entries:
        name = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(name, str) or name in models:
            continue
        if name in by_name:
            models[name] = by_name[name]
        elif CHAT_MODEL.fullmatch(name):
            models[name] = discovered_card(name, entry.get("created"))
    return list(models.values())
