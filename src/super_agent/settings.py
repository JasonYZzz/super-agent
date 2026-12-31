from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class PluginSettings(BaseModel):
    """Where an interactive plugin's skill and its interpreter live."""

    model_config = ConfigDict(extra="forbid")

    skill_dir: Path
    python: Path


class RuntimeLauncher(BaseModel):
    """Operator-installed, independently sandboxed wrapper. Never supplied by a chat."""

    model_config = ConfigDict(extra="forbid")
    executable: Path
    version: str
    model: str
    effort: str | None = None
    authenticated: bool = False
    isolated: bool = False
    environment: dict[str, SecretStr] = Field(default_factory=dict)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HARNESS_", extra="ignore")

    environment: Literal["local", "production"] = "local"
    data_dir: Path = Path(".runtime")
    database_url: SecretStr | None = None
    redis_url: SecretStr | None = None
    workspace: Literal["local", "docker", "k8s"] = "local"
    workspace_dir: Path | None = None
    workspace_ttl: float = Field(default=3600, gt=0)
    sandbox_namespace: str = "agentscope-workspaces"
    sandbox_image: str = "python:3.11-slim"
    sandbox_service_account: str = "workspace"
    sandbox_storage_class: str | None = None
    sandbox_storage_size: str = "1Gi"
    local_rag: bool = False
    agentic_memory: bool = True
    memory_async_retrieval: bool = False
    scheduler: bool = False
    session_permission_modes: tuple[
        Literal["default", "explore", "accept_edits", "dont_ask", "bypass"], ...
    ] = ("default", "accept_edits", "explore", "bypass", "dont_ask")
    token_budget: int = Field(default=1_000_000, gt=0)
    team_timeout: int = Field(default=7 * 86400, gt=0)
    team_call_timeout: int = Field(default=180, gt=0)
    team_concurrency: int = Field(default=4, ge=2, le=64)
    multi_bot_member_tokens: int = Field(default=0, ge=0)
    multi_bot_member_calls: int = Field(default=0, ge=0)
    multi_bot_call_timeout: int = Field(default=900, ge=1)
    multi_bot_root_timeout: int = Field(default=0, ge=0)
    multi_bot_knowledge: bool = False
    multi_bot_device_tokens: bool = False
    multi_bot_snapshots: bool = False
    multi_bot_runtime_probe: bool = False
    multi_bot_launchers: dict[Literal["kimi", "codex", "claude"], RuntimeLauncher] = Field(
        default_factory=dict
    )
    multi_bot_cost_alerts: dict[str, float] = Field(default_factory=dict)
    multi_bot_projects: bool = False
    multi_bot_handoff: bool = False
    multi_bot_sharing: bool = False
    multi_bot_channels: bool = False
    multi_bot_meetings: bool = False
    multi_bot_teams: bool = False
    multi_bot_operations: bool = False
    multi_bot_project_concurrency: int = Field(default=4, ge=1, le=64)
    multi_bot_model_concurrency: int = Field(default=4, ge=1, le=64)
    multi_bot_mode: Literal["off", "observe", "on", "drain"] = "off"
    group_mode: Literal["off", "readonly", "on"] = "off"
    group_automations: bool = False
    group_sharing: bool = False
    group_connectors: list[Literal["slack", "github", "linear", "google", "webhook"]] = []
    group_remote: bool = False
    group_relay: bool = True
    group_assignments: bool = True
    group_code_source: Path | None = None
    group_snapshot_bytes: int = Field(default=33554432, gt=0)
    group_owners: list[str] = Field(default_factory=list)
    core_runs: bool = True
    run_max_replies: int = Field(default=16, gt=0)
    run_token_budget: int = Field(default=600_000, gt=0)
    run_auto_extensions: int = Field(default=4, ge=0)
    run_cache_weight: float = Field(default=0.2, ge=0, le=1)
    run_soft_ratio: float = Field(default=0.7, ge=0, le=1)
    run_continuation_limit: int = Field(default=2, ge=0)
    run_timeout: int = Field(default=14400, gt=0)
    # How an ordinary conversation may spend: until delivered, or within the budgets above.
    run_policy: Literal["autonomous", "capped"] = "autonomous"
    # An autonomous run stops asking for progress after this many rounds without new work.
    run_stall_rounds: int = Field(default=3, ge=1)
    # How often an answer cut by the output limit is written on before what exists is returned.
    run_length_continuations: int = Field(default=2, ge=0)
    # Off, the assistant's sessions keep AgentScope's own compression of the record.
    context_engine: bool = True
    # Shares of the input capacity, after the output reserve, where the context engine acts.
    context_trim_ratio: float = Field(default=0.8, gt=0, le=1)
    context_compress_ratio: float = Field(default=0.92, gt=0, le=1)
    context_target_ratio: float = Field(default=0.55, gt=0, le=1)
    context_output_reserve: int = Field(default=8192, ge=0)
    context_margin: int = Field(default=1024, ge=0)
    # A route without a model card is assumed to have at most this window and this output.
    context_unknown_window: int = Field(default=0, ge=0)
    context_unknown_output: int = Field(default=8192, ge=0)
    report_skill_dir: Path | None = None
    report_python: Path | None = None
    ppt_skill_dir: Path | None = None
    ppt_python: Path | None = None
    # JSON object keyed by plugin id, e.g. {"ppt-master": {"skill_dir": ..., "python": ...}}
    plugins: dict[str, PluginSettings] = {}
    download_secret: SecretStr | None = None
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_url: str | None = None
    tenant_claim: str = "tid"
    allowed_origins: list[str] = []
    grants_file: Path | None = None
    mcp_url: str | None = None
    allowed_stdio_commands: list[str] | None = []
    trusted_mcp_annotations: list[str] = []
    mcp_hub: bool = True
    mcp_hub_base_url: str = "https://api.mcp.github.com"
    mcp_hub_token: SecretStr | None = None
    skill_hub: bool = True
    skill_hub_base_url: str = "https://clawhub.ai"
    skill_hub_token: SecretStr | None = None
    hub_timeout: float = Field(default=30, gt=0)
    trace: bool = False

    @model_validator(mode="after")
    def validate_deployment(self):
        if "default" not in self.session_permission_modes:
            raise ValueError("session_permission_modes must include the initial default mode")
        oidc = (self.oidc_issuer, self.oidc_audience, self.oidc_jwks_url)
        if any(oidc) and not all(oidc):
            raise ValueError("configure issuer, audience and JWKS URL together")
        if self.environment == "production":
            if "core_runs" not in self.model_fields_set:
                self.core_runs = False
            if self.local_rag:
                raise ValueError("local_rag requires a single local API process")
            if not all(oidc) or not all(url.startswith("https://") for url in (oidc[0], oidc[2])):
                raise ValueError("production requires HTTPS OIDC configuration")
            if not self.database_url or not self.sql_url.startswith("postgresql+asyncpg://"):
                raise ValueError("production requires PostgreSQL via asyncpg")
            if not self.redis_url or self.workspace == "local":
                raise ValueError("production requires Redis and an isolated workspace backend")
            if not self.download_secret or len(self.download_secret.get_secret_value()) < 32:
                raise ValueError("set a shared download secret of at least 32 characters")
            if "*" in self.allowed_origins:
                raise ValueError("specify individual production UI origins")
        if self.workspace == "local" and self.grants_file:
            raise ValueError("cross-owner sharing requires isolated workspaces")
        if not self.context_target_ratio < self.context_trim_ratio < self.context_compress_ratio:
            raise ValueError("context ratios must satisfy target < trim < compress")
        return self

    @property
    def sql_url(self) -> str:
        if self.database_url:
            return self.database_url.get_secret_value()
        return f"sqlite+aiosqlite:///{self.data_dir.resolve() / 'service.sqlite3'}"
