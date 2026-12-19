"""Focused tests for aggregate lifetime energy counters."""
import asyncio
import logging
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import test_tool


module = test_tool.coordinator_module
COUNTERS = {
    "total_pv_energy": "total_pv_energy",
    "total_grid_import": "total_grid_input_energy",
    "total_grid_export": "total_grid_output_energy",
    "total_load_energy": "total_load_energy",
}


def device(value):
    return {"es": {key: value for key in COUNTERS.values()}, "battery": {"soc": 50}}


def connected(data, fresh=True):
    return SimpleNamespace(data=data, is_category_fresh=lambda category: fresh)


def coordinator(devices, connected_devices):
    instance = object.__new__(module.MarstekMultiDeviceCoordinator)
    instance.devices = [{"ble_mac": mac, "host": mac, "port": 30000} for mac in devices]
    instance.device_coordinators = connected_devices
    instance._unavailable_energy_counters = {}
    return instance


class AggregateEnergyTests(unittest.TestCase):
    def test_sums_zero_and_sensor_conversion(self):
        instance = coordinator(["A", "B"], {"A": connected(device(1000)), "B": connected(device(0))})
        aggregates = instance._calculate_aggregates()
        for key in COUNTERS:
            with self.subTest(key=key):
                self.assertEqual(aggregates[key], 1000)
                description = next(
                    item for item in test_tool.sensor_module.AGGREGATE_SENSOR_TYPES
                    if item.key == f"system_{key}"
                )
                self.assertEqual(description.value_fn({"aggregates": aggregates}), 1)
        instance.device_coordinators["A"].data = device(0)
        aggregates = instance._calculate_aggregates()
        self.assertTrue(all(aggregates[key] == 0 for key in COUNTERS))

    def test_missing_and_invalid_counters_are_independently_unknown(self):
        for aggregate, counter in COUNTERS.items():
            for value in (None, "12", True, float("nan"), float("inf")):
                with self.subTest(aggregate=aggregate, value=value):
                    partial = device(5)
                    partial["es"][counter] = value
                    instance = coordinator(["A", "B"], {"A": connected(device(10)), "B": connected(partial)})
                    result = instance._calculate_aggregates()
                    self.assertIsNone(result[aggregate])
                    self.assertTrue(all(result[k] == 15 for k in COUNTERS if k != aggregate))
                    description = next(
                        item for item in test_tool.sensor_module.AGGREGATE_SENSOR_TYPES
                        if item.key == f"system_{aggregate}"
                    )
                    self.assertIsNone(description.value_fn({"aggregates": result}))
            partial = device(5)
            del partial["es"][counter]
            instance = coordinator(["A", "B"], {"A": connected(device(10)), "B": connected(partial)})
            self.assertIsNone(instance._calculate_aggregates()[aggregate])

    def test_empty_missing_stale_and_recovery(self):
        for data in (None, {}, {"battery": {"soc": 50}}, {"es": {}}):
            with self.subTest(data=data):
                instance = coordinator(["A", "B"], {"A": connected(device(10)), "B": connected(data)})
                self.assertTrue(all(instance._calculate_aggregates()[key] is None for key in COUNTERS))

        instance = coordinator(["A", "B"], {"A": connected(device(10))})
        with self.assertLogs(module.__name__, level=logging.INFO) as logs:
            self.assertTrue(all(instance._calculate_aggregates()[key] is None for key in COUNTERS))
            self.assertTrue(all(instance._calculate_aggregates()[key] is None for key in COUNTERS))
            instance.device_coordinators["B"] = connected(device(5), fresh=False)
            self.assertTrue(all(instance._calculate_aggregates()[key] is None for key in COUNTERS))
            instance.device_coordinators["B"] = connected(device(5))
            self.assertTrue(all(instance._calculate_aggregates()[key] == 15 for key in COUNTERS))
        self.assertEqual(len([line for line in logs.output if "WARNING" in line]), 4)
        self.assertEqual(len([line for line in logs.output if "available again" in line]), 4)
        self.assertTrue(all("B" in line for line in logs.output))

    def test_no_device_data_never_produces_zero_totals(self):
        for instance in (coordinator([], {}), coordinator(["A"], {"A": connected(None)})):
            self.assertEqual(instance._calculate_aggregates(), {})

    def test_setup_retains_configured_failed_connection_in_membership(self):
        instance = coordinator(["A", "B"], {})
        instance.hass = object()
        instance.update_interval = timedelta(seconds=60)
        instance._config_entry = None

        class FakeAPI:
            def __init__(self, hass, host, port, remote_port):
                self.host = host

            async def connect(self):
                if self.host == "B":
                    raise OSError("offline")

        with patch.object(module, "MarstekUDPClient", FakeAPI), patch.object(
            module, "MarstekDataUpdateCoordinator", return_value=connected(device(10))
        ):
            asyncio.run(instance.async_setup())

        self.assertEqual(instance.get_device_macs(), ["A"])
        self.assertTrue(all(instance._calculate_aggregates()[key] is None for key in COUNTERS))
        instance.device_coordinators["B"] = connected(device(5))
        self.assertTrue(all(instance._calculate_aggregates()[key] == 15 for key in COUNTERS))


if __name__ == "__main__":
    unittest.main()
