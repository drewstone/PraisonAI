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
