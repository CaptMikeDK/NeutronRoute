"""Tests for jump_range.JumpRange: loadout parsing, live fuel/cargo feed, boosts.

The real API (verified against the module source):
* ``note_loadout(entry)``   - journal Loadout event
* ``note_status(entry)``    - EDMC dashboard_entry / Status.json shape
* ``note_boost(value)``     - journal JetConeBoost
* ``note_injection(name)``  - journal Synthesis (FSD injection)
* ``jump_completed(dist)``  - FSDJump etc.: spend boost, infer guardian
* ``current_jump_range()``  - live range or None
* ``guardian_infer_on(d)``  - booster inference from a long jump
"""

from __future__ import annotations

from jump_range import (
    _FLAG_IN_MAINSHIP,
    _FLAG_IN_SRV,
    _FSD_INJECTION_BOOST,
    _GUARDIAN_BOOST_LY,
    JumpRange,
)

SHIP_FLAG = _FLAG_IN_MAINSHIP


def _fsd_module(size=5, rating=5, slot="FrameShiftDrive", engineering=None):
    mod = {
        "Slot": slot,
        "Item": f"int_hypervdrive_size{size}_class{rating}",
        "On": True,
        "Engineering": engineering or {},
    }
    return mod


def _loadout_entry(max_jump_range=100.0, unladen=400.0, modules=None):
    return {
        "MaxJumpRange": max_jump_range,
        "UnladenMass": unladen,
        "Modules": modules if modules is not None else [_fsd_module()],
    }


def _status(fuel_main=None, fuel_reserve=None, cargo=None, flags=SHIP_FLAG):
    entry: dict = {"Flags": flags}
    fuel: dict = {}
    if fuel_main is not None:
        fuel["FuelMain"] = fuel_main
    if fuel_reserve is not None:
        fuel["FuelReservoir"] = fuel_reserve
    if fuel_main is not None or fuel_reserve is not None:
        entry["Fuel"] = fuel
    if cargo is not None:
        entry["Cargo"] = cargo
    return entry


def _ready(**kw):
    """A JumpRange with a known 5A FSD, 100 ly MaxJumpRange, 400 t unladen."""
    jr = JumpRange()
    jr.note_loadout(_loadout_entry(**kw))
    return jr


class TestNoteLoadout:
    def test_parses_max_jump_range_and_unladen(self):
        jr = _ready(max_jump_range=123.4, unladen=456.7)
        assert jr.max_jump_range == 123.4
        assert jr.unladen_mass == 456.7

    def test_5a_fsd_max_fuel_is_5_tonnes(self):
        jr = _ready()
        assert jr.max_fuel_per_jump == 5.0  # size 5, rating 5 (A) -> index 4

    def test_5d_fsd_max_fuel(self):
        jr = _ready(modules=[_fsd_module(size=5, rating=4)])
        assert jr.max_fuel_per_jump == 4.1

    def test_3a_fsd_max_fuel(self):
        jr = _ready(modules=[_fsd_module(size=3, rating=5)])
        assert jr.max_fuel_per_jump == 1.8

    def test_fsd_power_from_size(self):
        jr = _ready(modules=[_fsd_module(size=5, rating=5)])
        assert jr.fsd_power == 2.45
        jr2 = _ready(modules=[_fsd_module(size=7, rating=5)])
        assert jr2.fsd_power == 2.75

    def test_missing_rating_defaults_to_5(self):
        mod = {"Slot": "FrameShiftDrive", "Item": "int_hypervdrive_size5", "On": True}
        jr = _ready(modules=[mod])
        assert jr.max_fuel_per_jump == 5.0

    def test_engineering_max_fuel_per_jump_modifier_overrides(self):
        eng = {"Modifiers": [{"Label": "MaxFuelPerJump", "Value": 6.2}]}
        jr = _ready(modules=[_fsd_module(engineering=eng)])
        assert jr.max_fuel_per_jump == 6.2

    def test_engineering_bad_modifier_value_ignored(self):
        eng = {"Modifiers": [{"Label": "MaxFuelPerJump", "Value": "abc"}]}
        jr = _ready(modules=[_fsd_module(engineering=eng)])
        assert jr.max_fuel_per_jump == 5.0

    def test_no_fsd_module_falls_back_to_3_t(self):
        jr = _ready(modules=[{"Slot": "PowerPlant", "Item": "int_powerplant_size7_class5"}])
        assert jr.max_fuel_per_jump == 3.0

    def test_missing_max_jump_range_is_none(self):
        entry = _loadout_entry()
        entry.pop("MaxJumpRange")
        jr = JumpRange()
        jr.note_loadout(entry)
        assert jr.max_jump_range is None

    def test_bad_numeric_fields_do_not_raise(self):
        jr = JumpRange()
        jr.note_loadout({"MaxJumpRange": "abc", "UnladenMass": None, "Modules": []})
        assert jr.max_jump_range is None
        assert jr.unladen_mass is None

    def test_no_modules_key_is_noop_safe(self):
        jr = JumpRange()
        jr.note_loadout({"MaxJumpRange": 50.0, "UnladenMass": 300.0})
        assert jr.max_jump_range == 50.0
        assert jr.max_fuel_per_jump == 3.0

    def test_guardian_booster_fitted_and_on(self):
        mods = [_fsd_module(), {"Slot": "Armour", "Item": "guardianfsdbooster_size3_class1", "On": True}]
        jr = _ready(modules=mods)
        assert jr.guardian_fitted_ly == _GUARDIAN_BOOST_LY[3]  # 7.75
        assert jr.guardian_in_maxjr is True
        assert jr.guardian_active is True

    def test_guardian_booster_fitted_off(self):
        mods = [_fsd_module(), {"Slot": "Armour", "Item": "guardianfsdbooster_size3_class1", "On": False}]
        jr = _ready(modules=mods)
        assert jr.guardian_fitted_ly == 7.75
        assert jr.guardian_in_maxjr is False
        assert jr.guardian_active is False

    def test_guardian_booster_on_key_missing_counts_as_on(self):
        mods = [_fsd_module(), {"Slot": "Armour", "Item": "guardianfsdbooster_size2_class1"}]
        jr = _ready(modules=mods)
        assert jr.guardian_in_maxjr is True

    def test_guardian_table_values(self):
        assert _GUARDIAN_BOOST_LY == {1: 4.0, 2: 6.0, 3: 7.75, 4: 9.25, 5: 10.5}

    def test_injection_table_values(self):
        assert _FSD_INJECTION_BOOST == {"fsd basic": 1.25, "fsd standard": 1.5, "fsd premium": 2.0}


class TestNoteStatus:
    def test_fuel_synced_while_in_ship(self):
        jr = _ready()
        jr.note_status(_status(fuel_main=32.0, fuel_reserve=4.0, cargo=10.0))
        assert jr.fuel_main == 32.0
        assert jr.fuel_reserve == 4.0
        assert jr.cargo == 10.0
        assert jr.vehicle == "ship"

    def test_flags_zero_still_syncs(self):
        # vehicle defaults to "ship"; a status without flags bits keeps syncing.
        jr = _ready()
        jr.note_status(_status(fuel_main=10.0, flags=0))
        assert jr.fuel_main == 10.0

    def test_srv_status_does_not_clobber_fuel(self):
        jr = _ready()
        jr.note_status(_status(fuel_main=32.0))
        jr.note_status(_status(fuel_main=0.0, fuel_reserve=64.0, flags=_FLAG_IN_SRV))
        assert jr.vehicle == "srv"
        assert jr.fuel_main == 32.0  # unchanged
        assert jr.fuel_reserve is None  # SRV feed never synced

    def test_fighter_status_does_not_clobber_fuel(self):
        jr = _ready()
        jr.note_status(_status(fuel_main=32.0))
        jr.note_status(_status(fuel_main=0.0, flags=1 << 25))
        assert jr.vehicle == "slf"
        assert jr.fuel_main == 32.0

    def test_back_to_ship_syncs_again(self):
        jr = _ready()
        jr.note_status(_status(fuel_main=10.0, flags=_FLAG_IN_SRV))
        jr.note_status(_status(fuel_main=20.0, flags=SHIP_FLAG))
        assert jr.fuel_main == 20.0

    def test_cargo_zero_explicit(self):
        jr = _ready()
        jr.note_status({"Cargo": 0, "Flags": SHIP_FLAG})
        assert jr.cargo == 0.0

    def test_missing_fields_leave_defaults(self):
        jr = _ready()
        jr.note_status({"Flags": SHIP_FLAG})
        assert jr.fuel_main is None
        assert jr.cargo == 0.0


class TestCurrentJumpRange:
    def test_none_without_loadout(self):
        jr = JumpRange()
        assert jr.current_jump_range() is None

    def test_none_without_fuel(self):
        jr = _ready()
        assert jr.current_jump_range() is None  # fuel_main is None

    def test_full_tank_no_cargo(self):
        jr = _ready()
        jr.note_status(_status(fuel_main=32.0, fuel_reserve=0.0, cargo=0.0))
        # base=100, mass=400+32+0+0=432, rng=100*(400+5)/432 = 405/4.32 = 93.75
        assert jr.current_jump_range() == 93.75

    def test_cargo_reduces_range(self):
        jr = _ready()
        jr.note_status(_status(fuel_main=32.0, cargo=100.0))
        # mass = 400+32+100 = 532; rng = 100*405/532 = 76.127...
        expected = 100 * (400 + 5.0) / (400 + 32 + 100)
        assert jr.current_jump_range() == round(expected, 2)

    def test_low_fuel_penalised(self):
        jr = _ready()
        jr.note_status(_status(fuel_main=2.0, cargo=0.0))
        # fuel_main (2) < fmax (5): rng *= (2/5)^(1/2.45)
        base_rng = 100 * (400 + 5.0) / (400 + 2.0)
        expected = base_rng * (2.0 / 5.0) ** (1.0 / 2.45)
        assert jr.current_jump_range() == round(expected, 2)

    def test_zero_fuel_returns_zero(self):
        jr = _ready()
        jr.note_status(_status(fuel_main=0.0))
        assert jr.current_jump_range() == 0.0

    def test_reserve_counts_towards_mass(self):
        jr = _ready()
        jr.note_status(_status(fuel_main=32.0, fuel_reserve=10.0))
        expected = 100 * (400 + 5.0) / (400 + 32 + 10)
        assert jr.current_jump_range() == round(expected, 2)

    def test_guardian_booster_active_adds_flat_ly(self):
        mods = [_fsd_module(), {"Slot": "Armour", "Item": "guardianfsdbooster_size3_class1", "On": True}]
        jr = _ready(modules=mods, max_jump_range=100.0)
        jr.note_status(_status(fuel_main=32.0))
        # guardian_in_maxjr -> base = 100 - 7.75 = 92.25; then +7.75 back at the end
        base = 100.0 - 7.75
        rng = base * (400 + 5.0) / (400 + 32)
        expected = round((rng + 7.75) * 1.0, 2)
        assert jr.current_jump_range() == expected

    def test_guardian_fitted_off_not_added(self):
        mods = [_fsd_module(), {"Slot": "Armour", "Item": "guardianfsdbooster_size3_class1", "On": False}]
        jr = _ready(modules=mods)
        jr.note_status(_status(fuel_main=32.0))
        rng = 100.0 * (400 + 5.0) / (400 + 32)
        assert jr.current_jump_range() == round(rng, 2)

    def test_boost_multiplies_everything(self):
        jr = _ready()
        jr.note_status(_status(fuel_main=32.0))
        jr2 = _ready()
        jr2.note_status(_status(fuel_main=32.0))
        unboosted = jr2.current_jump_range()
        jr.note_boost(1.05)
        assert jr.current_jump_range() == round(unboosted * 1.05, 2)

    def test_boost_with_guardian_multiplies_sum(self):
        mods = [_fsd_module(), {"Slot": "Armour", "Item": "guardianfsdbooster_size3_class1", "On": True}]
        jr = _ready(modules=mods)
        jr.note_status(_status(fuel_main=32.0))
        jr.note_boost(2.0)
        base = 100.0 - 7.75
        rng = base * (400 + 5.0) / (400 + 32)
        expected = round((rng + 7.75) * 2.0, 2)
        assert jr.current_jump_range() == expected


class TestBoosts:
    def test_jet_cone_boost_applies(self):
        jr = _ready()
        jr.note_boost(1.05)
        assert jr.boost == 1.05

    def test_jet_cone_boost_below_one_ignored(self):
        jr = _ready()
        jr.note_boost(0.5)
        assert jr.boost == 1.0

    def test_jet_cone_boost_exactly_one_ignored(self):
        jr = _ready()
        jr.note_boost(1.0)
        assert jr.boost == 1.0

    def test_injection_applies_when_unboosted(self):
        jr = _ready()
        jr.note_injection("FSD Basic")  # case/space insensitive
        assert jr.boost == 1.25

    def test_injection_premium(self):
        jr = _ready()
        jr.note_injection("fsd premium")
        assert jr.boost == 2.0

    def test_injection_unknown_name_no_boost(self):
        jr = _ready()
        jr.note_injection("Not A Real Charge")
        assert jr.boost == 1.0

    def test_injection_does_not_stack_on_jet_cone(self):
        jr = _ready()
        jr.note_boost(1.05)
        jr.note_injection("fsd premium")
        assert jr.boost == 1.05  # jet cone wins; injection skipped

    def test_jet_cone_after_injection_replaces(self):
        jr = _ready()
        jr.note_injection("fsd basic")
        jr.note_boost(1.1)
        assert jr.boost == 1.1


class TestJumpCompleted:
    def test_boost_reset(self):
        jr = _ready()
        jr.note_boost(1.05)
        jr.jump_completed()
        assert jr.boost == 1.0

    def test_guardian_inferred_from_long_jump(self):
        mods = [_fsd_module(), {"Slot": "Armour", "Item": "guardianfsdbooster_size3_class1", "On": False}]
        jr = _ready(modules=mods)
        jr.note_status(_status(fuel_main=32.0))
        assert jr.guardian_active is False
        rng_off = jr.current_jump_range()
        # A jump longer than rng_off * 1.01 + 0.2 implies the booster is on.
        jr.jump_completed(rng_off * 1.05 + 1.0)
        assert jr.guardian_active is True

    def test_short_jump_does_not_infer(self):
        mods = [_fsd_module(), {"Slot": "Armour", "Item": "guardianfsdbooster_size3_class1", "On": False}]
        jr = _ready(modules=mods)
        jr.note_status(_status(fuel_main=32.0))
        jr.jump_completed(10.0)
        assert jr.guardian_active is False

    def test_inference_skipped_while_boosted(self):
        mods = [_fsd_module(), {"Slot": "Armour", "Item": "guardianfsdbooster_size3_class1", "On": False}]
        jr = _ready(modules=mods)
        jr.note_status(_status(fuel_main=32.0))
        jr.note_boost(1.05)
        jr.guardian_infer_on(9999.0)
        assert jr.guardian_active is False  # boost > 1 blocks inference

    def test_inference_skipped_without_booster(self):
        jr = _ready()  # no guardian module
        jr.note_status(_status(fuel_main=32.0))
        jr.guardian_infer_on(9999.0)
        assert jr.guardian_active is False

    def test_inference_idempotent_once_active(self):
        mods = [_fsd_module(), {"Slot": "Armour", "Item": "guardianfsdbooster_size3_class1", "On": False}]
        jr = _ready(modules=mods)
        jr.note_status(_status(fuel_main=32.0))
        jr.guardian_infer_on(999.0)
        assert jr.guardian_active is True
        jr.guardian_infer_on(999.0)  # no crash, stays on
        assert jr.guardian_active is True

    def test_no_distance_only_resets_boost(self):
        jr = _ready()
        jr.note_boost(1.05)
        jr.jump_completed(None)
        assert jr.boost == 1.0
