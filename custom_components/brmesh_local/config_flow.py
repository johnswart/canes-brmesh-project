"""Setting up Cane's brmesh project."""

from __future__ import annotations

import secrets
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import CONF_ADAPTER, CONF_BULBS, CONF_MESH_KEY, DOMAIN
from .protocol import DEFAULT_ENCRYPT_KEY
from .radio import Radio, RadioError


class BrmeshConfigFlow(ConfigFlow, domain=DOMAIN):
    """Checks that the adapter can broadcast, and makes up a key."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        reason = ""
        if user_input is not None:
            radio = Radio(user_input[CONF_ADAPTER])
            try:
                await radio.async_open()
            except RadioError as err:
                errors["base"] = "cannot_broadcast"
                reason = str(err)
            else:
                radio.close()
                key = secrets.token_bytes(4)
                while key == DEFAULT_ENCRYPT_KEY:
                    key = secrets.token_bytes(4)
                return self.async_create_entry(
                    title="Cane's brmesh project",
                    data={
                        CONF_ADAPTER: user_input[CONF_ADAPTER],
                        CONF_MESH_KEY: key.hex(),
                        CONF_BULBS: {},
                    },
                )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADAPTER, default=0): vol.All(
                        vol.Coerce(int), vol.Range(min=0, max=15)
                    )
                }
            ),
            errors=errors,
            description_placeholders={"reason": reason},
        )
