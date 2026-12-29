"""Broadcasts BRmesh packets from the Home Assistant machine's own Bluetooth adapter.

Uses the kernel's Bluetooth management socket, the channel Home Assistant's Bluetooth
integration uses as well. It only ever adds and removes one advertisement of its own:
it never resets the adapter, and never changes scanning or connections.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import struct
from collections.abc import Callable

from .protocol import MANUFACTURER_ID, MAX_PAYLOAD_SIZE

_LOGGER = logging.getLogger(__name__)

_OP_READ_ADV_FEATURES = 0x003D
_OP_REMOVE_ADVERTISING = 0x003F
_OP_ADD_EXT_ADV_PARAMS = 0x0054
_OP_ADD_EXT_ADV_DATA = 0x0055
_EV_COMPLETE = 0x0001
_EV_STATUS = 0x0002

# Duration, timeout and interval fields are filled in
_PARAM_FLAGS = (1 << 12) | (1 << 13) | (1 << 14)
# In units of 0.625 ms: 20 to 30 ms, close to the fastest Bluetooth allows
_INTERVAL_MIN = 0x20
_INTERVAL_MAX = 0x30
# The kernel takes the advertisement down by itself after this many seconds, so
# nothing stays on the air if Home Assistant stops halfway
_SAFETY_TIMEOUT = 5
_REPLY_TIMEOUT = 3.0

_STATUS = {
    0x01: "unknown command (the kernel is too old)",
    0x03: "failed",
    0x0A: "busy",
    0x0B: "rejected",
    0x0C: "not supported by this adapter",
    0x0D: "invalid parameters",
    0x0F: "the adapter is switched off",
    0x11: "no such adapter",
    0x14: "permission denied",
}


class RadioError(Exception):
    """The adapter couldn't broadcast."""


def advertisement(payload: bytes) -> bytes:
    """The whole advertisement: the flags, then the payload as manufacturer data."""
    if len(payload) > MAX_PAYLOAD_SIZE:
        raise ValueError(f"A payload is at most {MAX_PAYLOAD_SIZE} bytes")
    manufacturer = struct.pack("<BH", 0xFF, MANUFACTURER_ID) + payload
    return bytes((2, 0x01, 0x06, len(manufacturer))) + manufacturer


def open_mgmt_socket() -> socket.socket:
    """Open the management socket. Blocking: loads libc."""
    from btsocket import btmgmt_socket

    try:
        sock = btmgmt_socket.open()
    except (btmgmt_socket.BluetoothSocketError, OSError) as err:
        raise RadioError(f"no access to Bluetooth: {err}") from err
    sock.setblocking(False)
    return sock


class Radio:
    """One Bluetooth adapter, used for one short broadcast at a time."""

    def __init__(
        self, index: int, opener: Callable[[], socket.socket] = open_mgmt_socket
    ) -> None:
        self._index = index
        self._opener = opener
        self._sock: socket.socket | None = None
        self._instance = 0
        self._waiting: tuple[int, asyncio.Future[tuple[int, bytes]]] | None = None
        self._lock = asyncio.Lock()

    async def async_open(self) -> None:
        """Open the adapter and check that it can broadcast."""
        loop = asyncio.get_running_loop()
        self._sock = await loop.run_in_executor(None, self._opener)
        loop.add_reader(self._sock, self._readable)
        try:
            data = await self._command(_OP_READ_ADV_FEATURES)
            if len(data) < 8:
                raise RadioError("the adapter gave an unreadable answer")
            most, count = data[6], data[7]
            used = set(data[8 : 8 + count])
            free = [number for number in range(most, 0, -1) if number not in used]
            if not free:
                raise RadioError("the adapter has no free broadcast slot")
            self._instance = free[0]
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        """Let go of the adapter."""
        if self._sock is None:
            return
        asyncio.get_running_loop().remove_reader(self._sock)
        self._sock.close()
        self._sock = None
        if self._waiting is not None and not self._waiting[1].done():
            self._waiting[1].set_exception(RadioError("closed"))

    async def async_broadcast(self, payload: bytes, seconds: float) -> None:
        """Broadcast one payload for a moment."""
        data = advertisement(payload)
        async with self._lock:
            added = False
            try:
                await self._command(
                    _OP_ADD_EXT_ADV_PARAMS,
                    struct.pack(
                        "<BIHHIIb",
                        self._instance,
                        _PARAM_FLAGS,
                        0,
                        _SAFETY_TIMEOUT,
                        _INTERVAL_MIN,
                        _INTERVAL_MAX,
                        0,
                    ),
                )
                added = True
                await self._command(
                    _OP_ADD_EXT_ADV_DATA,
                    struct.pack("<BBB", self._instance, len(data), 0) + data,
                )
                await asyncio.sleep(seconds)
            finally:
                if added and self._sock is not None:
                    try:
                        await self._command(
                            _OP_REMOVE_ADVERTISING, bytes((self._instance,))
                        )
                    except RadioError as err:
                        # The safety timeout takes it down
                        _LOGGER.debug("Could not stop a broadcast: %s", err)

    async def _command(self, opcode: int, params: bytes = b"") -> bytes:
        if self._sock is None:
            raise RadioError("the adapter is not open")
        loop = asyncio.get_running_loop()
        future: asyncio.Future[tuple[int, bytes]] = loop.create_future()
        self._waiting = (opcode, future)
        try:
            self._sock.send(
                struct.pack("<HHH", opcode, self._index, len(params)) + params
            )
            async with asyncio.timeout(_REPLY_TIMEOUT):
                status, data = await future
        except TimeoutError as err:
            raise RadioError("the adapter did not answer") from err
        except OSError as err:
            raise RadioError(str(err)) from err
        finally:
            self._waiting = None
        if status:
            raise RadioError(_STATUS.get(status, f"error {status:#04x}"))
        return data

    def _readable(self) -> None:
        """Read what is there. Most of it is about other things and is dropped."""
        for _ in range(50):
            if self._sock is None:
                return
            try:
                frame = self._sock.recv(1024)
            except (BlockingIOError, InterruptedError):
                return
            except OSError as err:
                _LOGGER.warning("Lost the Bluetooth adapter: %s", err)
                self.close()
                return
            if len(frame) < 9:
                continue
            event, index, _ = struct.unpack_from("<HHH", frame)
            if event not in (_EV_COMPLETE, _EV_STATUS) or index != self._index:
                continue
            opcode, status = struct.unpack_from("<HB", frame, 6)
            if self._waiting is not None and self._waiting[0] == opcode:
                if not self._waiting[1].done():
                    self._waiting[1].set_result((status, frame[9:]))
