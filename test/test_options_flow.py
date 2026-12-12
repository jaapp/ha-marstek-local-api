"""Exercise the options flow through Home Assistant without Marstek hardware."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from homeassistant import config_entries, loader
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData

from custom_components.marstek_local_api import config_flow
from custom_components.marstek_local_api.const import (
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)


DEVICE_1 = {
    "host": "192.0.2.1",
    "port": DEFAULT_PORT,
    "device": "Storage 1",
    "wifi_mac": "00:00:5e:00:53:01",
    "ble_mac": "00:00:5e:00:53:11",
    "firmware": 150,
}
DEVICE_2 = {
    **DEVICE_1,
    "host": "192.0.2.2",
    "device": "Storage 2",
    "wifi_mac": "00:00:5e:00:53:02",
    "ble_mac": "00:00:5e:00:53:12",
}
DEVICE_3 = {
    **DEVICE_1,
    "host": "192.0.2.3",
    "device": "Storage 3",
    "wifi_mac": "00:00:5e:00:53:03",
    "ble_mac": "00:00:5e:00:53:13",
    "firmware": 151,
}
OPTIONS = {"scan_interval": 37, "other_option": True}


class TestOptionsFlow(IsolatedAsyncioTestCase):
    """Verify flow setup, validation and real config entry updates."""

    async def asyncSetUp(self):
        config_dir = Path(self.enterContext(TemporaryDirectory()))
        components = Path(__file__).resolve().parents[1] / "custom_components"
        (config_dir / "custom_components").symlink_to(components, target_is_directory=True)

        self.hass = HomeAssistant(str(config_dir))
        self.addAsyncCleanup(self.hass.async_stop, force=True)
        loader.async_setup(self.hass)
        self.hass.config_entries = config_entries.ConfigEntries(self.hass, {})
        await self.hass.config_entries.async_initialize()
        self.flows = self.hass.config_entries.options
        self.entry = await self._add_entry(
            {"devices": deepcopy([DEVICE_1, DEVICE_2]), "other_data": "keep"},
            OPTIONS,
        )
        self.listener = AsyncMock()
        self.entry.add_update_listener(self.listener)

    async def _add_entry(self, data, options):
        entry = config_entries.ConfigEntry(
            version=1,
            minor_version=1,
            domain=DOMAIN,
            title="Marstek test",
            data=data,
            source=config_entries.SOURCE_USER,
            options=options,
            unique_id=None,
            discovery_keys=MappingProxyType({}),
            subentries_data=None,
        )
        # Register the entry without the integration's network-dependent setup.
        with patch.object(config_entries.ConfigEntries, "async_setup", return_value=True):
            await self.hass.config_entries.async_add(entry)
        return entry

    async def _submit(self, form, **values):
        return await self.flows.async_configure(form["flow_id"], values)

    async def _open_step(self, step, entry=None):
        form = await self.flows.async_init((entry or self.entry).entry_id)
        self.assertEqual(form["type"], FlowResultType.FORM)
        self.assertEqual(form["step_id"], "init")
        form = await self._submit(form, action=step)
        self.assertEqual(form["type"], FlowResultType.FORM)
        self.assertEqual(form["step_id"], step)
        return form

    async def _assert_devices_saved(self, result, devices):
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        self.assertEqual(self.entry.data, {"devices": devices, "other_data": "keep"})
        self.assertEqual(self.entry.options, OPTIONS)
        await self.hass.async_block_till_done()
        self.listener.assert_awaited_once_with(self.hass, self.entry)

    async def _fake_discovery(self, flow):
        flow._discovered_devices = [
            {
                "mac": device["ble_mac"],
                "ip": device["host"],
                "name": device["device"],
                "wifi_mac": device["wifi_mac"],
                "ble_mac": device["ble_mac"],
                "firmware": device["firmware"],
            }
            for device in (DEVICE_1, DEVICE_3)
        ]

    async def test_scan_interval_uses_current_options_and_preserves_other_options(self):
        form = await self._open_step("scan_interval")
        self.assertEqual(form["data_schema"]({}), {"scan_interval": 37})
        for value in (14, 901):
            with self.subTest(value=value), self.assertRaises(InvalidData):
                await self._submit(form, scan_interval=value)

        saved = await self._submit(form, scan_interval="90")
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY)
        self.assertEqual(self.entry.options, {**OPTIONS, "scan_interval": 90})
        self.assertEqual(self.entry.data["devices"], [DEVICE_1, DEVICE_2])
        await self.hass.async_block_till_done()
        self.listener.assert_awaited_once_with(self.hass, self.entry)

    async def test_single_device_entry_uses_default_interval_without_device_actions(self):
        legacy = await self._add_entry(dict(DEVICE_1), {})
        form = await self.flows.async_init(legacy.entry_id)
        with self.assertRaises(InvalidData):
            await self._submit(form, action="rename_device")
        form = await self._submit(form, action="scan_interval")
        self.assertEqual(form["data_schema"]({}), {"scan_interval": DEFAULT_SCAN_INTERVAL})
        saved = await self._submit(form, scan_interval=15)
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY)
        self.assertEqual(legacy.options, {"scan_interval": 15})
        self.assertEqual(self.entry.options, OPTIONS)

    async def test_rename_device_preserves_options_and_rejects_empty_name(self):
        form = await self._open_step("rename_device")
        form = await self._submit(form, device=1, name="   ")
        self.assertEqual(form["errors"], {"name": "invalid_name"})
        self.assertEqual(self.entry.data["devices"], [DEVICE_1, DEVICE_2])

        saved = await self._submit(form, device=1, name="  Basement  ")
        await self._assert_devices_saved(
            saved, [DEVICE_1, {**DEVICE_2, "device": "Basement"}]
        )

    async def test_unchanged_name_does_not_update_entry(self):
        form = await self._open_step("rename_device")
        saved = await self._submit(form, device=0, name=DEVICE_1["device"])
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY)
        self.assertEqual(self.entry.data["devices"], [DEVICE_1, DEVICE_2])
        self.assertEqual(self.entry.options, OPTIONS)
        await self.hass.async_block_till_done()
        self.listener.assert_not_awaited()

    async def test_remove_device_preserves_options_and_protects_last_device(self):
        form = await self._open_step("remove_device")
        saved = await self._submit(form, device=0)
        await self._assert_devices_saved(saved, [DEVICE_2])

        form = await self._open_step("remove_device")
        self.assertEqual(form["errors"], {"base": "cannot_remove_last_device"})
        form = await self._submit(form, device=0)
        self.assertEqual(form["errors"], {"base": "cannot_remove_last_device"})
        self.assertEqual(self.entry.data["devices"], [DEVICE_2])

    async def test_device_step_reads_the_current_entry(self):
        form = await self.flows.async_init(self.entry.entry_id)
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, "devices": [DEVICE_1]}
        )
        form = await self._submit(form, action="remove_device")
        self.assertEqual(form["errors"], {"base": "cannot_remove_last_device"})

    async def test_discovered_add_excludes_existing_device_and_preserves_options(self):
        with patch.object(
            config_flow.OptionsFlow,
            "_async_discover_devices",
            autospec=True,
            side_effect=self._fake_discovery,
        ):
            form = await self._open_step("add_device")
        with self.assertRaises(InvalidData):
            await self._submit(form, device=DEVICE_1["ble_mac"])
        saved = await self._submit(form, device=DEVICE_3["ble_mac"])
        await self._assert_devices_saved(saved, [DEVICE_1, DEVICE_2, DEVICE_3])

    async def test_manual_add_handles_failures_and_preserves_options(self):
        with patch.object(config_flow.OptionsFlow, "_async_discover_devices"):
            form = await self._open_step("add_device")
        form = await self._submit(form, device="manual")
        self.assertEqual(form["step_id"], "add_device_manual")

        with patch.object(
            config_flow,
            "validate_input",
            side_effect=[config_flow.CannotConnect, DEVICE_1, DEVICE_3],
        ) as validate:
            form = await self._submit(form, host=DEVICE_3["host"])
            self.assertEqual(form["errors"], {"base": "cannot_connect"})
            form = await self._submit(form, host=DEVICE_3["host"])
            self.assertEqual(form["errors"], {"base": "device_already_configured"})
            self.assertEqual(self.entry.data["devices"], [DEVICE_1, DEVICE_2])

            saved = await self._submit(form, host=DEVICE_3["host"], port=30001)
            validate.assert_awaited_with(
                self.hass, {"host": DEVICE_3["host"], "port": 30001}
            )
        await self._assert_devices_saved(
            saved, [DEVICE_1, DEVICE_2, {**DEVICE_3, "port": 30001}]
        )
