# coyote_ble.py
# The Bluetooth side of the Coyote engine: `bleak`, behind the same tiny
# radio / link interface as bhaptics_ble.py, so coyote_engine.py never
# imports it and tests can hand the engine a fake. Every coroutine here runs
# on the engine's own asyncio thread -- never the Qt GUI thread, where
# WinRT's apartment rules break bleak's callbacks.
#
# The import is guarded: without bleak the Coyote page just says so.
#
# Which advertisements are Coyotes: one with the name the protocol gives
# (47L121000) -- and one whose address a slot already holds, name or not.
# Firmware from the DG-Lab 4.x app can leave the name out ("privacy
# broadcast", coyote_protocol.HIDDEN_NAME_HINT), and a Coyote seen on
# 2026-12-16 went back to it after a few reconnections: matched by name
# alone, a Coyote OGP already knows would vanish. An unknown device with
# no name is never taken for one; it has to show its name to be picked.

from dataclasses import dataclass
from typing import Any, Callable, Iterable, List, Optional

from coyote_protocol import BATTERY_UUID, DEVICE_NAME, NOTIFY_UUID, WRITE_UUID

try:
    from bleak import BleakClient, BleakScanner
    _BLEAK_ERROR = ""
except Exception as e:  # noqa: BLE001 -- any import failure means "no Bluetooth"
    BleakClient = BleakScanner = None  # type: ignore[assignment]
    _BLEAK_ERROR = f"bleak is not installed ({e.__class__.__name__})"

CONNECT_TIMEOUT_S = 15.0


@dataclass
class Found:
    """One advertising Coyote from a scan."""
    address: str
    name: str
    handle: Any = None      # the backend's device object; connecting by it is faster
    rssi: Optional[int] = None


def is_coyote(name: Any, address: Any, known: Iterable[str] = ()) -> bool:
    """Whether an advertisement is a Coyote to report: it gives the Coyote's
    name, or it comes from an address a slot holds (a Coyote hiding its
    name). Addresses compare without case. Pure."""
    if isinstance(name, str) and name.strip() == DEVICE_NAME:
        return True
    if not isinstance(address, str) or not address:
        return False
    return address.upper() in {str(a).upper() for a in known if a}


class BleakLink:
    """One connected Coyote."""

    def __init__(self, client, write_char, battery_char, found: Found):
        self._client = client
        self._write = write_char
        self._battery = battery_char
        self.address = found.address
        self.name = found.name

    @property
    def is_connected(self) -> bool:
        try:
            return bool(self._client.is_connected)
        except Exception:  # noqa: BLE001
            return False

    async def write(self, data: bytes) -> None:
        """Fire and forget: write without response, never wait for an ack
        (the device's answer to a strength change is a B1 notification)."""
        await self._client.write_gatt_char(self._write, data, response=False)

    async def read_battery(self) -> Optional[int]:
        if self._battery is None:
            return None
        data = await self._client.read_gatt_char(self._battery)
        return int(data[0]) if data else None

    async def close(self) -> None:
        try:
            await self._client.disconnect()
        except Exception:  # noqa: BLE001 -- already gone is fine
            pass


class BleakRadio:
    """Scans for Coyotes and opens links to them."""

    @property
    def available(self) -> bool:
        return BleakScanner is not None

    @property
    def unavailable_reason(self) -> str:
        return _BLEAK_ERROR

    async def discover(self, timeout: float, known: Iterable[str] = ()) -> List[Found]:
        """Every Coyote heard: by its name, or -- name or not -- by an
        address in `known` (the slots' own)."""
        known = [a for a in known if a]
        found = await BleakScanner.discover(timeout=timeout, return_adv=True)
        out = []
        for address, (dev, adv) in found.items():
            name = (adv.local_name or dev.name or "").strip()
            if is_coyote(name, address, known):
                out.append(Found(address, name, dev, getattr(adv, "rssi", None)))
        return out

    async def open(self, found: Found, on_lost: Callable[[], None],
                   on_notify: Callable[[bytes], None]) -> BleakLink:
        """Connect, find the command characteristic and subscribe to the
        device's answers. A Coyote without either is not one we can drive:
        the answers are how the engine knows the strength it is playing at."""
        client = BleakClient(found.handle or found.address,
                             disconnected_callback=lambda _c: on_lost(),
                             timeout=CONNECT_TIMEOUT_S)
        await client.connect()
        try:
            write = client.services.get_characteristic(WRITE_UUID)
            notify = client.services.get_characteristic(NOTIFY_UUID)
            if write is None or notify is None:
                raise RuntimeError("no Coyote 3.0 command service (is it a 3.0?)")
            battery = client.services.get_characteristic(BATTERY_UUID)
            await client.start_notify(notify, lambda _c, data: on_notify(bytes(data)))
        except Exception:
            await client.disconnect()
            raise
        return BleakLink(client, write, battery, found)
