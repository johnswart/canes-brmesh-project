"""Cane's brmesh project: BRmesh (FastCon) bulbs over this machine's own Bluetooth."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .const import CONF_ADAPTER, CONF_BULBS, CONF_MESH_KEY, DOMAIN
from .hub import Hub
from .radio import Radio, RadioError

PLATFORMS = [Platform.LIGHT]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type BrmeshConfigEntry = ConfigEntry[Hub]

_SECONDS = vol.All(vol.Coerce(int), vol.Range(min=4, max=180))


def _entry(hass: HomeAssistant) -> BrmeshConfigEntry:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry
    raise ServiceValidationError("Cane's brmesh project is not set up or not running")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions."""

    async def search(call: ServiceCall) -> ServiceResponse:
        entry = _entry(hass)
        names = {b["device_id"]: b["name"] for b in entry.data[CONF_BULBS].values()}
        found = await entry.runtime_data.async_search(call.data["seconds"])
        bulbs: list[dict[str, Any]] = []
        for bulb, rssi in sorted(found.values(), key=lambda item: -item[1]):
            device_id = bulb.device_id.hex()
            ours = bulb.key.hex() == entry.data[CONF_MESH_KEY]
            bulbs.append(
                {
                    "device_id": device_id,
                    "type": bulb.device_type,
                    "signal": rssi,
                    "status": "ours"
                    if ours
                    else "ready to add"
                    if bulb.is_unpaired
                    else "in another BRmesh set",
                    "name": names.get(device_id),
                }
            )
        return {"bulbs": bulbs}

    async def adopt(call: ServiceCall) -> ServiceResponse:
        entry = _entry(hass)
        hub = entry.runtime_data
        device_id = call.data["device_id"].lower()
        bulbs = dict(entry.data[CONF_BULBS])
        old = [key for key, b in bulbs.items() if b["device_id"] == device_id]
        if old:
            number = int(old[0])
        else:
            free = [n for n in range(1, 256) if str(n) not in bulbs]
            if not free:
                raise ServiceValidationError("There is no number left for this bulb")
            number = free[0]
        confirmed = await hub.async_adopt(
            bytes.fromhex(device_id), number, call.data["seconds"]
        )
        # Saved even if unconfirmed: the bulb may have joined without being heard
        bulbs[str(number)] = {"name": call.data["name"], "device_id": device_id}
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_BULBS: bulbs}
        )
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return {"number": number, "confirmed": confirmed}

    async def forget(call: ServiceCall) -> None:
        entry = _entry(hass)
        bulbs = dict(entry.data[CONF_BULBS])
        if (number := str(call.data["number"])) not in bulbs:
            raise ServiceValidationError(f"There is no bulb {number}")
        del bulbs[number]
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_BULBS: bulbs}
        )
        registry = dr.async_get(hass)
        identifiers = {(DOMAIN, f"{entry.entry_id}_{number}")}
        if (device := registry.async_get_device(identifiers=identifiers)) is not None:
            registry.async_remove_device(device.id)
        hass.config_entries.async_schedule_reload(entry.entry_id)

    hass.services.async_register(
        DOMAIN,
        "search",
        search,
        vol.Schema({vol.Optional("seconds", default=15): _SECONDS}),
        SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "adopt",
        adopt,
        vol.Schema(
            {
                vol.Required("device_id"): cv.matches_regex(r"^[0-9a-fA-F]{12}$"),
                vol.Required("name"): vol.All(cv.string, vol.Length(min=1)),
                vol.Optional("seconds", default=60): _SECONDS,
            }
        ),
        SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, "forget", forget, vol.Schema({vol.Required("number"): cv.positive_int})
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BrmeshConfigEntry) -> bool:
    """Open the adapter and add the lights."""
    radio = Radio(entry.data[CONF_ADAPTER])
    try:
        await radio.async_open()
    except RadioError as err:
        raise ConfigEntryNotReady(f"Bluetooth can't broadcast: {err}") from err
    hub = Hub(hass, radio, bytes.fromhex(entry.data[CONF_MESH_KEY]))
    hub.async_start()
    entry.runtime_data = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BrmeshConfigEntry) -> bool:
    """Let go of the adapter."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_stop()
    return unloaded
