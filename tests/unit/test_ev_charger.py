"""Tests for EV charger parsing, discovery, updates and readings."""

# pylint: disable=protected-access,too-few-public-methods
import asyncio
import logging
from unittest.mock import AsyncMock

import pytest
from aiohttp.web import HTTPException
from apyhiveapi import Hive
from apyhiveapi.helper.ev_charger import parse_chargers
from apyhiveapi.helper.hive_exceptions import HiveApiError, HiveAuthError
from apyhiveapi.session.chargers import DISCOVERY_ATTEMPTS, MAX_CHARGER_FAILURES

_CLASS = "http://alertme.com/schema/json/node.class."
_ID = "evse-0000-0000-0000-000000000001"


def _node(kind, node_id, name=None, **features):
    return {
        "id": node_id,
        "nodeType": f"{_CLASS}{kind}.json#",
        "name": name,
        "features": {
            feature: {key: {"reportedValue": value} for key, value in attrs.items()}
            for feature, attrs in features.items()
        },
    }


def _evse(node_id=_ID, name="Driveway", presence="PRESENT", **readings):
    readings = {"displayState": "AVAILABLE", "transactionActive": False, **readings}
    return _node(
        "evse",
        node_id,
        name,
        physical_device_v1={"presence": presence},
        ev_supply_equipment_v1=readings,
    )


def _charging():
    return _evse(
        displayState="CHARGING",
        transactionActive=True,
        transactionActivePowerImportW=7050,
        transactionEnergyTotalWh=3500,
        transactionChargeTimeSeconds=1800,
    )


def _station(node_id="station-1"):
    return _node(
        "charging.station",
        node_id,
        physical_device_v1={
            "model": "Example Model",
            "manufacturer": "Example Maker",
            "softwareVersion": "1.2.3",
        },
        ev_charging_station_v1={"pin": "PRIVATE-PIN", "iccid": "PRIVATE-SIM"},
    )


def _reply(*nodes):
    return {"original": 200, "parsed": {"nodes": list(nodes)}}


async def _started(*nodes):
    """Return a file-mode session that has then discovered the given nodes."""
    hive = Hive(username="use@file.com", password="")
    await hive.start_session({})
    hive.config.file = False
    hive.api.get_nodes = AsyncMock(return_value=_reply(*nodes))
    hive.api.get_node = AsyncMock(return_value=_reply(_evse()))
    await hive.discover_chargers()
    await hive.create_devices()
    return hive


def _sensor(hive, hive_type):
    return next(
        d
        for d in hive.device_list["sensor"]
        if d.hive_id == _ID and d.hive_type == hive_type
    )


class TestParseChargers:
    def test_idle_charger(self):
        charger = parse_chargers([_station(), _evse()])[_ID]
        assert charger == {
            "id": _ID,
            "type": "evcharger",
            "state": {"name": "Driveway"},
            "props": {
                "online": True,
                "model": "Example Model",
                "manufacturer": "Example Maker",
                "version": "1.2.3",
                "status": "AVAILABLE",
                "powerConsumption": 0.0,
                "sessionEnergy": None,
                "sessionDuration": None,
            },
        }

    def test_charging_readings(self):
        props = parse_chargers([_charging()])[_ID]["props"]
        assert props["status"] == "CHARGING"
        assert props["powerConsumption"] == 7050.0
        assert props["sessionEnergy"] == 3500.0
        assert props["sessionDuration"] == 1800.0

    def test_missing_power_during_a_session_is_unknown_not_zero(self):
        props = parse_chargers([_evse(transactionActive=True)])[_ID]["props"]
        assert props["powerConsumption"] is None

    def test_unusable_values_are_ignored(self):
        node = _evse(
            transactionActive=True,
            transactionActivePowerImportW=True,
            transactionEnergyTotalWh="lots",
        )
        node["features"]["physical_device_v1"] = None
        props = parse_chargers([node])[_ID]["props"]
        assert props["powerConsumption"] is None
        assert props["sessionEnergy"] is None
        assert props["online"] is False

    def test_other_nodes_are_ignored(self):
        assert parse_chargers([_node("thermostat", "t1"), _station(), {}]) == {}

    def test_details_left_unset_when_station_is_ambiguous(self):
        nodes = [_station("a"), _station("b"), _evse()]
        assert parse_chargers(nodes)[_ID]["props"]["model"] is None

    def test_unnamed_charger_gets_a_default_name(self):
        charger = parse_chargers([_evse(name=None)])[_ID]
        assert charger["state"]["name"] == "EV Charger"

    def test_private_details_are_not_kept(self):
        assert "PRIVATE" not in str(parse_chargers([_station(), _evse()]))


class TestDiscovery:
    async def test_charger_sensors_are_created(self):
        hive = await _started(_station(), _evse())
        names = {d.ha_name for d in hive.device_list["sensor"] if d.hive_id == _ID}
        assert names == {
            "Driveway Status",
            "Driveway Power",
            "Driveway Session Energy",
            "Driveway Session Duration",
            "Driveway Availability",
        }
        # Home Assistant reads these keys when it creates the device.
        data = _sensor(hive, "Power").device_data
        assert (data["model"], data["manufacturer"], data["version"]) == (
            "Example Model",
            "Example Maker",
            "1.2.3",
        )

    async def test_home_without_charger_is_not_asked_again(self):
        hive = await _started(_node("thermostat", "t1"))
        await hive.update_chargers()
        hive.api.get_nodes.assert_awaited_once()
        hive.api.get_node.assert_not_awaited()
        assert hive.chargers == {}

    async def test_one_lost_request_at_start_up_is_tried_again(self, caplog):
        hive = await _started()
        hive.api.get_nodes = AsyncMock(
            side_effect=[asyncio.TimeoutError, _reply(_evse())]
        )
        await hive.discover_chargers()
        assert _ID in hive.chargers
        assert "Could not check for Hive EV chargers" not in caplog.text

    async def test_skipped_in_file_mode(self):
        hive = Hive(username="use@file.com", password="")
        hive.api.get_nodes = AsyncMock()
        await hive.start_session({})
        hive.api.get_nodes.assert_not_awaited()

    async def test_warns_when_hive_does_not_name_the_home(self, caplog):
        hive = await _started()
        hive.config.home_id = None
        hive.api.get_nodes.reset_mock()
        await hive.discover_chargers()
        assert "Could not check for Hive EV chargers" in caplog.text
        hive.api.get_nodes.assert_not_awaited()

    @pytest.mark.parametrize(
        "error",
        [HiveApiError, HiveAuthError, HTTPException, asyncio.TimeoutError, OSError],
    )
    async def test_failure_does_not_affect_other_devices(self, error, caplog):
        hive = await _started()
        hive.api.get_nodes = AsyncMock(side_effect=error)
        with caplog.at_level(logging.WARNING):
            await hive.discover_chargers()
        assert hive.api.get_nodes.await_count == DISCOVERY_ATTEMPTS
        assert "Could not check for Hive EV chargers" in caplog.text
        assert hive.device_list["climate"]

    @pytest.mark.parametrize("parsed", [None, {}, {"nodes": None}, {"nodes": ["x"]}])
    async def test_unexpected_reply_is_handled(self, parsed):
        hive = await _started()
        hive.api.get_nodes.return_value = {"original": 200, "parsed": parsed}
        await hive.discover_chargers()
        assert hive.chargers == {}


class TestUpdates:
    async def test_poll_refreshes_readings(self):
        hive = await _started(_station(), _evse())
        hive.api.get_node.return_value = _reply(_charging())
        hive.get_devices = AsyncMock(return_value=True)
        assert await hive._poll_devices() is True
        props = hive.data.devices[_ID]["props"]
        assert props["status"] == "CHARGING"
        # Only read at start-up, so they must be kept.
        assert (props["model"], props["version"]) == ("Example Model", "1.2.3")

    async def test_polls_ask_for_the_charger_only(self):
        """The full list is large and holds private details."""
        hive = await _started(_station(), _evse())
        for _ in range(3):
            await hive.update_chargers()
        hive.api.get_nodes.assert_awaited_once()
        assert hive.api.get_node.await_count == 3
        hive.api.get_node.assert_awaited_with(_ID)

    async def test_one_failing_charger_does_not_affect_another(self):
        second = "evse-2"
        hive = await _started(_evse(), _evse(second, "Garage"))

        async def get_node(node_id):
            if node_id == second:
                raise HiveApiError
            return _reply(_charging())

        hive.api.get_node = get_node
        for _ in range(MAX_CHARGER_FAILURES):
            await hive.update_chargers()
        assert hive.data.devices[_ID]["props"]["status"] == "CHARGING"
        assert hive.data.devices[_ID]["props"]["online"] is True
        assert hive.data.devices[second]["props"]["online"] is False

    async def test_failed_poll_does_not_ask_for_chargers(self):
        hive = await _started(_evse())
        hive.get_devices = AsyncMock(return_value=False)
        assert await hive._poll_devices() is False
        hive.api.get_node.assert_not_awaited()

    async def test_charger_survives_the_main_device_refresh(self):
        hive = await _started(_evse())
        hive.config.file = True
        assert await hive.get_devices("No_ID") is True
        assert _ID in hive.data.devices
        assert _ID in hive.data.products

    async def test_goes_offline_only_after_repeated_failures(self):
        hive = await _started(_evse())
        hive.api.get_node.side_effect = HiveApiError
        for _ in range(MAX_CHARGER_FAILURES - 1):
            await hive.update_chargers()
        assert hive.data.devices[_ID]["props"]["online"] is True
        await hive.update_chargers()
        assert hive.data.devices[_ID]["props"]["online"] is False

        hive.api.get_node.side_effect = None
        await hive.update_chargers()
        assert hive.data.devices[_ID]["props"]["online"] is True
        assert hive._charger_failures == {}

    async def test_charger_missing_from_the_reply_goes_offline(self):
        hive = await _started(_evse())
        hive.api.get_node.return_value = _reply()
        for _ in range(MAX_CHARGER_FAILURES):
            await hive.update_chargers()
        assert hive.data.devices[_ID]["props"]["online"] is False


class TestReadings:
    @pytest.mark.parametrize(
        ("hive_type", "expected"),
        [
            ("EV_Charger_Status", "CHARGING"),
            ("Power", 7050.0),
            ("EV_Charger_Session_Energy", 3.5),
            ("EV_Charger_Session_Duration", 1800.0),
            ("Availability", "Online"),
        ],
    )
    async def test_sensor_values(self, hive_type, expected):
        hive = await _started(_charging())
        device = await hive.sensor.get_sensor(_sensor(hive, hive_type))
        assert device.status == {"state": expected}

    async def test_session_readings_are_unknown_when_idle(self):
        hive = await _started(_evse())
        device = _sensor(hive, "Power")
        assert await hive.charger.get_power(device) == 0.0
        assert await hive.charger.get_session_energy(device) is None
        assert await hive.charger.get_session_duration(device) is None
