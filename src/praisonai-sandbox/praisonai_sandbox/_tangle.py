"""Shared Tangle Sandbox client helpers.

Uses the published ``tangle-sandbox`` SDK. Create fields and methods match
https://docs.tangle.tools/sandbox/sdk-python and the OpenAPI document at
https://docs.tangle.tools/sandbox-openapi.json.

TODO: Durable coding-agent sessions (``prompt``, ``dispatchPrompt``,
``session``) are documented by Tangle and are not part of PraisonAI's
SandboxProtocol or ComputeProviderProtocol. This module only maps command
and file execution.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

INSTALL_HINT = 'pip install "praisonai-sandbox[tangle]"'
DEFAULT_BASE_URL = "https://sandbox.tangle.tools"
# tangle-sandbox 0.2.1: Python ``box.exec`` waits at most 600s. Longer or
# untimed commands go through ``box.process.spawn``.
EXEC_MAX_WAIT_S = 600
# tangle-sandbox 0.2.1 filesystem calls are limited to this workspace root.
DEFAULT_WORKDIR = "/home/agent"
# PraisonAI's provider-agnostic workdir default. Tangle's workspace is
# ``/home/agent``; an unchanged PraisonAI default maps there.
PRAISONAI_DEFAULT_WORKDIR = "/workspace"
# PraisonAI's provider-agnostic image default. Tangle's catalog default is
# ``universal``; an unchanged PraisonAI default means "use Tangle's default".
_PRAISONAI_DEFAULT_IMAGES = frozenset({"python:3.12-slim", "python:3.11-slim"})


def api_key_from(explicit: str = "") -> str:
    return (explicit or os.environ.get("TANGLE_API_KEY", "")).strip()


def base_url_from(explicit: str = "") -> str:
    return (
        explicit
        or os.environ.get("TANGLE_BASE_URL", "")
        or os.environ.get("SANDBOX_BASE_URL", "")
        or DEFAULT_BASE_URL
    ).rstrip("/")


def sdk_available() -> bool:
    try:
        import importlib.util

        return importlib.util.find_spec("tangle_sandbox") is not None
    except ValueError:
        return True


def is_timeout_error(exc: BaseException) -> bool:
    """True when the SDK raised its own TimeoutError (code TIMEOUT)."""
    code = getattr(exc, "code", None)
    if code == "TIMEOUT":
        return True
    name = type(exc).__name__
    module = type(exc).__module__ or ""
    return name == "TimeoutError" and module.startswith("tangle_sandbox")


def environment_from_image(image: Optional[str]) -> Optional[str]:
    """Map a PraisonAI image string onto Tangle's ``environment`` field.

    Documented values: ``universal``, ``template:<id>``, or a container image
    reference. An unchanged PraisonAI default is left unset so Tangle uses
    its own default environment.
    """
    if not image:
        return None
    if image in _PRAISONAI_DEFAULT_IMAGES:
        return None
    return image


def egress_policy_for(networking: Optional[Dict[str, Any]] = None, network_enabled: Optional[bool] = None):
    """Build an EgressPolicy when the caller asked to cut the network.

    Tangle modes are ``open``, ``strict`` and ``blocked``. Only ``none`` /
    ``network_enabled=False`` is mapped, to ``blocked``. Allow-lists are not
    invented here.
    """
    blocked = False
    if networking and networking.get("type") == "none":
        blocked = True
    if network_enabled is False:
        blocked = True
    if not blocked:
        return None
    from tangle_sandbox import EgressPolicy

    return EgressPolicy(mode="blocked")


def resources_for(cpu: Optional[int] = None, memory_mb: Optional[int] = None):
    if not cpu and not memory_mb:
        return None
    from tangle_sandbox import SandboxResources

    kwargs: Dict[str, Any] = {}
    if cpu:
        kwargs["cpu_cores"] = cpu
    if memory_mb:
        kwargs["memory_mb"] = memory_mb
    return SandboxResources(**kwargs)


def create_kwargs(
    *,
    name: Optional[str] = None,
    image: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
    cpu: Optional[int] = None,
    memory_mb: Optional[int] = None,
    idle_timeout_s: Optional[int] = None,
    networking: Optional[Dict[str, Any]] = None,
    network_enabled: Optional[bool] = None,
    metadata: Optional[Dict[str, Any]] = None,
    runtime: Optional[str] = None,
) -> Dict[str, Any]:
    """Keyword arguments for ``Sandbox.create`` / ``AsyncSandbox.create``.

    ``agent=False`` starts a sandbox without a coding agent, which is what
    command execution needs. Documented in the Python SDK guide.

    ``privilege`` is not a field of ``CreateSandboxOptions`` in
    tangle-sandbox 0.2.1, so it is never sent.
    """
    kwargs: Dict[str, Any] = {"agent": False}
    if name:
        kwargs["name"] = name
    environment = environment_from_image(image)
    if environment:
        kwargs["environment"] = environment
    if env:
        kwargs["env"] = dict(env)
    resources = resources_for(cpu=cpu, memory_mb=memory_mb)
    if resources is not None:
        kwargs["resources"] = resources
    if idle_timeout_s:
        kwargs["idle_timeout_seconds"] = int(idle_timeout_s)
        # Idle timeout stops the sandbox and keeps the disk. Delete stopped
        # sandboxes after the same window so a crash cannot leave them billed
        # as stored disks. Documented as ``delete_after_stopped_seconds``.
        kwargs["delete_after_stopped_seconds"] = int(idle_timeout_s)
    policy = None
    try:
        policy = egress_policy_for(networking=networking, network_enabled=network_enabled)
    except ImportError:
        policy = None
    if policy is not None:
        kwargs["egress_policy"] = policy
    if metadata:
        kwargs["metadata"] = dict(metadata)
    chosen_runtime = runtime or (metadata or {}).get("tangle_runtime")
    if chosen_runtime:
        kwargs["runtime"] = chosen_runtime
    return kwargs


def file_entry_path(entry: Any, directory: str) -> str:
    path = getattr(entry, "path", None)
    if path:
        return str(path)
    name = getattr(entry, "name", None) or str(entry)
    if directory in ("", ".", "/"):
        return str(name)
    return f"{directory.rstrip('/')}/{name}"


def workdir_for(working_dir: Optional[str]) -> str:
    """Map PraisonAI's default workdir onto Tangle's ``/home/agent`` workspace."""
    if not working_dir or working_dir in (".", PRAISONAI_DEFAULT_WORKDIR, DEFAULT_WORKDIR):
        return DEFAULT_WORKDIR
    return working_dir


def fs_path(path: Optional[str]) -> str:
    """Map a PraisonAI path onto a filesystem path tangle-sandbox 0.2.1 accepts.

    Filesystem calls are limited to ``/home/agent``. Relative paths, ``/``,
    and the PraisonAI default ``/workspace`` prefix resolve under that root.
    """
    if not path or path in (".", "/", PRAISONAI_DEFAULT_WORKDIR):
        return DEFAULT_WORKDIR
    if path.startswith(PRAISONAI_DEFAULT_WORKDIR + "/"):
        return DEFAULT_WORKDIR + path[len(PRAISONAI_DEFAULT_WORKDIR) :]
    if path.startswith(DEFAULT_WORKDIR):
        return path
    if not path.startswith("/"):
        return f"{DEFAULT_WORKDIR}/{path.lstrip('./')}"
    return path


def timeout_seconds_for(timeout: Optional[float]) -> Optional[float]:
    """Return a positive timeout, or None when the command is untimed."""
    if timeout is None:
        return None
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return value


def needs_spawn(timeout_s: Optional[float]) -> bool:
    """True when ``box.exec`` cannot wait for this command on SDK 0.2.1."""
    resolved = timeout_seconds_for(timeout_s)
    return resolved is None or resolved > EXEC_MAX_WAIT_S


def _collect_log_text(entries) -> tuple[str, str]:
    stdout: list[str] = []
    stderr: list[str] = []
    for entry in entries:
        kind = getattr(entry, "type", None)
        data = getattr(entry, "data", "") or ""
        if kind == "stdout":
            stdout.append(data)
        elif kind == "stderr":
            stderr.append(data)
    return "".join(stdout), "".join(stderr)


class CommandResult:
    """Minimal exec-shaped result used by both ``exec`` and ``process.spawn``."""

    def __init__(self, stdout: str = "", stderr: str = "", exit_code: int = 0):
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code


async def run_async(
    sandbox: Any,
    command: str,
    *,
    cwd: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
    timeout_s: Optional[float] = None,
) -> Any:
    """Run ``command`` with ``exec`` or ``process.spawn`` as SDK 0.2.1 requires."""
    resolved = timeout_seconds_for(timeout_s)
    spawn_kwargs: Dict[str, Any] = {}
    if cwd:
        spawn_kwargs["cwd"] = cwd
    if env:
        spawn_kwargs["env"] = env
    if needs_spawn(resolved):
        if resolved is not None:
            spawn_kwargs["timeout_ms"] = max(int(resolved), 1) * 1000
        proc = await sandbox.process.spawn(command, **spawn_kwargs)
        stdout_parts: list[str] = []
        stderr_parts: list[str] = []
        async for entry in proc.logs():
            kind = getattr(entry, "type", None)
            data = getattr(entry, "data", "") or ""
            if kind == "stdout":
                stdout_parts.append(data)
            elif kind == "stderr":
                stderr_parts.append(data)
        exit_code = await proc.wait()
        return CommandResult("".join(stdout_parts), "".join(stderr_parts), int(exit_code or 0))
    timeout_ms = max(int(resolved or 1), 1) * 1000
    return await sandbox.exec(command, timeout_ms=timeout_ms, **spawn_kwargs)


def run_sync(
    sandbox: Any,
    command: str,
    *,
    cwd: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
    timeout_s: Optional[float] = None,
) -> Any:
    """Synchronous twin of :func:`run_async`."""
    resolved = timeout_seconds_for(timeout_s)
    spawn_kwargs: Dict[str, Any] = {}
    if cwd:
        spawn_kwargs["cwd"] = cwd
    if env:
        spawn_kwargs["env"] = env
    if needs_spawn(resolved):
        if resolved is not None:
            spawn_kwargs["timeout_ms"] = max(int(resolved), 1) * 1000
        proc = sandbox.process.spawn(command, **spawn_kwargs)
        stdout, stderr = _collect_log_text(proc.logs())
        exit_code = proc.wait()
        return CommandResult(stdout, stderr, int(exit_code or 0))
    timeout_ms = max(int(resolved or 1), 1) * 1000
    return sandbox.exec(command, timeout_ms=timeout_ms, **spawn_kwargs)
