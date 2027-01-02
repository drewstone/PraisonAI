"""
Tangle Compute Provider: cloud sandboxes for managed agents.

Uses the Tangle Sandbox SDK (``tangle-sandbox``).

Requires: ``pip install tangle-sandbox``
Environment: ``TANGLE_API_KEY`` (optional ``TANGLE_BASE_URL`` / ``SANDBOX_BASE_URL``)
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Dict, List

from praisonai_sandbox._tangle import (
    api_key_from,
    base_url_from,
    create_kwargs,
    fs_path,
    is_timeout_error,
    run_sync,
    workdir_for,
)
from praisonai_sandbox.compute._sync_base import SyncComputeProvider

logger = logging.getLogger(__name__)


class TangleCompute(SyncComputeProvider):
    """Tangle cloud sandbox compute provider.

    Satisfies ``ComputeProviderProtocol``. One object provisions many sandboxes.
    """

    def __init__(self, api_key: str = "", base_url: str = "") -> None:
        self._api_key = api_key_from(api_key)
        self._base_url = base_url_from(base_url)
        self._client = None
        self._sandboxes: Dict[str, Dict[str, Any]] = {}

    def _get_client(self):
        if self._client is None:
            try:
                from tangle_sandbox import Sandbox
            except ImportError as exc:
                raise ImportError(
                    "Tangle SDK required. Install with: pip install tangle-sandbox"
                ) from exc
            self._client = Sandbox(api_key=self._api_key, base_url=self._base_url)
        return self._client

    @property
    def provider_name(self) -> str:
        return "tangle"

    @property
    def is_available(self) -> bool:
        return bool(self._api_key)

    def _provision_sync(self, config) -> Any:
        from praisonaiagents.managed.protocols import InstanceInfo, InstanceStatus

        client = self._get_client()
        instance_id = f"tangle_{uuid.uuid4().hex[:12]}"
        idle = getattr(config, "idle_timeout_s", 300) or 300
        kwargs = create_kwargs(
            name=instance_id,
            image=getattr(config, "image", None),
            env=getattr(config, "env", None) or None,
            cpu=getattr(config, "cpu", None),
            memory_mb=getattr(config, "memory_mb", None),
            idle_timeout_s=idle if getattr(config, "auto_shutdown", True) else None,
            networking=getattr(config, "networking", None),
            metadata={
                "praisonai": "compute",
                "praisonai_instance": instance_id,
                **(getattr(config, "metadata", None) or {}),
            },
        )
        sandbox = client.create(**kwargs)
        try:
            workdir = workdir_for(getattr(config, "working_dir", None))
            if workdir not in (".", "/home/agent"):
                import shlex

                run_sync(sandbox, f"mkdir -p {shlex.quote(workdir)}", timeout_s=30)
            if getattr(config, "packages", None):
                self._install_packages_sync(sandbox, config.packages)
            for step in getattr(config, "setup", None) or []:
                run_sync(sandbox, step, cwd=workdir)
        except Exception:
            try:
                sandbox.delete()
            except Exception as exc:
                logger.warning("[tangle_compute] cleanup after failed provision: %s", exc)
            raise

        self._sandboxes[instance_id] = {
            "sandbox": sandbox,
            "sandbox_id": sandbox.id,
            "config": config,
            "created_at": time.time(),
        }
        logger.info("[tangle_compute] provisioned: %s sandbox=%s", instance_id, sandbox.id)
        return InstanceInfo(
            instance_id=instance_id,
            status=InstanceStatus.RUNNING,
            endpoint=f"tangle://{sandbox.id}",
            provider="tangle",
            created_at=time.time(),
        )

    def _execute_sync(self, instance_id: str, command: str, timeout: int) -> Dict[str, Any]:
        info = self._sandboxes.get(instance_id)
        if not info:
            return {"stdout": "", "stderr": "Instance not found", "exit_code": -1}
        sandbox = info["sandbox"]
        workdir = workdir_for(getattr(info.get("config"), "working_dir", None))
        # Protocol default is 300s. 0 or a negative value means untimed.
        timeout_s = None if timeout is None or int(timeout) <= 0 else int(timeout)
        try:
            result = run_sync(sandbox, command, cwd=workdir, timeout_s=timeout_s)
            return {
                "stdout": result.stdout or "",
                "stderr": result.stderr or "",
                "exit_code": result.exit_code,
            }
        except Exception as exc:
            if is_timeout_error(exc):
                return {"stdout": "", "stderr": str(exc), "exit_code": -1, "timed_out": True}
            return {"stdout": "", "stderr": str(exc), "exit_code": -1}

    def _shutdown_sync(self, instance_id: str) -> None:
        info = self._sandboxes.pop(instance_id, None)
        if not info:
            return
        try:
            info["sandbox"].delete()
        except Exception as exc:
            logger.warning("[tangle_compute] shutdown error: %s", exc)
        logger.info("[tangle_compute] shutdown: %s", instance_id)

    def _upload_sync(self, instance_id: str, local_path: str, remote_path: str) -> bool:
        info = self._sandboxes.get(instance_id)
        if not info:
            return False
        try:
            with open(local_path, "rb") as handle:
                content = handle.read()
            info["sandbox"].fs.upload_data(fs_path(remote_path), content)
            return True
        except Exception as exc:
            logger.error("[tangle_compute] upload failed: %s", exc)
            return False

    def _download_sync(self, instance_id: str, remote_path: str, local_path: str) -> bool:
        info = self._sandboxes.get(instance_id)
        if not info:
            return False
        try:
            content = info["sandbox"].fs.download(fs_path(remote_path))
            with open(local_path, "wb") as handle:
                handle.write(content if isinstance(content, bytes) else str(content).encode())
            return True
        except Exception as exc:
            logger.error("[tangle_compute] download failed: %s", exc)
            return False

    def get_status_sync(self, instance_id: str):
        from praisonaiagents.managed.protocols import InstanceInfo, InstanceStatus

        info = self._sandboxes.get(instance_id)
        if not info:
            return InstanceInfo(
                instance_id=instance_id,
                status=InstanceStatus.STOPPED,
                provider="tangle",
            )
        status = InstanceStatus.RUNNING
        try:
            info["sandbox"].refresh()
            value = getattr(getattr(info["sandbox"], "status", None), "value", None)
            if value and value != "running":
                status = InstanceStatus.STOPPED
        except Exception:
            status = InstanceStatus.STOPPED
        return InstanceInfo(
            instance_id=instance_id,
            status=status,
            endpoint=f"tangle://{info['sandbox_id']}",
            provider="tangle",
            created_at=info.get("created_at", 0),
        )

    async def get_status(self, instance_id: str) -> Any:
        return await self._offload(self.get_status_sync, instance_id)

    async def list_instances(self) -> List[Any]:
        from praisonaiagents.managed.protocols import InstanceInfo, InstanceStatus

        result = []
        for iid, info in self._sandboxes.items():
            result.append(
                InstanceInfo(
                    instance_id=iid,
                    status=InstanceStatus.RUNNING,
                    endpoint=f"tangle://{info['sandbox_id']}",
                    provider="tangle",
                    created_at=info.get("created_at", 0),
                )
            )
        return result

    def _install_packages_sync(self, sandbox, packages: Dict[str, list]) -> None:
        pip_pkgs = packages.get("pip", [])
        if pip_pkgs:
            run_sync(sandbox, "python3 -m pip install -q -- " + " ".join(pip_pkgs))
        npm_pkgs = packages.get("npm", [])
        if npm_pkgs:
            run_sync(sandbox, "npm install -g -- " + " ".join(npm_pkgs))
        apt_pkgs = packages.get("apt", [])
        if apt_pkgs:
            # Ordinary sandbox shell has no sudo. Documented path is a private
            # Debian container inside Firecracker via tangle-oci-run.
            logger.warning(
                "[tangle_compute] apt packages are not installed on the sandbox "
                "shell; Tangle documents tangle-oci-run for apt-get inside Firecracker"
            )
