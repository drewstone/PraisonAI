"""
Tangle Sandbox implementation for PraisonAI.

Runs commands in a Tangle cloud sandbox through the ``tangle-sandbox`` SDK.

Requires:
    - pip install praisonai-sandbox[tangle]
    - TANGLE_API_KEY
"""

from __future__ import annotations

import logging
import os
import shlex
import time
import uuid
from typing import Any, Dict, List, Optional, Union

from praisonaiagents.sandbox import (
    ResourceLimits,
    SandboxConfig,
    SandboxResult,
    SandboxStatus,
)

from ._tangle import (
    INSTALL_HINT,
    api_key_from,
    base_url_from,
    create_kwargs,
    file_entry_path,
    fs_path,
    is_timeout_error,
    run_async,
    sdk_available,
    workdir_for,
)

logger = logging.getLogger(__name__)

_IDLE_LIFETIME = 300


class TangleSandbox:
    """Tangle cloud sandbox for isolated code execution.

    Example:
        import os
        from praisonai_sandbox import TangleSandbox

        os.environ["TANGLE_API_KEY"] = "sk-tan-..."
        sandbox = TangleSandbox()
        result = await sandbox.execute("print('Hello, World!')")
        print(result.stdout)
    """

    def __init__(
        self,
        config: Optional[SandboxConfig] = None,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        self.config = config or SandboxConfig(sandbox_type="tangle")
        from ._enforce import require_remote_enforceable

        require_remote_enforceable("TangleSandbox", self.config)
        self._api_key = api_key_from(api_key or "")
        self._base_url = base_url_from(base_url or "")
        self._client = None
        self._sandbox = None
        self._is_running = False

    @property
    def is_available(self) -> bool:
        return bool(self._api_key) and sdk_available()

    @property
    def sandbox_type(self) -> str:
        return "tangle"

    async def start(self) -> None:
        if self._is_running:
            return
        if not self.is_available:
            raise RuntimeError(
                "Tangle is not available. Install tangle-sandbox and set "
                f"TANGLE_API_KEY. {INSTALL_HINT}"
            )
        try:
            from tangle_sandbox import AsyncSandbox
        except ImportError as exc:
            raise ImportError(
                "tangle-sandbox not installed. Install with: pip install tangle-sandbox"
            ) from exc

        self._client = AsyncSandbox(api_key=self._api_key, base_url=self._base_url)
        limits = self.config.resource_limits
        kwargs = create_kwargs(
            name=f"praisonai-{uuid.uuid4().hex[:8]}",
            image=self.config.image,
            env=self.config.env or None,
            memory_mb=limits.memory_mb or None,
            idle_timeout_s=_IDLE_LIFETIME,
            # ResourceLimits.network_enabled defaults to False. Remote backends
            # do not apply that default as a network cut; only an explicit
            # metadata flag does.
            network_enabled=(
                False
                if (self.config.metadata or {}).get("tangle_egress") == "blocked"
                else None
            ),
            metadata={"praisonai": "sandbox", **(self.config.metadata or {})},
            runtime=(self.config.metadata or {}).get("tangle_runtime"),
        )
        try:
            self._sandbox = await self._client.create(**kwargs)
            workdir = workdir_for(self.config.working_dir)
            if workdir not in (".", "/home/agent"):
                await run_async(
                    self._sandbox,
                    f"mkdir -p {shlex.quote(workdir)}",
                    timeout_s=30,
                )
        except Exception:
            await self.stop()
            raise
        self._is_running = True
        logger.info("Tangle sandbox initialized")

    async def stop(self) -> None:
        if not self._is_running and self._client is None:
            return
        if self._sandbox is not None:
            try:
                await self._sandbox.delete()
            except Exception as exc:
                logger.warning("Failed to delete Tangle sandbox: %s", exc)
            self._sandbox = None
        if self._client is not None:
            try:
                await self._client.close()
            except Exception as exc:
                logger.warning("Failed to close Tangle client: %s", exc)
            self._client = None
        self._is_running = False
        logger.info("Tangle sandbox stopped")

    async def execute(
        self,
        code: str,
        language: str = "python",
        limits: Optional[ResourceLimits] = None,
        env: Optional[Dict[str, str]] = None,
        working_dir: Optional[str] = None,
    ) -> SandboxResult:
        if not self._is_running:
            await self.start()

        limits = limits or self.config.resource_limits
        if language == "bash":
            command = code
        else:
            command = f"python3 -c {shlex.quote(code)}"
        return await self._run_command(
            command,
            limits=limits,
            env=env,
            working_dir=workdir_for(working_dir or self.config.working_dir),
            execution_id=str(uuid.uuid4()),
            started_at=time.time(),
        )

    async def run_command(
        self,
        command: Union[str, List[str]],
        limits: Optional[ResourceLimits] = None,
        env: Optional[Dict[str, str]] = None,
        working_dir: Optional[str] = None,
    ) -> SandboxResult:
        if not self._is_running:
            await self.start()
        if isinstance(command, list):
            command = shlex.join(command)
        limits = limits or self.config.resource_limits
        return await self._run_command(
            command,
            limits=limits,
            env=env,
            working_dir=workdir_for(working_dir or self.config.working_dir),
            execution_id=str(uuid.uuid4()),
            started_at=time.time(),
        )

    async def _run_command(
        self,
        command: str,
        *,
        limits: ResourceLimits,
        env: Optional[Dict[str, str]],
        working_dir: Optional[str],
        execution_id: str,
        started_at: float,
    ) -> SandboxResult:
        try:
            result = await run_async(
                self._sandbox,
                command,
                cwd=working_dir,
                env=env,
                timeout_s=limits.timeout_seconds,
            )
            status = (
                SandboxStatus.COMPLETED if result.exit_code == 0 else SandboxStatus.FAILED
            )
            # Python SDK merges stderr into stdout; stderr is empty.
            return SandboxResult(
                execution_id=execution_id,
                status=status,
                exit_code=result.exit_code,
                stdout=result.stdout or "",
                stderr=result.stderr or "",
                duration_seconds=time.time() - started_at,
                started_at=started_at,
                completed_at=time.time(),
            )
        except Exception as exc:
            error = str(exc)
            status = SandboxStatus.TIMEOUT if is_timeout_error(exc) else SandboxStatus.FAILED
            return SandboxResult(
                execution_id=execution_id,
                status=status,
                error=error,
                duration_seconds=time.time() - started_at,
                started_at=started_at,
                completed_at=time.time(),
            )

    async def execute_file(
        self,
        file_path: str,
        args: Optional[List[str]] = None,
        limits: Optional[ResourceLimits] = None,
        env: Optional[Dict[str, str]] = None,
    ) -> SandboxResult:
        try:
            with open(file_path, "r") as handle:
                code = handle.read()
        except OSError as exc:
            return SandboxResult(
                execution_id=str(uuid.uuid4()),
                status=SandboxStatus.FAILED,
                error=f"Could not read {file_path}: {exc}",
            )

        from ._shell import is_shell_script

        language = "bash" if is_shell_script(file_path) else "python"
        if args:
            remote_path = f"/home/agent/{uuid.uuid4().hex}_{os.path.basename(file_path)}"
            if not await self.write_file(remote_path, code):
                return SandboxResult(
                    execution_id=str(uuid.uuid4()),
                    status=SandboxStatus.FAILED,
                    error=f"Could not upload {file_path} to sandbox",
                )
            interpreter = "bash" if language == "bash" else "python3"
            return await self.run_command(
                [interpreter, remote_path, *list(args)], limits=limits, env=env
            )
        return await self.execute(code, language=language, limits=limits, env=env)

    async def write_file(self, path: str, content: Union[str, bytes]) -> bool:
        if not self._is_running:
            await self.start()
        remote = fs_path(path)
        try:
            if isinstance(content, bytes):
                await self._sandbox.fs.upload_data(remote, content)
            else:
                await self._sandbox.write(remote, content)
            return True
        except Exception as exc:
            logger.error("Failed to write file %s: %s", path, exc)
            return False

    async def read_file(self, path: str) -> Optional[Union[str, bytes]]:
        if not self._is_running:
            await self.start()
        remote = fs_path(path)
        try:
            data = await self._sandbox.fs.download(remote)
            if isinstance(data, bytes):
                try:
                    return data.decode("utf-8")
                except UnicodeDecodeError:
                    return data
            return data
        except Exception as exc:
            logger.warning("Failed to read file %s: %s", path, exc)
            return None

    async def list_files(self, path: str = "/") -> List[str]:
        if not self._is_running:
            await self.start()
        remote = fs_path(path)
        try:
            entries = await self._sandbox.fs.list(remote)
            return [file_entry_path(entry, remote) for entry in entries]
        except Exception:
            return []

    def get_status(self) -> Dict[str, Any]:
        return {
            "available": self.is_available,
            "type": self.sandbox_type,
            "running": self._is_running,
            "api_key_set": bool(self._api_key),
            "sandbox_id": getattr(self._sandbox, "id", None),
        }

    async def cleanup(self) -> None:
        await self.stop()

    async def reset(self) -> None:
        await self.stop()
        await self.start()
