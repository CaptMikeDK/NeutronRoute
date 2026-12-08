"""Configuration for the NeutronRoute EDMC plugin.

Own config namespace (``neutronroute_*``) so nothing collides with other
plugins' keys. Values live in EDMC's persistent config (``config.cfg``) and
are read through ``neutron_config.Settings.from_mapping``.

Flag semantics: a flag is ON unless its value is
exactly ``"0"``; anything else (including empty/missing) counts as ON for
keys whose default is ON.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# --- EDMC config keys -----------------------------------------------------
KEY_ENABLED = "neutronroute_enabled"
KEY_MIN_LY = "neutronroute_min_ly"
KEY_SUPERCHARGE = "neutronroute_supercharge"
KEY_COPY = "neutronroute_copy"
KEY_AUTOLOT = "neutronroute_autoplot"
KEY_AUTOLOT_DELAY = "neutronroute_autoplot_delay"
KEY_AUTOASK = "neutronroute_autoask"
KEY_PANEL_X = "neutronroute_panel_x"
KEY_PANEL_Y = "neutronroute_panel_y"
KEY_SHOW_IDLE = "neutronroute_show_idle"
KEY_ROUTE_BTN_X = "neutronroute_route_btn_x"
KEY_ROUTE_BTN_Y = "neutronroute_route_btn_y"

ALL_KEYS = (
    KEY_ENABLED,
    KEY_MIN_LY,
    KEY_SUPERCHARGE,
    KEY_COPY,
    KEY_AUTOLOT,
    KEY_AUTOLOT_DELAY,
    KEY_AUTOASK,
    KEY_PANEL_X,
    KEY_PANEL_Y,
    KEY_SHOW_IDLE,
    KEY_ROUTE_BTN_X,
    KEY_ROUTE_BTN_Y,
)

# Defaults: autoplot stays OFF by default (SendInput caveat), the panel
# anchor is in overlay screen pixels, and idle/off lines are hidden by
# default (the panel only speaks when it has something to say).
DEFAULTS: dict[str, str] = {
    KEY_ENABLED: "1",
    KEY_MIN_LY: "1000",
    KEY_SUPERCHARGE: "4",
    KEY_COPY: "1",
    KEY_AUTOLOT: "0",
    KEY_AUTOLOT_DELAY: "400",
    KEY_AUTOASK: "1",
    KEY_PANEL_X: "24",
    KEY_PANEL_Y: "24",
    KEY_SHOW_IDLE: "0",
    KEY_ROUTE_BTN_X: "62",
    KEY_ROUTE_BTN_Y: "93",
}


def _as_flag(value: Any, default_on: bool) -> bool:
    """Flag rule: ON unless the value is exactly '0'."""
    if value is None:
        return default_on
    return str(value).strip() != "0"


def _as_float(value: Any, default: float) -> float:
    try:
        return float(str(value).strip() or default)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int) -> int:
    try:
        return int(float(str(value).strip() or default))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Settings:
    """Typed view over the ``neutronroute_*`` config keys."""

    enabled: bool = True
    min_ly: float = 1000.0
    supercharge: int = 4
    copy: bool = True
    autoplot: bool = False
    autoplot_delay_ms: int = 400
    autoask: bool = True
    panel_x: int = 24
    panel_y: int = 24
    show_idle: bool = False
    route_btn_x: float = 62.0
    route_btn_y: float = 93.0

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any]) -> Settings:
        """Build settings from an EDMC ``config``-like mapping.

        Missing keys fall back to :data:`DEFAULTS`.
        """

        def raw(key: str) -> Any:
            value = values.get(key)
            if value is None or str(value).strip() == "":
                return DEFAULTS[key]
            return value

        supercharge = _as_int(raw(KEY_SUPERCHARGE), 4)
        if supercharge not in (4, 6):
            # Spansh only knows these two multipliers.
            supercharge = 4
        return cls(
            enabled=_as_flag(raw(KEY_ENABLED), True),
            min_ly=_as_float(raw(KEY_MIN_LY), 1000.0),
            supercharge=supercharge,
            copy=_as_flag(raw(KEY_COPY), True),
            autoplot=_as_flag(raw(KEY_AUTOLOT), False),
            autoplot_delay_ms=max(0, _as_int(raw(KEY_AUTOLOT_DELAY), 400)),
            autoask=_as_flag(raw(KEY_AUTOASK), True),
            panel_x=_as_int(raw(KEY_PANEL_X), 24),
            panel_y=_as_int(raw(KEY_PANEL_Y), 24),
            show_idle=_as_flag(raw(KEY_SHOW_IDLE), False),
            route_btn_x=_as_float(raw(KEY_ROUTE_BTN_X), 62.0),
            route_btn_y=_as_float(raw(KEY_ROUTE_BTN_Y), 93.0),
        )
