"""Interactive plugins: server-owned tools whose user interface is a card in the browser.

A plugin pairs a skill directory with tools the model may call. Its interactive tools are
external tools: calling one parks the reply until the browser returns a result. The card
reaches the skill only through the bridge here, one command per request, so every receipt
still comes from the skill's own validation.
"""

import asyncio
import hashlib
import json
import os
import re
from functools import cached_property
from pathlib import Path

from agentscope.middleware import MiddlewareBase
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool, ToolBase

from .run_files import EXCLUDED

HOST = "super-agent"
MISSING_MODULE = re.compile(r"No module named '([^']+)'")
# Codes that mean the plugin, its runtime or the project cannot be reached here; the model
# then follows the skill's browser-page branch instead of a card.
ENVIRONMENTAL = frozenset(
    {
        "skill_not_found",
        "python_not_found",
        "python_missing_deps",
        "python_failed",
        "bad_project",
        "project_outside_workspace",
        "NO_PROVIDER",
    }
)


class ToolError(Exception):
    """A request the host refuses before it reaches the skill. ``message`` is shown to the user."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class BridgeError(Exception):
    """A skill command that was refused or could not run, in the skill's own words."""

    def __init__(self, code, message, status=500, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details

    @property
    def refused(self):
        """A deliberate refusal the user can fix on the card."""
        return self.code in {"rejected", "selection"}


def failure(error, plugin=None):
    """What a plugin tool returns when it could not do its work."""
    code = getattr(error, "code", None) or "error"
    environmental = code in ENVIRONMENTAL
    return {
        "status": "error",
        "error": {"code": code, "message": getattr(error, "message", None) or str(error)},
        "fallback": "page" if environmental and plugin else None,
        "note": plugin.page_fallback if environmental and plugin else None,
    }


def skill_digest(source):
    """Content digest of a registered skill directory, with the same exclusions as a snapshot."""
    digest = hashlib.sha256()
    for parent, dirs, files in os.walk(source, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED)
        for name in sorted(files):
            if (
                name in EXCLUDED
                or name == ".env"
                or name.startswith(".env.")
                or name.endswith(".pyc")
            ):
                continue
            path = Path(parent, name)
            digest.update(path.relative_to(source).as_posix().encode() + b"\0")
            with path.open("rb") as file:
                for chunk in iter(lambda: file.read(1 << 20), b""):
                    digest.update(chunk)
    return digest.hexdigest()


def resolve_project(raw, root):
    """A project lives inside the session workspace, normally under its `projects/` folder."""
    if not isinstance(raw, str) or not raw.strip():
        raise ToolError("bad_project", "project 是必填的：填项目目录，例如 projects/q4-review。")
    root = Path(root).resolve()
    given = Path(raw.strip()).expanduser()
    project = (given if given.is_absolute() else root / given).resolve()
    if project == root or not project.is_relative_to(root):
        raise ToolError(
            "project_outside_workspace",
            f"项目目录不在当前会话工作目录内：{raw.strip()}。请使用本会话创建的项目。",
        )
    return project


async def invoke(ws, plugin, request, timeout=180.0):
    """Run one skill command where the session's files are and return its data.

    The protocol is the skill's own: the request on stdin, one JSON line on stdout, exit 0
    when served, 3 when refused and 1 on a crash. A plugin needs a local workspace, so its
    skill runs on the host where that workspace is.
    """
    payload = json.dumps(plugin.prepare(request), ensure_ascii=False).encode("utf-8")
    try:
        process = await asyncio.create_subprocess_exec(
            str(plugin.python),
            "-X",
            "utf8",
            "-B",
            str(plugin.cli),
            cwd=ws.workdir,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, **plugin.environment()},
        )
    except OSError as exc:
        raise BridgeError(
            "python_not_found", f"找不到插件 {plugin.id} 的 Python 解释器：{exc}"
        ) from exc
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(payload), timeout)
    except TimeoutError:
        process.kill()
        await process.communicate()
        raise BridgeError(
            "timeout", f"技能命令 {request.get('cmd')} 超时（{int(timeout)} 秒）", 504
        ) from None
    stderr = stderr.decode("utf-8", "replace").strip()
    lines = [line for line in stdout.decode("utf-8", "replace").splitlines() if line.strip()]
    response = None
    if len(lines) == 1:
        try:
            parsed = json.loads(lines[0])
            response = parsed if isinstance(parsed, dict) else None
        except ValueError:
            response = None
    if response is None:
        missing = MISSING_MODULE.search(stderr)
        if missing:
            raise BridgeError(
                "python_missing_deps",
                f"Python 环境 {plugin.python} 缺少技能依赖（{missing[1]}）。"
                "请在运行环境里执行 pip install -r requirements.txt。",
            )
        raise BridgeError(
            "python_failed",
            f"技能命令没有返回结果（退出码 {process.returncode}）：{stderr[-400:]}",
        )
    if response.get("ok"):
        return response.get("data")
    error = response.get("error") or {}
    details = error.get("details")
    raise BridgeError(
        error.get("code") or "refused",
        error.get("message") or "技能拒绝了这次请求",
        error.get("status") or 400,
        details if isinstance(details, dict) else None,
    )


class CardTool:
    """A tool the model opens and the user answers on a card."""

    def __init__(self, name, description, properties, required=(), commands=()):
        self.name = name
        self.description = description
        self.properties = properties
        self.required = tuple(required)
        self.commands = frozenset(commands)

    def schema(self):
        return {
            "type": "object",
            "properties": self.properties,
            "required": list(self.required),
            "additionalProperties": False,
        }


class ServerTool:
    """A tool that runs a skill command here and now, with no card."""

    def __init__(self, name, description, model, command, result, *, read_only, timeout=180.0):
        self.name = name
        self.description = description
        self.model = model
        self.command = command
        self.result = result
        self.read_only = read_only
        self.timeout = timeout


class PluginExternalTool(ToolBase):
    """A tool the browser answers through a card: the reply parks until the card returns."""

    is_external_tool = True
    is_concurrency_safe = False
    is_read_only = False

    def __init__(self, card):
        super().__init__()
        self.name = card.name
        self.description = card.description
        self.input_schema = card.schema()

    async def check_permissions(self, tool_input, context):
        """Opening a card is always allowed: the card is where the user decides."""
        return PermissionDecision(
            behavior=PermissionBehavior.ALLOW,
            message=f"Plugin tool '{self.name}' opens a card for the user.",
            decision_reason="The user answers on the card; nothing runs before that.",
        )


class Plugin:
    """Base class of an interactive plugin. One instance serves the whole service."""

    id = ""
    host = HOST
    summary = ""
    page_fallback = ""
    # File extensions a card may download from the session workspace, such as a finished deck.
    downloads = ()
    # Card commands that begin a timed round: the call's clock starts from the last one served.
    clock_commands = ()

    def __init__(self, skill_dir, python):
        self.skill_dir = Path(skill_dir)
        self.python = Path(python)
        self.cli = self.skill_dir / "scripts" / "surface" / "cli.py"

    def problems(self):
        """Why this plugin cannot serve, or None when its skill and interpreter are in place."""
        skill_dir, python = self.skill_dir, self.python
        for missing, path in (
            (not skill_dir.is_dir(), skill_dir),
            (not (skill_dir / "SKILL.md").is_file(), skill_dir / "SKILL.md"),
            (not self.cli.is_file(), self.cli),
            (not python.is_file(), python),
        ):
            if missing:
                return f"插件 {self.id}：无法读取 {path}"
        return None

    @cached_property
    def digest(self):
        return skill_digest(self.skill_dir)

    @cached_property
    def markdown(self):
        """The skill's entry as the model reads it: the host's note, then the body of SKILL.md."""
        raw = (self.skill_dir / "SKILL.md").read_text(encoding="utf-8")
        front = re.match(r"---\n.*?\n---\s*", raw, re.DOTALL)
        return self.note() + "\n\n" + (raw[front.end() :] if front else raw)

    def note(self):
        """What the model must know about this host before it follows the skill."""
        return ""

    def environment(self):
        return {}

    def prepare(self, request):
        return request

    def card_tools(self):
        return ()

    def server_tools(self):
        return ()

    @property
    def browser_commands(self):
        """The surface commands a card may call; everything else stays with the model's tools."""
        return frozenset(command for card in self.card_tools() for command in card.commands)

    def card_tool(self, name):
        return next((card for card in self.card_tools() if card.name == name), None)

    def wait_budget(self, name, arguments):
        """Seconds a parked call waits by itself, or None when only the user can end it."""

    def timeout(self, name, arguments):
        """What a call returns when its own time ran out and nobody had answered."""
        return {"status": "skipped", "reason": "timeout", "continue": True}

    def compact(self, history):
        """A few lines that let the model resume this plugin's work once its receipts have
        left the model window. ``history`` is what its tools were asked and answered, oldest
        first, as ``(tool, arguments, result, state)``."""
        return

    def offer(self):
        """How the model is told this plugin exists, before it has loaded the skill."""
        tools = "、".join(
            [
                *(card.name for card in self.card_tools()),
                *(tool.name for tool in self.server_tools()),
            ]
        )
        return (
            f"可用的交互式插件：{self.id}（{self.summary}）。"
            f'用户的要求属于它的范围时，先用 load_skill("{self.id}") 读取它的技能说明并照着执行，'
            f"不要凭经验另做一套；它的工具是 {tools}。"
        )

    def opens(self, parts):
        """Which workspace files a card may fetch: this plugin's downloads outside hidden folders."""
        return (
            bool(parts)
            and parts[-1].endswith(tuple(self.downloads))
            and not any(part.startswith(".") for part in parts)
        )

    async def surface(self, ws, command, args):
        return await invoke(ws, self, {**args, "cmd": command})

    def decorate(self, command, data, ws, run_request=None):
        """Add what only this host knows to a command's answer, before the card reads it."""

    async def served(self, ws, command, request, data):
        """Called after a card's command was served, while the call is still parked."""


def load_plugins(cfg):
    """Read the operator's plugin registration; a plugin that cannot serve stops the service."""
    if not cfg.plugins:
        return {}
    if cfg.workspace != "local":
        raise ValueError("交互式插件需要本地工作区（HARNESS_WORKSPACE=local）")
    from .ppt_master import PptMaster

    types = {PptMaster.id: PptMaster}
    plugins = {}
    for plugin_id, settings in sorted(cfg.plugins.items()):
        try:
            type_ = types[plugin_id]
        except KeyError:
            raise ValueError(f"未知的交互式插件：{plugin_id}") from None
        plugin = type_(settings.skill_dir.expanduser(), settings.python.expanduser())
        problem = plugin.problems()
        if problem:
            raise ValueError(problem)
        plugins[plugin_id] = plugin
    return plugins


class PluginTools(MiddlewareBase):
    """The plugin tools of one conversation reply."""

    def __init__(self, plugins, workspace):
        self.plugins = plugins
        self.ws = workspace

    async def list_tools(self):
        tools = []
        allow = PermissionDecision(behavior=PermissionBehavior.ALLOW, message="Plugin tool")
        for plugin in self.plugins.values():
            tools.extend(PluginExternalTool(card) for card in plugin.card_tools())
            for server in plugin.server_tools():
                tools.append(
                    FunctionTool(
                        self.serve(plugin, server),
                        name=server.name,
                        description=server.description,
                        input_schema=server.model,
                        is_concurrency_safe=False,
                        is_read_only=server.read_only,
                        permission=allow,
                    )
                )
        return tools

    def serve(self, plugin, server):
        async def run(**kwargs):
            arguments = server.model(**kwargs).model_dump()
            try:
                arguments["project"] = str(resolve_project(arguments["project"], self.ws.workdir))
                data = await invoke(
                    self.ws, plugin, {"cmd": server.command, **arguments}, timeout=server.timeout
                )
            except (ToolError, BridgeError) as exc:
                return json.dumps(failure(exc, plugin), ensure_ascii=False)
            return json.dumps(server.result(arguments, data), ensure_ascii=False)

        return run
