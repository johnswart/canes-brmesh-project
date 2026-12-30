"""The bulbs as lights."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ColorMode,
    LightEntity,
)
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import BrmeshConfigEntry
from .const import CONF_BULBS, DOMAIN

PARALLEL_UPDATES = 0
WARMEST = 2700
COLDEST = 6000
# How long a bulb without power gets to answer a command after all
ANSWER_TIME = 4
# Told to go off this recently counts for more than having just been switched on
OFF_WINS = 10


def level(brightness: int) -> int:
    """Home Assistant's 1-255 as the bulb's 1-127."""
    return max(1, min(127, round(brightness * 127 / 255)))


def white(kelvin: int) -> tuple[int, int]:
    """The warm and cold white levels for a color temperature."""
    mireds = 1_000_000 / max(WARMEST, min(COLDEST, kelvin))
    cold_end, warm_end = 1_000_000 / COLDEST, 1_000_000 / WARMEST
    warm = (mireds - cold_end) / (warm_end - cold_end)
    scale = 255 / max(warm, 1 - warm)
    return round(warm * scale), round((1 - warm) * scale)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BrmeshConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a light for each bulb."""
    async_add_entities(
        BrmeshLight(entry, int(number), bulb)
        for number, bulb in entry.data[CONF_BULBS].items()
    )


class BrmeshLight(LightEntity, RestoreEntity):
    """One bulb. It shows what was last sent, and off once the bulb has no power."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_assumed_state = True
    _attr_should_poll = False
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP}
    _attr_color_mode = ColorMode.COLOR_TEMP
    _attr_min_color_temp_kelvin = WARMEST
    _attr_max_color_temp_kelvin = COLDEST

    def __init__(
        self, entry: BrmeshConfigEntry, number: int, bulb: dict[str, Any]
    ) -> None:
        self._hub = entry.runtime_data
        self._number = number
        # The bulb's id is its Bluetooth address backwards
        self._address = ":".join(
            f"{byte:02X}" for byte in reversed(bytes.fromhex(bulb["device_id"]))
        )
        self._attr_unique_id = f"{entry.entry_id}_{number}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._attr_unique_id)},
            name=bulb["name"],
            manufacturer="BRmesh",
            model="Warm and cold white bulb",
        )
        self._told_off = -OFF_WINS
        self._attr_is_on = False
        self._attr_brightness = 255
        self._attr_color_temp_kelvin = WARMEST

    @callback
    def _power_changed(self, power: bool) -> None:
        """Off at the wall switch is off. Bulbs light up when they get power."""
        if power and time.monotonic() - self._told_off < OFF_WINS:
            return
        self._attr_is_on = power
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            self._hub.async_watch_power(self._address, self._power_changed)
        )
        if (last := await self.async_get_last_state()) is None:
            return
        self._attr_is_on = last.state == STATE_ON
        if isinstance(value := last.attributes.get(ATTR_BRIGHTNESS), int):
            self._attr_brightness = value
        if isinstance(value := last.attributes.get(ATTR_COLOR_TEMP_KELVIN), int):
            self._attr_color_temp_kelvin = value

    async def async_turn_on(self, **kwargs: Any) -> None:
        brightness = kwargs.get(ATTR_BRIGHTNESS, self._attr_brightness)
        kelvin = kwargs.get(ATTR_COLOR_TEMP_KELVIN, self._attr_color_temp_kelvin)
        await self._hub.async_set_light(
            self._number,
            bytes((0x80 | level(brightness), 0, 0, 0, *white(kelvin))),
        )
        self._attr_is_on = True
        self._attr_brightness = brightness
        self._attr_color_temp_kelvin = kelvin
        self.async_write_ha_state()
        if self._hub.without_power(self._address):
            await asyncio.sleep(ANSWER_TIME)
            if self._hub.without_power(self._address):
                self._attr_is_on = False
                self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        if not self._hub.without_power(self._address):
            self._told_off = time.monotonic()
        await self._hub.async_set_light(self._number, bytes((0,)))
        self._attr_is_on = False
        self.async_write_ha_state()
