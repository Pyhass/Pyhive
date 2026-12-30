"""Convert Hive EV charger nodes into the shape used for other Hive devices.

EV chargers are missing from ``/nodes/all``. Hive lists them on a separate
service, where every reading is an attribute such as
``features.ev_supply_equipment_v1.displayState.reportedValue``.
"""

from typing import Any

EV_CHARGER_TYPE = "evcharger"

_NODE_CLASS = "http://alertme.com/schema/json/node.class."
_EVSE_NODE = f"{_NODE_CLASS}evse.json#"
_STATION_NODE = f"{_NODE_CLASS}charging.station.json#"


def _reported(node: dict, feature: str, attribute: str) -> Any:
    """Return the reported value of a node attribute, or None if absent."""
    value: Any = node
    for key in ("features", feature, attribute, "reportedValue"):
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _number(value: Any) -> float | None:
    """Return a reading as a float, or None if it is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def parse_chargers(nodes: list[dict]) -> dict[str, dict]:
    """Return the EV chargers in a list of nodes, keyed by ID.

    Only the values the library uses are kept. The nodes also hold SIM and PIN
    details for the charger, which must not reach the session data or the logs.

    Args:
        nodes: The ``nodes`` list returned by ``get_nodes`` or ``get_node``.

    Returns:
        dict: Chargers shaped like the devices and products from ``/nodes/all``.
    """
    stations = [node for node in nodes if node.get("nodeType") == _STATION_NODE]
    # Model and firmware are only on the station. With several stations there is
    # no confirmed way to match each one to its charger, so leave them unset.
    station = stations[0] if len(stations) == 1 else {}

    chargers = {}
    for node in nodes:
        if node.get("nodeType") != _EVSE_NODE:
            continue
        status = _reported(node, "ev_supply_equipment_v1", "displayState")
        active = _reported(node, "ev_supply_equipment_v1", "transactionActive")
        power = _number(
            _reported(node, "ev_supply_equipment_v1", "transactionActivePowerImportW")
        )
        if power is None and active is False:
            # Hive leaves the reading out when there is no charging session.
            power = 0.0
        chargers[node["id"]] = {
            "id": node["id"],
            "type": EV_CHARGER_TYPE,
            "state": {"name": node.get("name") or "EV Charger"},
            "props": {
                "online": _reported(node, "physical_device_v1", "presence")
                == "PRESENT",
                "model": _reported(station, "physical_device_v1", "model"),
                "manufacturer": _reported(
                    station, "physical_device_v1", "manufacturer"
                ),
                "version": _reported(station, "physical_device_v1", "softwareVersion"),
                "status": status,
                "powerConsumption": power,
                "sessionEnergy": _number(
                    _reported(
                        node, "ev_supply_equipment_v1", "transactionEnergyTotalWh"
                    )
                ),
                "sessionDuration": _number(
                    _reported(
                        node, "ev_supply_equipment_v1", "transactionChargeTimeSeconds"
                    )
                ),
            },
        }
    return chargers
