"""Home Assistant coordinator and sensor tests for aggregate energy counters."""

import unittest
from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import frame

from custom_components.marstek_local_api import coordinator as coordinator_module
from custom_components.marstek_local_api import sensor
from custom_components.marstek_local_api.const import DATA_COORDINATOR, DOMAIN

COUNTERS = {
    "total_pv_energy": "total_pv_energy",
    "total_grid_import": "total_grid_input_energy",
    "total_grid_export": "total_grid_output_energy",
    "total_load_energy": "total_load_energy",
}


class FakeDeviceAPI:
    """Mock only device communication; coordinators and sensors are real HA objects."""

    responses: dict[str, dict | None]

    def __init__(self, hass, host, port, remote_port):
        self.host = host
        self.responses = {}

    async def connect(self):
        if self.host == "missing":
            raise OSError("device is offline")

    async def get_device_info(self, **kwargs):
        return None

    async def get_es_status(self, **kwargs):
        return self.responses.get("es")

    async def get_battery_status(self, **kwargs):
        return {"soc": 50}

    async def get_em_status(self, **kwargs):
        return None

    async def get_es_mode(self, **kwargs):
        return None

    def get_command_stats(self, method):
        return {}


class AggregateCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hass = HomeAssistant(".")
        frame.async_setup(self.hass)
        self.sleep_patch = patch.object(coordinator_module.asyncio, "sleep", new=self.no_sleep)
        self.sleep_patch.start()
        self.addCleanup(self.sleep_patch.stop)
        self.apis = {}

    @staticmethod
    async def no_sleep(delay):
        return None

    async def create_coordinator(self, devices, initial_responses=None):
        self.entry = ConfigEntry(
            domain=DOMAIN,
            data={"devices": devices},
            options={},
            title="Marstek system",
            source="user",
            state=ConfigEntryState.SETUP_IN_PROGRESS,
            version=1,
            minor_version=1,
            discovery_keys={},
            subentries_data=[],
            unique_id=f"aggregate-{id(devices)}",
        )
        token = config_entries.current_entry.set(self.entry)
        try:
            coordinator = coordinator_module.MarstekMultiDeviceCoordinator(
                self.hass, devices=devices, config_entry=self.entry
            )
            with patch.object(coordinator_module, "MarstekUDPClient", FakeDeviceAPI):
                await coordinator.async_setup()
            for mac, device_coordinator in coordinator.device_coordinators.items():
                self.apis[mac] = device_coordinator.api
            for mac, response in (initial_responses or {}).items():
                self.apis[mac].responses["es"] = response
            await coordinator.async_config_entry_first_refresh()
            self.hass.data.setdefault(DOMAIN, {})[self.entry.entry_id] = {
                DATA_COORDINATOR: coordinator
            }
            entities = []
            await sensor.async_setup_entry(self.hass, self.entry, entities.extend)
            aggregate_entities = {
                entity.entity_description.key: entity
                for entity in entities
                if isinstance(entity, sensor.MarstekAggregateSensor)
            }
        finally:
            config_entries.current_entry.reset(token)
        return coordinator, aggregate_entities

    @staticmethod
    def energy_payload(value):
        return {
            **{counter: value for counter in COUNTERS.values()},
            "bat_power": 0,
            "pv_power": 0,
            "ongrid_power": 0,
            "offgrid_power": 0,
        }

    def assert_energy_sensor_values(self, entities, expected):
        for aggregate_key in COUNTERS:
            entity = entities[f"system_{aggregate_key}"]
            with self.subTest(sensor=entity.entity_description.key):
                self.assertTrue(entity.available)
                self.assertEqual(entity.native_value, expected)

    async def test_configured_device_missing_keeps_energy_unknown(self):
        coordinator, entities = await self.create_coordinator(
            [
                {"ble_mac": "A", "host": "available", "port": 30000, "device": "VenusE 3.0"},
                {"ble_mac": "B", "host": "missing", "port": 30000, "device": "VenusE 3.0"},
            ],
            initial_responses={"A": self.energy_payload(1000)},
        )

        self.assertEqual(coordinator.get_device_macs(), ["A"])
        self.assert_energy_sensor_values(entities, None)

    async def test_recovery_and_zero_totals_are_reported_by_real_sensors(self):
        coordinator, entities = await self.create_coordinator(
            [
                {"ble_mac": "A", "host": "available-a", "port": 30000, "device": "VenusE 3.0"},
                {"ble_mac": "B", "host": "available-b", "port": 30000, "device": "VenusE 3.0"},
            ],
            initial_responses={"A": self.energy_payload(1000)},
        )
        self.assert_energy_sensor_values(entities, None)

        self.apis["B"].responses["es"] = self.energy_payload(0)
        with self.assertLogs(coordinator_module._LOGGER, level="INFO") as logs:
            await coordinator.async_refresh()
        self.assert_energy_sensor_values(entities, 1)
        self.assertEqual(
            sum("available again" in message for message in logs.output),
            len(COUNTERS),
        )

        self.apis["A"].responses["es"] = self.energy_payload(0)
        await coordinator.async_refresh()
        self.assert_energy_sensor_values(entities, 0)

    async def test_invalid_counter_does_not_affect_other_totals(self):
        coordinator, entities = await self.create_coordinator(
            [
                {"ble_mac": "A", "host": "available-a", "port": 30000, "device": "VenusE 3.0"},
                {"ble_mac": "B", "host": "available-b", "port": 30000, "device": "VenusE 3.0"},
            ],
            initial_responses={"A": self.energy_payload(1000), "B": self.energy_payload(0)},
        )
        for value in (None, float("nan"), True):
            with self.subTest(value=value):
                payload = self.energy_payload(0)
                payload["total_grid_input_energy"] = value
                self.apis["B"].responses["es"] = payload
                await coordinator.async_refresh()
                self.assertIsNone(entities["system_total_grid_import"].native_value)
                self.assertEqual(entities["system_total_grid_export"].native_value, 1)


if __name__ == "__main__":
    unittest.main()
