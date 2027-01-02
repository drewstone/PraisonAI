"""Unit tests for the Tangle sandbox and compute providers."""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from praisonai_sandbox._tangle import (
    create_kwargs,
    environment_from_image,
    fs_path,
    needs_spawn,
    workdir_for,
)
from praisonai_sandbox.compute.tangle import TangleCompute
from praisonai_sandbox.tangle import TangleSandbox
from praisonaiagents.managed.protocols import ComputeConfig
from praisonaiagents.sandbox import ResourceLimits, SandboxStatus


def _exec_result(stdout="", stderr="", exit_code=0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, exit_code=exit_code)


class TestTangleHelpers:
    def test_default_image_is_left_unset(self):
        assert environment_from_image("python:3.12-slim") is None
        assert environment_from_image("universal") == "universal"
        assert environment_from_image("node:24-alpine") == "node:24-alpine"

    def test_create_kwargs_use_documented_fields(self):
        kwargs = create_kwargs(
            name="job",
            image="universal",
            env={"A": "1"},
            cpu=2,
            memory_mb=4096,
            idle_timeout_s=120,
            networking={"type": "none"},
            runtime="firecracker",
        )
        assert kwargs["agent"] is False
        assert kwargs["name"] == "job"
        assert kwargs["environment"] == "universal"
        assert kwargs["env"] == {"A": "1"}
        assert kwargs["idle_timeout_seconds"] == 120
        assert kwargs["delete_after_stopped_seconds"] == 120
        assert kwargs["runtime"] == "firecracker"
        assert kwargs["resources"].cpu_cores == 2
        assert kwargs["resources"].memory_mb == 4096
        assert kwargs["egress_policy"].mode == "blocked"
        assert "privilege" not in kwargs

    def test_default_workdir_is_home_agent(self):
        assert workdir_for("/workspace") == "/home/agent"
        assert workdir_for("/home/agent") == "/home/agent"
        assert workdir_for("/opt/job") == "/opt/job"

    def test_fs_paths_stay_under_home_agent(self):
        assert fs_path("/workspace/a.txt") == "/home/agent/a.txt"
        assert fs_path("/") == "/home/agent"
        assert fs_path("notes.md") == "/home/agent/notes.md"

    def test_long_or_untimed_commands_use_spawn(self):
        assert needs_spawn(60) is False
        assert needs_spawn(600) is False
        assert needs_spawn(601) is True
        assert needs_spawn(0) is True
        assert needs_spawn(None) is True


class _AsyncLogs:
    def __init__(self, entries):
        self._entries = list(entries)

    def __aiter__(self):
        self._iter = iter(self._entries)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration


class TestTangleSandbox:
    def test_init_defaults(self):
        sandbox = TangleSandbox()
        assert sandbox.sandbox_type == "tangle"
        assert not sandbox._is_running

    def test_is_available_without_key(self):
        with patch.dict(os.environ, {}, clear=True):
            assert TangleSandbox().is_available is False

    @patch.dict(os.environ, {"TANGLE_API_KEY": "sk-tan-test"})
    def test_is_available_with_key_and_sdk(self):
        assert TangleSandbox().is_available is True

    @pytest.mark.asyncio
    async def test_start_not_available(self):
        sandbox = TangleSandbox()
        with patch("praisonai_sandbox.tangle.TangleSandbox.is_available", False):
            with pytest.raises(RuntimeError, match="Tangle is not available"):
                await sandbox.start()

    @pytest.mark.asyncio
    @patch.dict(os.environ, {"TANGLE_API_KEY": "sk-tan-test"})
    async def test_start_creates_agentless_sandbox(self):
        sandbox = TangleSandbox()
        box = AsyncMock()
        box.exec = AsyncMock(return_value=_exec_result())
        client = MagicMock()
        client.create = AsyncMock(return_value=box)
        client.close = AsyncMock()

        with patch("tangle_sandbox.AsyncSandbox", return_value=client) as ctor:
            await sandbox.start()

        ctor.assert_called_once()
        kwargs = client.create.await_args.kwargs
        assert kwargs["agent"] is False
        assert "privilege" not in kwargs
        box.exec.assert_not_awaited()
        assert sandbox._is_running
        assert sandbox._sandbox is box

    @pytest.mark.asyncio
    @patch.dict(os.environ, {"TANGLE_API_KEY": "sk-tan-test"})
    async def test_start_deletes_sandbox_when_workdir_setup_fails(self):
        from praisonaiagents.sandbox import SandboxConfig

        sandbox = TangleSandbox(config=SandboxConfig(sandbox_type="tangle", working_dir="/opt/job"))
        box = AsyncMock()
        box.exec = AsyncMock(side_effect=RuntimeError("mkdir failed"))
        box.delete = AsyncMock()
        client = MagicMock()
        client.create = AsyncMock(return_value=box)
        client.close = AsyncMock()

        with patch("tangle_sandbox.AsyncSandbox", return_value=client):
            with pytest.raises(RuntimeError, match="mkdir failed"):
                await sandbox.start()

        box.delete.assert_awaited_once()
        client.close.assert_awaited_once()
        assert not sandbox._is_running
        assert sandbox._sandbox is None

    @pytest.mark.asyncio
    async def test_execute_python(self):
        sandbox = TangleSandbox()
        sandbox._is_running = True
        box = AsyncMock()
        box.exec = AsyncMock(return_value=_exec_result(stdout="tangle-ok\n"))
        sandbox._sandbox = box

        result = await sandbox.execute("print('tangle-ok')", language="python")
        assert result.status == SandboxStatus.COMPLETED
        assert "tangle-ok" in result.stdout
        command = box.exec.await_args.args[0]
        assert command.startswith("python3 -c ")

    @pytest.mark.asyncio
    async def test_failing_command_keeps_exit_code(self):
        sandbox = TangleSandbox()
        sandbox._is_running = True
        box = AsyncMock()
        box.exec = AsyncMock(return_value=_exec_result(stdout="nope\n", exit_code=3))
        sandbox._sandbox = box

        result = await sandbox.run_command("false")
        assert result.status == SandboxStatus.FAILED
        assert result.exit_code == 3

    @pytest.mark.asyncio
    async def test_timeout_uses_sdk_timeout_error(self):
        sandbox = TangleSandbox()
        sandbox._is_running = True
        box = AsyncMock()

        class TimeoutError(Exception):
            code = "TIMEOUT"

        TimeoutError.__module__ = "tangle_sandbox.errors"
        box.exec = AsyncMock(side_effect=TimeoutError("command timed out"))
        sandbox._sandbox = box

        result = await sandbox.run_command("sleep 100", limits=ResourceLimits(timeout_seconds=1))
        assert result.status == SandboxStatus.TIMEOUT

    @pytest.mark.asyncio
    async def test_long_command_uses_process_spawn(self):
        sandbox = TangleSandbox()
        sandbox._is_running = True
        box = AsyncMock()
        proc = AsyncMock()
        proc.logs = lambda: _AsyncLogs([SimpleNamespace(type="stdout", data="done\n")])
        proc.wait = AsyncMock(return_value=0)
        box.process.spawn = AsyncMock(return_value=proc)
        sandbox._sandbox = box

        result = await sandbox.run_command(
            "sleep 700", limits=ResourceLimits(timeout_seconds=700)
        )
        assert result.status == SandboxStatus.COMPLETED
        assert "done" in result.stdout
        box.exec.assert_not_awaited()
        box.process.spawn.assert_awaited_once()
        assert box.process.spawn.await_args.kwargs["timeout_ms"] == 700000
        assert box.process.spawn.await_args.kwargs["cwd"] == "/home/agent"

    @pytest.mark.asyncio
    async def test_files(self):
        sandbox = TangleSandbox()
        sandbox._is_running = True
        box = AsyncMock()
        box.write = AsyncMock()
        box.fs = MagicMock()
        box.fs.upload_data = AsyncMock()
        box.fs.download = AsyncMock(return_value=b"hello")
        box.fs.list = AsyncMock(
            return_value=[SimpleNamespace(path="/home/agent/a.txt", name="a.txt")]
        )
        sandbox._sandbox = box

        assert await sandbox.write_file("/workspace/a.txt", "hello") is True
        box.write.assert_awaited_once_with("/home/agent/a.txt", "hello")
        assert await sandbox.write_file("/workspace/a.bin", b"\x00\x01") is True
        box.fs.upload_data.assert_awaited()
        assert await sandbox.read_file("/workspace/a.txt") == "hello"
        assert await sandbox.list_files("/workspace") == ["/home/agent/a.txt"]

    @pytest.mark.asyncio
    async def test_stop_deletes_sandbox(self):
        sandbox = TangleSandbox()
        box = AsyncMock()
        client = AsyncMock()
        sandbox._sandbox = box
        sandbox._client = client
        sandbox._is_running = True

        await sandbox.stop()
        box.delete.assert_awaited_once()
        client.close.assert_awaited_once()
        assert not sandbox._is_running

    def test_get_status(self):
        with patch.dict(os.environ, {"TANGLE_API_KEY": "sk-tan-test"}):
            status = TangleSandbox().get_status()
        assert status["type"] == "tangle"
        assert status["api_key_set"] is True
        assert status["running"] is False


class TestTangleCompute:
    def test_unavailable_without_key(self):
        with patch.dict(os.environ, {}, clear=True):
            assert TangleCompute().is_available is False

    def test_provision_execute_shutdown(self):
        compute = TangleCompute(api_key="sk-tan-test")
        sandbox = MagicMock()
        sandbox.id = "sbx_1"
        sandbox.exec.return_value = _exec_result(stdout="4\n")
        sandbox.fs.upload_data = MagicMock()
        sandbox.fs.download = MagicMock(return_value=b"file")
        client = MagicMock()
        client.create.return_value = sandbox
        compute._client = client

        info = compute._provision_sync(
            ComputeConfig(image="universal", cpu=2, memory_mb=2048, idle_timeout_s=90)
        )
        assert info.provider == "tangle"
        assert info.instance_id.startswith("tangle_")
        kwargs = client.create.call_args.kwargs
        assert kwargs["agent"] is False
        assert kwargs["environment"] == "universal"
        assert kwargs["resources"].cpu_cores == 2
        assert kwargs["idle_timeout_seconds"] == 90
        assert "privilege" not in kwargs

        result = compute._execute_sync(info.instance_id, "python3 -c 'print(2+2)'", 30)
        assert result["exit_code"] == 0
        assert "4" in result["stdout"]
        sandbox.exec.assert_called()
        assert sandbox.exec.call_args.kwargs["timeout_ms"] == 30000
        assert sandbox.exec.call_args.kwargs["cwd"] == "/home/agent"

        compute._shutdown_sync(info.instance_id)
        sandbox.delete.assert_called_once()
        assert info.instance_id not in compute._sandboxes

    def test_provision_deletes_sandbox_when_setup_fails(self):
        compute = TangleCompute(api_key="sk-tan-test")
        sandbox = MagicMock()
        sandbox.id = "sbx_fail"
        sandbox.process.spawn.side_effect = RuntimeError("setup failed")
        sandbox.delete = MagicMock()
        client = MagicMock()
        client.create.return_value = sandbox
        compute._client = client

        with pytest.raises(RuntimeError, match="setup failed"):
            compute._provision_sync(ComputeConfig(setup=["false"]))

        sandbox.delete.assert_called_once()
        assert compute._sandboxes == {}

    def test_upload_and_download(self, tmp_path):
        compute = TangleCompute(api_key="sk-tan-test")
        sandbox = MagicMock()
        sandbox.id = "sbx_1"
        sandbox.exec.return_value = _exec_result()
        sandbox.fs.upload_data = MagicMock()
        sandbox.fs.download = MagicMock(return_value=b"payload")
        client = MagicMock()
        client.create.return_value = sandbox
        compute._client = client

        info = compute._provision_sync(ComputeConfig())
        local = tmp_path / "in.txt"
        local.write_bytes(b"payload")
        assert compute._upload_sync(info.instance_id, str(local), "/workspace/in.txt") is True
        sandbox.fs.upload_data.assert_called_once_with("/home/agent/in.txt", b"payload")

        out = tmp_path / "out.txt"
        assert compute._download_sync(info.instance_id, "/workspace/in.txt", str(out)) is True
        assert out.read_bytes() == b"payload"

    def test_missing_instance(self):
        compute = TangleCompute(api_key="sk-tan-test")
        result = compute._execute_sync("missing", "true", 5)
        assert result["exit_code"] == -1

    def test_long_command_uses_process_spawn(self):
        compute = TangleCompute(api_key="sk-tan-test")
        sandbox = MagicMock()
        sandbox.id = "sbx_1"
        proc = MagicMock()
        proc.logs.return_value = [SimpleNamespace(type="stdout", data="late\n")]
        proc.wait.return_value = 0
        sandbox.process.spawn.return_value = proc
        client = MagicMock()
        client.create.return_value = sandbox
        compute._client = client

        info = compute._provision_sync(ComputeConfig())
        result = compute._execute_sync(info.instance_id, "sleep 700", 700)
        assert result["exit_code"] == 0
        assert "late" in result["stdout"]
        sandbox.exec.assert_not_called()
        sandbox.process.spawn.assert_called_once()
        assert sandbox.process.spawn.call_args.kwargs["timeout_ms"] == 700000
        assert sandbox.process.spawn.call_args.kwargs["cwd"] == "/home/agent"
