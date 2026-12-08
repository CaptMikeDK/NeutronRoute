"""Live jump-range calculation for the NeutronRoute plugin.

The game's Loadout event gives an optimistic MaxJumpRange;
the live range scales that by (reference mass / current mass) using fuel
and cargo from EDMC's dashboard feed (Status.json), plus a Guardian FSD
Booster flat bonus and an optional jet-cone / FSD-injection supercharge.

Inputs:
* ``note_loadout(entry)``  - journal Loadout event
* ``note_status(entry)``   - EDMC ``dashboard_entry()`` payload
* ``note_boost(value)``    - journal JetConeBoost event
* ``note_injection(name)`` - journal Synthesis event (FSD injection)
* ``jump_completed(distance_ly)`` - journal FSDJump (resets boost, infers
  Guardian booster state)

Thread safety: callers (load.py) hold their own lock around mutations;
this class does not lock internally.
"""

from __future__ import annotations

import re
from typing import Any

# --- FSD tables (size, rating 1=E..5=A) -> max fuel per jump, tonnes -------
_FSD_MAX_FUEL: dict[int, list[float]] = {
    2: [0.6, 0.6, 0.6, 0.8, 0.9],
    3: [1.2, 1.2, 1.2, 1.5, 1.8],
    4: [2.0, 2.0, 2.0, 2.5, 3.0],
    5: [3.3, 3.3, 3.3, 4.1, 5.0],
    6: [5.3, 5.3, 5.3, 6.6, 8.0],
    7: [8.5, 8.5, 8.5, 10.6, 12.8],
}
_FSD_POWER: dict[int, float] = {1: 2.0, 2: 2.0, 3: 2.15, 4: 2.3, 5: 2.45, 6: 2.6, 7: 2.75, 8: 2.9}
_GUARDIAN_BOOST_LY: dict[int, float] = {1: 4.0, 2: 6.0, 3: 7.75, 4: 9.25, 5: 10.5}
_FSD_INJECTION_BOOST = {"fsd basic": 1.25, "fsd standard": 1.5, "fsd premium": 2.0}

# Status.json Flags bits (only the ones that matter for fuel context).
_FLAG_IN_MAINSHIP = 1 << 24
_FLAG_IN_FIGHTER = 1 << 25
_FLAG_IN_SRV = 1 << 26


class JumpRange:
    """Loadout-derived ship stats plus the live fuel/cargo feed."""

    def __init__(self) -> None:
        # Loadout-derived (from the journal Loadout event).
        self.max_jump_range: float | None = None
        self.unladen_mass: float | None = None
        self.max_fuel_per_jump: float | None = None
        self.fsd_power: float = 2.45
        self.guardian_fitted_ly: float = 0.0
        self.guardian_in_maxjr: bool = False  # booster was ON in the last Loadout
        self.guardian_active: bool = False  # we believe it is ON now
        # Live feed (EDMC dashboard_entry / Status.json).
        self.fuel_main: float | None = None
        self.fuel_reserve: float | None = None
        self.cargo: float = 0.0
        self.vehicle: str = "ship"  # "ship" | "srv" | "slf" | "onfoot" | ...
        # Jet-cone / FSD-injection supercharge; consumed by the next jump.
        self.boost: float = 1.0

    # --- inputs ---------------------------------------------------------

    def note_loadout(self, entry: dict[str, Any]) -> None:
        """Pick the jump-range inputs out of a journal Loadout event."""
        try:
            max_range = float(entry.get("MaxJumpRange") or 0) or None
            unladen = float(entry.get("UnladenMass") or 0) or None
        except (TypeError, ValueError):
            max_range = unladen = None
        max_fuel, power, guardian, guardian_on = None, 2.45, 0.0, False
        for mod in entry.get("Modules") or []:
            item = str(mod.get("Item") or "").lower()
            m = re.search(r"size(\d)", item)
            size = int(m.group(1)) if m else None
            if "guardianfsdbooster" in item and size:
                guardian = _GUARDIAN_BOOST_LY.get(size, 0.0)
                guardian_on = mod.get("On", True) is not False
            elif str(mod.get("Slot") or "").lower() == "frameshiftdrive" or item.startswith("int_hyperdrive"):
                r = re.search(r"class(\d)", item)
                rating = int(r.group(1)) if r else 5
                if size:
                    power = _FSD_POWER.get(size, 2.45)
                    row = _FSD_MAX_FUEL.get(size)
                    if row and 1 <= rating <= 5:
                        max_fuel = row[rating - 1]
                    else:
                        max_fuel = max(0.6, size * 1.2)
                for mod_eng in (mod.get("Engineering") or {}).get("Modifiers") or []:
                    if mod_eng.get("Label") == "MaxFuelPerJump":
                        try:
                            max_fuel = float(mod_eng.get("Value"))
                        except (TypeError, ValueError):
                            pass
        self.max_jump_range = max_range
        self.unladen_mass = unladen
        self.max_fuel_per_jump = max_fuel or 3.0
        self.fsd_power = power
        self.guardian_fitted_ly = guardian
        self.guardian_in_maxjr = bool(guardian and guardian_on)
        self.guardian_active = bool(guardian and guardian_on)

    def note_status(self, entry: dict[str, Any]) -> None:
        """Update fuel/cargo/vehicle from an EDMC ``dashboard_entry`` payload.

        Fields mirror Status.json: ``Fuel.FuelMain``, ``Fuel.FuelReservoir``,
        ``Cargo`` and the ``Flags`` bitmask.

        Fuel is only trusted while in the ship itself: the SRV reports its
        own fuel (FuelMain=0, FuelReservoir=SRV fuel), so syncing then would
        clobber the ship's last-known values with nonsense.
        """
        fuel = entry.get("Fuel") or {}
        raw_main = fuel.get("FuelMain")
        raw_reserve = fuel.get("FuelReservoir")
        raw_cargo = entry.get("Cargo")
        flags = entry.get("Flags", 0)
        if flags & _FLAG_IN_FIGHTER:
            self.vehicle = "slf"
        elif flags & _FLAG_IN_SRV:
            self.vehicle = "srv"
        elif flags & _FLAG_IN_MAINSHIP:
            self.vehicle = "ship"
        if self.vehicle in (None, "ship"):
            if raw_main is not None:
                self.fuel_main = raw_main
            if raw_reserve is not None:
                self.fuel_reserve = raw_reserve
            if raw_cargo is not None:
                self.cargo = raw_cargo or 0.0

    def note_boost(self, value: float) -> None:
        """Journal JetConeBoost: supercharge the FSD for the next jump."""
        if value > 1:
            self.boost = value

    def note_injection(self, name: str) -> None:
        """Journal Synthesis: an FSD injection charge (doesn't stack with a
        jet-cone supercharge)."""
        inj = _FSD_INJECTION_BOOST.get(name.strip().lower())
        if inj and self.boost <= 1.0:
            self.boost = inj

    def jump_completed(self, distance_ly: float | None = None) -> None:
        """Journal FSDJump/CarrierJump/LoadGame/Died/Shutdown: the boost is
        spent; a long jump implies the Guardian booster must be back on."""
        if distance_ly is not None:
            self.guardian_infer_on(distance_ly)
        self.boost = 1.0

    # --- outputs ----------------------------------------------------------

    def current_jump_range(self) -> float | None:
        """Live jump range in LY for the current fuel and cargo, or None.

        ``fuel_main``/``fuel_reserve``/``cargo`` are the trusted values kept
        by :meth:`note_status` (only synced while in the ship).
        """
        try:
            max_range = self.max_jump_range
            unladen = self.unladen_mass
            fmax = self.max_fuel_per_jump
            if not max_range or not unladen or self.fuel_main is None:
                return None
            fuel_main = float(self.fuel_main)
            base = max_range - (self.guardian_fitted_ly if self.guardian_in_maxjr else 0.0)
            if base <= 0:
                return None
            mass_now = unladen + fuel_main + float(self.fuel_reserve or 0) + float(self.cargo or 0)
            rng = base * (unladen + fmax) / mass_now
            if fuel_main <= 0:
                return 0.0
            if fuel_main < fmax:
                rng *= (fuel_main / fmax) ** (1.0 / self.fsd_power)
            guardian = self.guardian_fitted_ly if self.guardian_active else 0.0
            # The supercharge multiplies the whole range, Guardian booster
            # included (checked against the game: 92.5 LY x6 = 555 LY).
            return round((rng + guardian) * self.boost, 2)
        except (TypeError, ValueError, ZeroDivisionError):
            return None

    def guardian_infer_on(self, distance_ly: float) -> None:
        """The booster's on/off switch isn't journalled. If the last Loadout
        said it was off, but you've plotted (or made) a jump longer than you
        could manage without it, it must be back on."""
        if not self.guardian_fitted_ly or self.guardian_active or self.boost > 1.0:
            return
        rng_off = self.current_jump_range()
        if rng_off and distance_ly > rng_off * 1.01 + 0.2:
            self.guardian_active = True
