"""Route state for the NeutronRoute plugin.

Owns the ``neutron_route`` dict and its JSON persistence across EDMC
restarts.

The state is a plain dict so it serialises cleanly to JSON and can be
inspected/modified by other modules without indirection.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any

log = logging.getLogger("NeutronRoute")

#: Persistent keys saved to disk (the rest are runtime-only).
PERSISTED_KEYS = (
    "active",
    "jumps",
    "index",
    "origin",
    "destination",
    "total_jumps",
    "total_distance",
    "via",
    "seq",
)


class RouteState:
    """Thread-safe route state with JSON persistence.

    The ``data`` attribute is the canonical state dict. Other modules
    read/write it directly (under the lock when mutating from threads).
    """

    def __init__(self, state_path: str | None = None):
        self._lock = threading.RLock()
        self._state_path = state_path
        self.data: dict[str, Any] = {
            "active": False,
            "status": "",  # "", "plotting", "ready", "waiting", "failed"
            "message": "",
            "jumps": [],  # [{"system", "x", "y", "z", "distance_jumped", "distance_left", "jumps", "neutron_star", "id64"}]
            "index": 0,
            "origin": None,
            "destination": None,
            "total_jumps": 0,
            "total_distance": 0.0,
            "via": [],
            "seq": 0,
            "autoplot": False,
            "autoplot_state": "",  # "", "sent", "failed"
            "autoplot_msg": "",
        }

    def save(self) -> None:
        """Persist the route to disk (atomic write via tmp + replace)."""
        if not self._state_path:
            return
        try:
            with self._lock:
                snap = {k: self.data[k] for k in PERSISTED_KEYS}
            tmp = self._state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(snap, f)
            os.replace(tmp, self._state_path)
        except Exception as e:
            log.debug("neutron state save failed: %r", e)

    def load(self) -> None:
        """Load the route from disk if it exists and is active."""
        if not self._state_path or not os.path.isfile(self._state_path):
            return
        try:
            with open(self._state_path, "r", encoding="utf-8") as f:
                snap = json.load(f)
            if not isinstance(snap, dict) or not snap.get("active"):
                return
            with self._lock:
                for k in PERSISTED_KEYS:
                    if k in snap:
                        self.data[k] = snap[k]
                if self.data["jumps"]:
                    self.data["status"] = "ready"
        except Exception as e:
            log.debug("neutron state load failed: %r", e)

    def clear(self) -> None:
        """Reset the route to an empty state (keeps the same dict object)."""
        with self._lock:
            self.data.update(
                {
                    "active": False,
                    "status": "",
                    "message": "",
                    "jumps": [],
                    "index": 0,
                    "origin": None,
                    "destination": None,
                    "total_jumps": 0,
                    "total_distance": 0.0,
                    "via": [],
                    "seq": self.data["seq"] + 1,
                    "autoplot": False,
                    "autoplot_state": "",
                    "autoplot_msg": "",
                }
            )
