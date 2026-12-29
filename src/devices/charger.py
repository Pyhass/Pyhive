"""Hive EV Charger Module."""

from typing import Any

from ..helper.device_handler_base import BaseDeviceHandler
from ..helper.hivedataclasses import Device

_WH_PER_KWH = 1000


class EVCharger(BaseDeviceHandler):
    """Read-only access to Hive EV chargers."""

    def __init__(self, session: Any = None):
        """Initialise EV charger.

        Args:
            session (object, optional): Session to interact with Hive account. Defaults to None.
        """
        self.session = session

    async def get_status(self, device: Device) -> str | None:
        """Get what the charger is doing.

        Args:
            device: The EV charger.

        Returns:
            str: Hive's status, such as ``AVAILABLE`` or ``CHARGING``.
        """
        return self._get_product_state(device, "props", "status")

    async def get_power(self, device: Device) -> float | None:
        """Get the charging power in watts (0 when no session is active).

        Args:
            device: The EV charger.
        """
        return self._get_product_state(device, "props", "powerConsumption")

    async def get_session_energy(self, device: Device) -> float | None:
        """Get the energy delivered in the current charging session, in kWh.

        Args:
            device: The EV charger.
        """
        energy = self._get_product_state(device, "props", "sessionEnergy")
        return None if energy is None else energy / _WH_PER_KWH

    async def get_session_duration(self, device: Device) -> float | None:
        """Get the charging time of the current session, in seconds.

        Args:
            device: The EV charger.
        """
        return self._get_product_state(device, "props", "sessionDuration")
