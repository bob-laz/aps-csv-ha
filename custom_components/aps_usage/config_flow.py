"""Config flow for APS Usage integration."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import APSAuthError, APSInvalidCredentials, APSUsageAPI
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# Newer Home Assistant versions use probatio. The oldest supported one needs voluptuous,
# which still works but fails type checks.
STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)
STEP_REAUTH_DATA_SCHEMA = vol.Schema({vol.Required(CONF_PASSWORD): str})


class APSUsageConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for APS Usage."""

    VERSION = 1

    async def _sign_in(self, username: str, password: str) -> tuple[str, str]:
        """Try the credentials. Return the APS account ID and an error key."""
        # Its own cookies, so that a running entry stays signed in to its account.
        session = async_create_clientsession(self.hass, auto_cleanup=False)
        api = APSUsageAPI(session, username, password)
        try:
            await api.authenticate()
            account_id = await api.get_account_id()
        except APSInvalidCredentials as err:
            _LOGGER.warning("APS login failed: %s", err)
            return "", "invalid_auth"
        except (APSAuthError, aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.error("APS connection error: %s", err)
            return "", "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected APS error")
            return "", "unknown"
        finally:
            session.detach()
        if not account_id:
            _LOGGER.error("APS returned no account ID")
            return "", "unknown"
        return str(account_id), ""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle the initial credentials step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            username = user_input[CONF_USERNAME]
            account_id, error = await self._sign_in(username, user_input[CONF_PASSWORD])
            if not error:
                await self.async_set_unique_id(account_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=username, data=user_input)
            errors["base"] = error

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,  # type: ignore[arg-type]
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Change the login, and keep the entry, its entities and history."""
        entry = self._get_reconfigure_entry()
        old_username = entry.data[CONF_USERNAME]
        errors: dict[str, str] = {}

        if user_input is not None:
            username = user_input[CONF_USERNAME]
            account_id, error = await self._sign_in(username, user_input[CONF_PASSWORD])
            if not error:
                await self.async_set_unique_id(account_id)
                self._abort_if_unique_id_mismatch(reason="different_account")
                # Leave a title that the user chose.
                title = username if entry.title == old_username else entry.title
                return self.async_update_reload_and_abort(
                    entry, title=title, data_updates=user_input
                )
            errors["base"] = error

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA,  # type: ignore[arg-type]
                {CONF_USERNAME: (user_input or entry.data)[CONF_USERNAME]},
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> config_entries.ConfigFlowResult:
        """Start when APS rejects the saved password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Ask for the new password and keep the entry, its entities and history."""
        entry = self._get_reauth_entry()
        username = entry.data[CONF_USERNAME]
        errors: dict[str, str] = {}

        if user_input is not None:
            password = user_input[CONF_PASSWORD]
            account_id, error = await self._sign_in(username, password)
            if not error:
                await self.async_set_unique_id(account_id)
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                # Both, in case the username was changed while this one was checked.
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_USERNAME: username, CONF_PASSWORD: password},
                )
            errors["base"] = error

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_DATA_SCHEMA,  # type: ignore[arg-type]
            description_placeholders={"username": username},
            errors=errors,
        )
