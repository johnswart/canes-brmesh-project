"""One set of bulbs: sending commands, finding bulbs and adding them."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .protocol import (
    DEFAULT_ENCRYPT_KEY,
    MANUFACTURER_ID,
    BulbIdentity,
    CommandEncoder,
    decode_identity,
)
from .radio import Radio, RadioError

_LOGGER = logging.getLogger(__name__)

# How long a command is on the air, first and then once more when nothing else is
# waiting. Bulbs ignore a packet they have had already, so repeating is harmless.
AIRTIME = 0.4
REPEAT_AIRTIME = 0.6
PAIRING_AIRTIME = 0.7
PAIRING_GAP = 0.3


def decode_alive(mesh_key: bytes, frame: bytes) -> int | None:
    """The bulb number in a sign of life from one of our bulbs, or None.

    The projects this builds on saw it under different command types, so any type a
    bulb sends is accepted. The checksum only works out under our key.
    """
    if len(frame) not in (16, 24) or frame[:2] == b"\xa5\x5a":
        return None
    body = bytearray(frame[:16])
    for index in range(4):
        body[index] ^= DEFAULT_ENCRYPT_KEY[index]
    for index in range(4, 16):
        body[index] ^= mesh_key[(index - 4) & 3]
    if (body[0] >> 4) & 0x07 not in (3, 4, 5) or body[0] & 0x0F:
        return None
    if body[3] != (sum(body) - body[3]) & 0xFF:
        return None
    if body[4] & 0x0F != 0x04 or body[5] == 0:
        return None
    return body[5]


class Hub:
    """The bulbs that share one key."""

    def __init__(self, hass: HomeAssistant, radio: Radio, mesh_key: bytes) -> None:
        self._hass = hass
        self._radio = radio
        self._mesh_key = mesh_key
        self._encoder = CommandEncoder(mesh_key, random.randrange(1, 255))
        # Waiting commands by bulb: a newer one replaces an older one
        self._queue: OrderedDict[int, tuple[bytes, list[asyncio.Future[None]]]] = (
            OrderedDict()
        )
        self._repeat: OrderedDict[int, bytes] = OrderedDict()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._pairing = asyncio.Lock()

    @callback
    def async_start(self) -> None:
        self._task = self._hass.async_create_background_task(
            self._async_work(), "brmesh_local sender"
        )

    async def async_stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        for _, waiting in self._queue.values():
            for future in waiting:
                future.cancel()
        self._radio.close()

    async def async_set_light(self, number: int, light_data: bytes) -> None:
        """Send a command to a bulb, and wait until it has been on the air."""
        future: asyncio.Future[None] = self._hass.loop.create_future()
        _, waiting = self._queue.pop(number, (b"", []))
        waiting.append(future)
        self._queue[number] = (self._encoder.single(number, light_data), waiting)
        self._repeat.pop(number, None)
        self._wake.set()
        await future

    async def _async_work(self) -> None:
        while True:
            if self._queue:
                number, (payload, waiting) = self._queue.popitem(last=False)
                error: Exception | None = None
                try:
                    await self._radio.async_broadcast(payload, AIRTIME)
                except RadioError as err:
                    error = HomeAssistantError(f"Bluetooth could not send: {err}")
                except asyncio.CancelledError:
                    for future in waiting:
                        future.cancel()
                    raise
                for future in waiting:
                    if future.done():
                        continue
                    if error is None:
                        future.set_result(None)
                    else:
                        future.set_exception(error)
                if error is None and number not in self._queue:
                    self._repeat[number] = payload
            elif self._repeat:
                _, payload = self._repeat.popitem(last=False)
                try:
                    await self._radio.async_broadcast(payload, REPEAT_AIRTIME)
                except RadioError as err:
                    _LOGGER.debug("A repeat was not sent: %s", err)
            else:
                self._wake.clear()
                await self._wake.wait()

    async def _async_listen(
        self,
        seconds: float,
        sends: list[Callable[[], bytes]],
        heard: Callable[[bytes, bluetooth.BluetoothServiceInfoBleak], bool],
    ) -> bool:
        """Broadcast in turn, and hand over what bulbs send meanwhile.

        heard returns True to stop early. Every Bluetooth receiver Home Assistant has
        is listened to, not only this machine's own.
        """
        started = time.monotonic()
        stop = False
        # Home Assistant keeps the last thing a bulb said and goes on reporting it for
        # as long as it hears anything from that bulb, so an old answer has to be
        # told apart by what it says.
        old = {
            (info.address, info.manufacturer_data.get(MANUFACTURER_ID))
            for info in bluetooth.async_discovered_service_info(self._hass, False)
        }

        @callback
        def received(info: bluetooth.BluetoothServiceInfoBleak, _: Any) -> None:
            nonlocal stop
            frame = info.manufacturer_data.get(MANUFACTURER_ID)
            if frame is not None and (info.address, frame) not in old:
                stop = heard(frame, info) or stop

        unsubscribe = bluetooth.async_register_callback(
            self._hass,
            received,
            bluetooth.BluetoothCallbackMatcher(
                manufacturer_id=MANUFACTURER_ID, connectable=False
            ),
            bluetooth.BluetoothScanningMode.PASSIVE,
        )
        turn = 0
        try:
            while not stop and time.monotonic() < started + seconds:
                await self._radio.async_broadcast(
                    sends[turn % len(sends)](), PAIRING_AIRTIME
                )
                turn += 1
                # Quiet for a moment, so this machine's own adapter hears as well
                await asyncio.sleep(PAIRING_GAP)
        except RadioError as err:
            raise HomeAssistantError(f"Bluetooth could not send: {err}") from err
        finally:
            unsubscribe()
        return stop

    async def async_search(self, seconds: float) -> dict[bytes, tuple[BulbIdentity, int]]:
        """Ask bulbs nearby to say who they are. Changes nothing on them."""
        found: dict[bytes, tuple[BulbIdentity, int]] = {}

        def heard(frame: bytes, info: bluetooth.BluetoothServiceInfoBleak) -> bool:
            if (bulb := decode_identity(frame)) is not None:
                best = max(info.rssi, found.get(bulb.device_id, (bulb, -999))[1])
                found[bulb.device_id] = (bulb, best)
            return False

        async with self._pairing:
            await self._async_listen(seconds, [self._encoder.pairing_scan], heard)
        return found

    async def async_adopt(self, device_id: bytes, number: int, seconds: float) -> bool:
        """Give a reset bulb our key and a number. Returns whether it confirmed.

        A bulb only listens for this for a short while after it is switched on, so it
        is offered over and over. The offer is encrypted with the key of a reset bulb:
        one that belongs to another set can't read it, and is never taken over.
        """
        bulb = BulbIdentity(device_id, 0, DEFAULT_ENCRYPT_KEY)
        taken = False

        def heard(frame: bytes, info: bluetooth.BluetoothServiceInfoBleak) -> bool:
            nonlocal taken
            if decode_alive(self._mesh_key, frame) == number:
                return True
            answer = decode_identity(frame)
            if answer is None or answer.device_id != device_id:
                return False
            if answer.key == self._mesh_key:
                return True
            taken = not answer.is_unpaired
            return taken

        async with self._pairing:
            stopped = await self._async_listen(
                seconds,
                [
                    self._encoder.pairing_scan,
                    lambda: self._encoder.pairing_assign(bulb, number),
                    lambda: self._encoder.pairing_assign(bulb, number),
                ],
                heard,
            )
        if taken:
            raise HomeAssistantError(
                "This bulb belongs to another BRmesh set. Reset it first."
            )
        return stopped
