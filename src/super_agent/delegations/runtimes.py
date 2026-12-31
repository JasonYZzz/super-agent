"""Non-interactive local runtime discovery. Never invoke a model for a version probe."""

import asyncio
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EXECUTABLES = ("codex", "kimi", "claude")


@dataclass(frozen=True)
class Capability:
    runtime: str
    version: str | None = None
    authenticated: bool | None = None
    model: str | None = None
    effort: str | None = None
    tools: frozenset[str] | None = None
    default_only: bool = False
    options: frozenset[str] | None = None

    def blockers(self, model, effort=None, tools=()):
        problems = []
        if not self.version:
            problems.append("runtime_unavailable")
        if self.options is not None:
            required = {
                "codex": {"--model", "--json", "--sandbox"},
                "kimi": {"--model", "--prompt", "--output-format"},
                "claude": {"--model", "--print", "--output-format", "--permission-mode"},
            }
            if not required[self.runtime] <= self.options:
                problems.append("cli_incompatible")
            if effort and "--effort" not in self.options:
                problems.append("effort_unsupported")
        if self.authenticated is not True:
            problems.append(
                "authentication_unknown" if self.authenticated is None else "login_required"
            )
        if not self.model:
            problems.append("model_unverified")
        elif model and self.model != model:
            problems.append("default_only" if self.default_only else "model_mismatch")
        if effort and self.effort != effort:
            problems.append("effort_unverified")
        if tools and (self.tools is None or not set(tools) <= self.tools):
            problems.append("missing_tools")
        return problems


class Probe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    runtime: Literal["codex", "kimi", "claude"]
    model: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._:/-]+$")
    effort: str | None = Field(default=None, max_length=32, pattern=r"^[a-zA-Z0-9_-]+$")
    tools: list[str] = Field(default_factory=list, max_length=64)


async def discover(runtime):
    if runtime not in EXECUTABLES:
        raise ValueError("unsupported runtime")
    path = shutil.which(runtime)
    if not path or not os.path.isabs(path):
        return Capability(runtime)
    with tempfile.TemporaryDirectory() as work:

        async def query(*args):
            proc = await asyncio.create_subprocess_exec(
                path,
                *args,
                cwd=work,
                env={
                    "PATH": os.environ["PATH"],
                    "HOME": work,
                    "XDG_CONFIG_HOME": work,
                    "NO_COLOR": "1",
                    "CI": "1",
                },
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                stdin=asyncio.subprocess.DEVNULL,
            )
            try:
                output, _ = await asyncio.wait_for(proc.communicate(), timeout=8)
                return b"" if proc.returncode else output
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()

        try:
            output = await query("--version")
            help_text = (
                await query("exec", "--help") if runtime == "codex" else await query("--help")
            )
        except (OSError, TimeoutError):
            return Capability(runtime)
    version = re.search(rb"\b\d+\.\d+\.\d+\b", output)
    flags = re.findall(
        r"(?m)^[ \t]*(?:-\w,[ \t]+)?(--[a-z][a-z-]+)\b", help_text.decode(errors="replace")
    )
    return Capability(
        runtime, version.group().decode() if version else None, options=frozenset(flags)
    )


async def preflight(requests):
    names = sorted({item.runtime for item in requests})
    found = await asyncio.gather(*(discover(runtime) for runtime in names))
    by_name = {item.runtime: item for item in found}
    results = []
    for requested in requests:
        item = by_name[requested.runtime]
        results.append(
            {
                "runtime": item.runtime,
                "version": item.version,
                "requested_model": requested.model,
                "actual_model": item.model,
                "authenticated": item.authenticated,
                "blockers": item.blockers(requested.model, requested.effort, requested.tools),
            }
        )
    return results


async def main():
    for item in await asyncio.gather(*(discover(runtime) for runtime in EXECUTABLES)):
        print(item.runtime, item.version or "unknown", ", ".join(item.blockers(None)))


if __name__ == "__main__":
    asyncio.run(main())
