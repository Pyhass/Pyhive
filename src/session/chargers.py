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
# Chargers are only looked for at start-up, so one lost request is tried again.
DISCOVERY_ATTEMPTS = 2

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

    The full list of nodes is large, so it is only read at start-up. Updates
    ask for the charger alone, which also leaves out the SIM and PIN details.
    """

    # Attributes provided by HiveSession.__init__
    api: Any
    config: Any
    data: Any
    chargers: dict[str, dict]
    _charger_failures: dict[str, int]

    async def _fetch_chargers(self, request: Any, item_id: str) -> dict | None:
        """Return the EV chargers in a reply, or None if it could not be read."""
        try:
            resp = await request(item_id)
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
        chargers = None
        if self.config.home_id:
            for _ in range(DISCOVERY_ATTEMPTS):
                chargers = await self._fetch_chargers(
                    self.api.get_nodes, self.config.home_id
                )
                if chargers is not None:
                    break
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
        for charger_id, charger in self.chargers.items():
            found = await self._fetch_chargers(self.api.get_node, charger_id)
            latest = (found or {}).get(charger_id)
            if latest:
                self._charger_failures.pop(charger_id, None)
                # These come from another node, which is only read at start-up.
                for key in ("model", "manufacturer", "version"):
                    latest["props"][key] = charger["props"][key]
                self.chargers[charger_id] = latest
                continue
            failures = self._charger_failures.get(charger_id, 0) + 1
            self._charger_failures[charger_id] = failures
            if failures >= MAX_CHARGER_FAILURES:
                props = {**charger["props"], "online": False}
                self.chargers[charger_id] = {**charger, "props": props}
        self.add_chargers()

    def add_chargers(self) -> None:
        """Put the chargers alongside the devices and products from Hive."""
        self.data.devices.update(self.chargers)
        self.data.products.update(self.chargers)
