"""EV charger mixin for HiveSession."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp.web import HTTPException

from ..helper.ev_charger import parse_chargers
from ..helper.hive_exceptions import HiveApiError, NoApiToken

_LOGGER = logging.getLogger(__name__)

# Consecutive failed updates before a charger is reported as offline.
MAX_CHARGER_FAILURES = 5

# Anything that can go wrong reading the chargers. They come from a separate
# Hive service, so a fault there must never affect the other devices. Timeouts
# are added where this is used: the generated sync package has no
# asyncio.TimeoutError, so naming it here would stop that package importing.
_CHARGER_ERRORS = (
    HiveApiError,
    NoApiToken,
    HTTPException,
    OSError,
    RuntimeError,
    AttributeError,
    KeyError,
    TypeError,
    ValueError,
)


class ChargerMixin:
    """Discover EV chargers and keep their readings up to date.

    Expects ``self.config``, ``self.data``, ``self.api``, ``self.chargers`` and
    ``self._charger_failures`` to be set up by the owning class's ``__init__``.
    """

    # Attributes provided by HiveSession.__init__
    api: Any
    config: Any
    data: Any
    chargers: dict[str, dict]
    _charger_failures: int

    async def _fetch_chargers(self) -> dict[str, dict] | None:
        """Return the home's EV chargers, or None if they could not be read."""
        if not self.config.home_id:
            return None
        try:
            resp = await self.api.get_nodes(self.config.home_id)
            return parse_chargers(resp["parsed"]["nodes"])
        except (asyncio.TimeoutError, *_CHARGER_ERRORS) as err:
            _LOGGER.debug("Could not read EV chargers: %s", type(err).__name__)
            return None

    async def discover_chargers(self) -> None:
        """Look for EV chargers once, when the session starts.

        Homes without a charger are not asked again, so they make no extra
        requests while polling.
        """
        if self.config.file:
            return
        chargers = await self._fetch_chargers()
        if chargers is None:
            _LOGGER.warning(
                "Could not check for Hive EV chargers. Other devices are not "
                "affected. If you have a charger, restart the session to try again."
            )
            return
        self.chargers = chargers
        self.add_chargers()

    async def update_chargers(self) -> None:
        """Refresh the readings of the chargers found at start-up."""
        if not self.chargers:
            return
        latest = await self._fetch_chargers()
        if latest is None:
            self._charger_failures += 1
            if self._charger_failures < MAX_CHARGER_FAILURES:
                return
            latest = {}
        else:
            self._charger_failures = 0
        for charger_id, charger in self.chargers.items():
            if charger_id in latest:
                self.chargers[charger_id] = latest[charger_id]
            else:
                props = {**charger["props"], "online": False}
                self.chargers[charger_id] = {**charger, "props": props}
        self.add_chargers()

    def add_chargers(self) -> None:
        """Put the chargers alongside the devices and products from Hive."""
        self.data.devices.update(self.chargers)
        self.data.products.update(self.chargers)
