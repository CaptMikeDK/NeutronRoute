"""Tests for neutron_config: key constants, defaults, and Settings parsing."""

from __future__ import annotations

import pytest

from neutron_config import (
    ALL_KEYS,
    DEFAULTS,
    KEY_AUTOASK,
    KEY_AUTOLOT,
    KEY_COPY,
    KEY_ENABLED,
    KEY_MIN_LY,
    KEY_SUPERCHARGE,
    Settings,
    _as_flag,
)


class TestKeysAndDefaults:
    def test_all_keys_cover_every_default(self):
        assert set(DEFAULTS) == set(ALL_KEYS)

    def test_keys_use_the_neutronroute_namespace(self):
        # Must never collide with other plugins' keys.
        for key in ALL_KEYS:
            assert key.startswith("neutronroute_")

    def test_autoplot_defaults_off(self):
        # Non-negotiable: SendInput auto-plot ships disabled.
        assert DEFAULTS[KEY_AUTOLOT] == "0"
        assert Settings().autoplot is False

    def test_autoask_defaults_on(self):
        # Auto-plot-on-long-route ships enabled (the user's explicit request).
        assert DEFAULTS[KEY_AUTOASK] == "1"
        assert Settings().autoask is True

    def test_default_values(self):
        s = Settings()
        assert s.enabled is True
        assert s.min_ly == 1000.0
        assert s.supercharge == 4
        assert s.copy is True
        assert s.autoplot is False
        assert s.autoask is True
        assert s.autoplot_delay_ms == 400
        assert s.panel_x == 24
        assert s.panel_y == 24
        assert s.show_idle is False
        assert s.route_btn_x == 62.0
        assert s.route_btn_y == 93.0


class TestAsFlag:
    @pytest.mark.parametrize("value", ["1", "yes", "true", "", "  ", "on", 1, True])
    def test_on_unless_exactly_zero(self, value):
        assert _as_flag(value, False) is True

    @pytest.mark.parametrize("value", ["0", " 0 ", "0.0"])
    def test_zero_variants(self, value):
        # Only the exact string "0" (after strip) means off; "0.0" is ON.
        assert _as_flag(value, True) is (value.strip() != "0")

    def test_none_uses_default(self):
        assert _as_flag(None, True) is True
        assert _as_flag(None, False) is False


class TestSettingsFromMapping:
    def test_empty_mapping_gives_defaults(self):
        assert Settings.from_mapping({}) == Settings()

    def test_missing_keys_fall_back_per_key(self):
        s = Settings.from_mapping({KEY_MIN_LY: "2500"})
        assert s.min_ly == 2500.0
        assert s.enabled is True  # default
        assert s.autoplot is False  # default off

    def test_empty_string_value_falls_back_to_default(self):
        s = Settings.from_mapping({KEY_MIN_LY: "", KEY_ENABLED: "  "})
        assert s.min_ly == 1000.0
        assert s.enabled is True

    def test_flags_off_with_zero(self):
        s = Settings.from_mapping({KEY_ENABLED: "0", KEY_COPY: "0"})
        assert s.enabled is False
        assert s.copy is False

    @pytest.mark.parametrize("value,expected", [("4", 4), ("6", 6), ("5", 4), ("0", 4), ("99", 4), ("abc", 4)])
    def test_supercharge_coerced_to_4_or_6(self, value, expected):
        s = Settings.from_mapping({KEY_SUPERCHARGE: value})
        assert s.supercharge == expected

    def test_autoplot_delay_negative_clamped_to_zero(self):
        s = Settings.from_mapping({"neutronroute_autoplot_delay": "-100"})
        assert s.autoplot_delay_ms == 0

    def test_numeric_strings_parsed(self):
        s = Settings.from_mapping(
            {
                "neutronroute_min_ly": "1500.5",
                "neutronroute_panel_x": "100",
                "neutronroute_route_btn_x": "55.5",
            }
        )
        assert s.min_ly == 1500.5
        assert s.panel_x == 100
        assert s.route_btn_x == 55.5

    def test_garbage_numbers_fall_back(self):
        s = Settings.from_mapping({"neutronroute_min_ly": "abc", "neutronroute_panel_x": "x,y"})
        assert s.min_ly == 1000.0
        assert s.panel_x == 24

    def test_settings_is_frozen(self):
        import dataclasses

        s = Settings()
        with pytest.raises(dataclasses.FrozenInstanceError):
            s.enabled = False  # type: ignore[misc]
