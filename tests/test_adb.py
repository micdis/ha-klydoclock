"""A failed ADB call drops the connection; the next call opens a new one."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from custom_components.klydoclock import adb as adb_module
from custom_components.klydoclock.adb import KlydoAdb, KlydoConnectionError


class FakeDevice:
    """Minimal AdbDeviceTcpAsync stand-in."""

    def __init__(self, fail: bool = False, hang_on_close: bool = False) -> None:
        self.available = True
        self.fail = fail
        self.hang_on_close = hang_on_close
        self.closed = False

    async def shell(self, command, read_timeout_s=None, decode=True):
        if command == "id -u":
            return "0\n"
        if self.fail:
            raise TimeoutError("Reading from 192.0.2.1:5555 timed out (9.0 seconds)")
        return "ok"

    async def exec_out(self, command, read_timeout_s=None, decode=False):
        if self.fail:
            raise TimeoutError("Reading from 192.0.2.1:5555 timed out (9.0 seconds)")
        return b"data"

    async def close(self):
        self.closed = True
        self.available = False
        if self.hang_on_close:
            await asyncio.sleep(3600)


async def test_reconnects_after_failure() -> None:
    devices = [FakeDevice(fail=True, hang_on_close=True), FakeDevice()]
    opened: list[FakeDevice] = []

    async def fake_open(self):
        device = devices.pop(0)
        opened.append(device)
        return device

    clock = KlydoAdb("192.0.2.1", 5555, None)
    with (
        patch.object(KlydoAdb, "_open", fake_open),
        patch.object(adb_module, "CLOSE_TIMEOUT", 0.05),
    ):
        with pytest.raises(KlydoConnectionError, match="timed out"):
            await clock.read_file("/x")
        # The broken connection was closed (without waiting for ever) ...
        assert opened[0].closed
        # ... and the next call works on a fresh one.
        assert await asyncio.wait_for(clock.read_file("/x"), 1) == b"data"
        assert len(opened) == 2
