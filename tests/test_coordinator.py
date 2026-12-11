"""Polling must ride out short outages of the clock."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.klydoclock.adb import KlydoConnectionError
from custom_components.klydoclock.const import (
    DATABASE_PATH,
    DOMAIN,
    FAILURES_BEFORE_UNAVAILABLE,
    SETTINGS_PATH,
)
from custom_components.klydoclock.coordinator import KlydoCoordinator

KLYDO_A = "13b66dd0-0000-0000-0000-000000000001"
KLYDO_B = "078ed14c-0000-0000-0000-000000000002"


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte, value = value & 0x7F, value >> 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _field(number: int, payload: bytes) -> bytes:
    return _varint(number << 3 | 2) + _varint(len(payload)) + payload


def preferences(**values: str) -> bytes:
    """Encode string values as an AndroidX preferences_pb file."""
    return b"".join(
        _field(1, _field(1, key.encode()) + _field(2, _field(5, value.encode())))
        for key, value in values.items()
    )


def catalog_db(tmp_path: Path) -> bytes:
    path = tmp_path / "klydo_database"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE klydos (id TEXT, name TEXT, mainLoop TEXT, creator TEXT, subtitle TEXT)"
    )
    conn.executemany(
        "INSERT INTO klydos VALUES (?, ?, ?, NULL, NULL)",
        [(KLYDO_A, "Moebius", "loopa"), (KLYDO_B, "Fragile", "loopb")],
    )
    conn.commit()
    conn.close()
    return path.read_bytes()


class FakeAdb:
    """Stands in for KlydoAdb; fails reads while `down` is set."""

    host = "192.0.2.1"

    def __init__(self, database: bytes) -> None:
        self.database = database
        self.klydo = KLYDO_A
        self.down = False

    async def read_file(self, path: str) -> bytes:
        if self.down:
            raise KlydoConnectionError(
                "192.0.2.1:5555: TcpTimeoutException: Reading timed out (9.0 seconds)"
            )
        if path == SETTINGS_PATH:
            return preferences(klydo_value=self.klydo, screenState_value="DEFAULT")
        if path == DATABASE_PATH:
            return self.database
        return b""


async def _coordinator(hass: HomeAssistant, tmp_path: Path):
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    adb = FakeAdb(catalog_db(tmp_path))
    return KlydoCoordinator(hass, entry, adb), adb


async def test_short_outage_keeps_last_state(hass: HomeAssistant, tmp_path: Path) -> None:
    """Up to FAILURES_BEFORE_UNAVAILABLE - 1 failed polls keep the last state."""
    coordinator, adb = await _coordinator(hass, tmp_path)
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator.data.klydo.name == "Moebius"

    adb.down = True
    for _ in range(FAILURES_BEFORE_UNAVAILABLE - 1):
        await coordinator.async_refresh()
        assert coordinator.last_update_success
        assert coordinator.data.klydo.name == "Moebius"

    adb.down = False
    adb.klydo = KLYDO_B
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator.data.klydo.name == "Fragile"


async def test_long_outage_turns_unavailable(hass: HomeAssistant, tmp_path: Path) -> None:
    """The Nth failure in a row marks the data unavailable; success clears it."""
    coordinator, adb = await _coordinator(hass, tmp_path)
    await coordinator.async_refresh()

    adb.down = True
    for _ in range(FAILURES_BEFORE_UNAVAILABLE - 1):
        await coordinator.async_refresh()
    assert coordinator.last_update_success
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    await coordinator.async_refresh()
    assert not coordinator.last_update_success

    adb.down = False
    await coordinator.async_refresh()
    assert coordinator.last_update_success

    # The count starts over after a success: one failure is tolerated again.
    adb.down = True
    await coordinator.async_refresh()
    assert coordinator.last_update_success


async def test_failures_must_be_consecutive(hass: HomeAssistant, tmp_path: Path) -> None:
    """Scattered single failures never add up to unavailable."""
    coordinator, adb = await _coordinator(hass, tmp_path)
    await coordinator.async_refresh()
    for _ in range(3 * FAILURES_BEFORE_UNAVAILABLE):
        adb.down = True
        await coordinator.async_refresh()
        assert coordinator.last_update_success
        adb.down = False
        await coordinator.async_refresh()
        assert coordinator.last_update_success


async def test_no_state_yet_fails_at_once(hass: HomeAssistant, tmp_path: Path) -> None:
    """Without a last state there is nothing to keep (setup is retried instead)."""
    coordinator, adb = await _coordinator(hass, tmp_path)
    adb.down = True
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert coordinator.data is None


async def test_direct_reads_stay_strict(hass: HomeAssistant, tmp_path: Path) -> None:
    """Navigation reads the clock directly and must see a failure as one."""
    coordinator, adb = await _coordinator(hass, tmp_path)
    await coordinator.async_refresh()
    adb.down = True
    try:
        await coordinator._async_fetch_state()
    except Exception as err:  # noqa: BLE001
        assert type(err).__name__ == "UpdateFailed"
    else:
        raise AssertionError("a failed read must raise")
