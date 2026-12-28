"""Exercise real Home Assistant registries with a mocked HTTP client.

Run from the repository root with PYTHONPATH=. python tests/registry_smoke.py.
Uses Home Assistant 2026.2 bootstrap internals and only temporary storage.
"""

import asyncio
import tempfile
from datetime import date
from pathlib import Path
from types import MappingProxyType
from unittest.mock import AsyncMock, patch

import test_billing as t
from homeassistant import bootstrap, config_entries, core, loader, setup
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.recorder import async_initialize_recorder
from homeassistant.util import slugify

from custom_components.aps_usage.api import APSApiError, APSUsageAPI, account_key
from custom_components.aps_usage.diagnostics import async_get_config_entry_diagnostics
from custom_components.aps_usage.statistics import APSStatistics


async def main():
    with tempfile.TemporaryDirectory() as d:
        Path(d, "custom_components").symlink_to(Path("custom_components").resolve())
        hass = core.HomeAssistant(str(Path(d).resolve()))
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await loader.async_get_custom_components(hass)
        await bootstrap.async_load_base_functionality(hass)
        async_initialize_recorder(hass)
        e = config_entries.ConfigEntry(
            version=1,
            minor_version=1,
            domain="aps_usage",
            entry_id="demo",
            title="Example",
            data={"username": "test", "password": "example"},
            source="user",
            options={},
            unique_id="example",
            discovery_keys=MappingProxyType({}),
            subentries_data=[],
        )
        assert await setup.async_setup_component(hass, "aps_usage", {})
        reg = er.async_get(hass)
        await hass.config_entries.async_initialize()
        with (
            patch("custom_components.aps_usage.async_create_clientsession"),
            patch.object(
                APSUsageAPI,
                "get_daily_usage",
                new=AsyncMock(side_effect=lambda *_: t.usage_data()),
            ),
            # statistics_smoke.py covers the import. Left running here, it would read
            # the database while the test shuts it down.
            patch.object(APSStatistics, "async_update", new=AsyncMock()),
            patch.object(
                APSUsageAPI,
                "get_financial_data",
                new=AsyncMock(return_value={"bill_segment_end_date": date(2027, 2, 8)}),
            ),
        ):
            await hass.config_entries.async_add(e)
            await hass.async_block_till_done()
            print(e.state)
            for i in range(2):
                entities = er.async_entries_for_config_entry(reg, e.entry_id)
                devices = dr.async_entries_for_config_entry(
                    dr.async_get(hass), e.entry_id
                )
                print(
                    "registered",
                    len(entities),
                    "devices",
                    len(devices),
                    "states",
                    len([x for x in entities if hass.states.get(x.entity_id)]),
                )
                assert len(devices) == 1

                def registered_state(suffix, registry=reg):
                    entity_id = registry.async_get_entity_id(
                        "sensor", "aps_usage", f"{account_key('example')}_{suffix}"
                    )
                    assert entity_id
                    return hass.states.get(entity_id).state

                assert registered_state("bill_segment_end_date") == "2027-02-08"
                assert registered_state("current_cycle_kwh") == "20.0"
                assert all(entity.device_id == devices[0].id for entity in entities)
                assert len(entities) == 8 + len(t.sensor.DETAILS) + len(
                    t.binary_sensor.FLAGS
                )
                assert len({x.device_id for x in entities}) == 1
                names = [entity.original_name for entity in entities]
                assert len(set(names)) == len(names)
                assert not [name for name in names if name.startswith("APS")]
                assert "Last meter read date" in names  # from the translations
                for entity in entities:
                    expected = slugify(f"APS Usage {entity.original_name}")
                    assert entity.entity_id == f"{entity.domain}.{expected}"
                if not i:
                    assert await hass.config_entries.async_reload(e.entry_id)
                    await hass.async_block_till_done()
            diagnostics = await async_get_config_entry_diagnostics(hass, e)
            assert diagnostics["last_update_success"] and diagnostics["usage"]["days"]
            assert diagnostics["hourly_statistics"]
            assert await hass.config_entries.async_unload(e.entry_id)
            print("unloaded")

            # Diagnostics matter most while the setup is failing.
            APSUsageAPI.get_daily_usage.side_effect = APSApiError("example")
            assert not await hass.config_entries.async_setup(e.entry_id)
            assert e.state is config_entries.ConfigEntryState.SETUP_RETRY
            diagnostics = await async_get_config_entry_diagnostics(hass, e)
            assert "APSApiError" in diagnostics["last_error"], diagnostics
            assert diagnostics["usage"] is None
            assert await hass.config_entries.async_unload(e.entry_id)
        await hass.async_stop(force=True)


if __name__ == "__main__":
    asyncio.run(main())
