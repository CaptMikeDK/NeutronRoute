"""Tests for load.py orchestration: journal events, chat commands, plot
worker, autoplot arm/arrive, panel data, and plugin lifecycle.

The ``plugin`` fixture (conftest.py) yields the ``load`` module with every
global reset and the journal helpers patched out. EDMC hook signatures:

* ``journal_entry(cmdr, is_beta, system, station, entry, state)``
* ``dashboard_entry(cmdr, is_beta, entry)``
* ``cmdr_changed(cmdr, is_beta)``
* ``prefs_changed(cmdr, is_beta)``

Nothing here touches the network, clipboard, SendInput, or real journals:
``plot_route`` / ``plot_next_leg`` / ``_set_clipboard`` are monkeypatched.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from neutron_config import Settings
from neutron_hotkey import MOD_ALT, MOD_CONTROL, MOD_SHIFT, parse_hotkey

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _journal(plugin, entry: dict) -> None:
    """Feed one journal entry through the real EDMC hook signature."""
    plugin.journal_entry("CaptMIKE", False, "", "", entry, {})


def _dashboard(plugin, entry: dict) -> None:
    plugin.dashboard_entry("CaptMIKE", False, entry)


def _sendtext(plugin, message: str) -> None:
    _journal(plugin, {"event": "SendText", "Message": message})


def _activate_route(plugin, jumps, index=0, **extra):
    """Put an active route into the state (bypassing the plot worker)."""
    data = {
        "active": True,
        "status": "ready",
        "message": "",
        "jumps": jumps,
        "index": index,
        "origin": "Alpha Centauri",
        "destination": "Sol",
        "total_jumps": len(jumps),
        "total_distance": 1500.0,
        "via": [],
        "seq": 1,
        "autoplot": False,
        "autoplot_state": "",
        "autoplot_msg": "",
    }
    data.update(extra)
    plugin._state.data.update(data)


def _leg(system, **kw):
    leg = {
        "system": system,
        "x": 0.0,
        "y": 0.0,
        "z": 0.0,
        "distance_jumped": 100.0,
        "distance_left": 0.0,
        "jumps": 1,
        "neutron_star": True,
        "id64": 123,
    }
    leg.update(kw)
    return leg


def _mk_settings(**overrides) -> Settings:
    base = {
        "enabled": True,
        "min_ly": 0.0,
        "supercharge": 4,
        "copy": True,
        "autoplot": False,
        "autoplot_delay_ms": 10,
        "panel_x": 24,
        "panel_y": 24,
        "show_idle": False,
        "route_btn_x": 62.0,
        "route_btn_y": 93.0,
    }
    base.update(overrides)
    return Settings(**base)


def _fake_plot_result(n_legs=3, total_distance=1500.0, origin="Alpha Centauri", destination="Sol"):
    legs = [
        {
            "system": f"Leg{i}",
            "x": float(i),
            "y": 0.0,
            "z": 0.0,
            "distance_jumped": 100.0,
            "distance_left": float(n_legs - i - 1) * 100.0,
            "jumps": 1,
            "neutron_star": i % 2 == 0,
            "id64": 1000 + i,
        }
        for i in range(n_legs)
    ]
    return {
        "legs": legs,
        "origin": origin,
        "destination": destination,
        "total_distance": total_distance,
        "total_jumps": n_legs,
    }


@pytest.fixture
def patched(plugin, monkeypatch):
    """Patch every external side effect the orchestration can reach."""
    calls = {"plot_route": [], "plot_next_leg": [], "clipboard": [], "arm": []}

    def fake_plot_route(current, destination, jump_range, supercharge, via=(), **kw):
        calls["plot_route"].append((current, destination, jump_range, supercharge, tuple(via)))
        return _fake_plot_result()

    def fake_plot_next_leg(route, settings, log=print):
        calls["plot_next_leg"].append((route, settings))
        return True, "auto-plot sent"

    monkeypatch.setattr(plugin, "plot_route", fake_plot_route)
    monkeypatch.setattr(plugin, "plot_next_leg", fake_plot_next_leg)
    monkeypatch.setattr(plugin, "_set_clipboard", lambda text: calls["clipboard"].append(text) or True)
    real_arm = plugin._neutron_arm_autoplot

    def fake_arm():
        calls["arm"].append(True)
        real_arm()

    monkeypatch.setattr(plugin, "_neutron_arm_autoplot", fake_arm)
    return calls


# ---------------------------------------------------------------------------
# Journal events
# ---------------------------------------------------------------------------


class TestJournalLocation:
    def test_loadgame_feeds_loadout_and_spends_boost(self, plugin):
        plugin._jump_range.note_loadout(
            {
                "MaxJumpRange": 50.0,
                "UnladenMass": 250.0,
                "Modules": [],
            }
        )
        plugin._jump_range.note_boost(2.0)
        _journal(plugin, {"event": "LoadGame", "StarSystem": " Shinrarta Dezhra"})
        # LoadGame calls note_loadout + jump_completed (boost spent -> 1.0).
        assert plugin._jump_range.boost == 1.0

    def test_loadout_feeds_loadout(self, plugin):
        _journal(plugin, {"event": "Loadout", "MaxJumpRange": 42.0, "UnladenMass": 300.0, "Modules": []})
        assert plugin._jump_range.max_jump_range == 42.0

    def test_fsdjump_sets_current_and_locates(self, plugin):
        plugin._game_route.update(
            {
                "route": [
                    {"StarSystem": "A", "StarPos": [0.0, 0.0, 0.0]},
                    {"StarSystem": "B", "StarPos": [10.0, 0.0, 0.0]},
                ],
                "index": 0,
                "current": "A",
                "current_pos": [0.0, 0.0, 0.0],
            }
        )
        _journal(plugin, {"event": "FSDJump", "StarSystem": "B", "StarPos": [10.0, 0.0, 0.0], "JumpDist": 10.0})
        assert plugin._game_route["current"] == "B"
        assert plugin._game_route["index"] == 1

    def test_fsdjump_spends_boost_and_infers_guardian(self, plugin):
        plugin._jump_range.note_loadout({"MaxJumpRange": 20.0, "UnladenMass": 400.0, "Modules": []})
        plugin._jump_range.note_boost(2.0)
        _journal(plugin, {"event": "FSDJump", "StarSystem": "X", "StarPos": [0.0, 0.0, 0.0], "JumpDist": 100.0})
        assert plugin._jump_range.boost == 1.0

    def test_location_sets_current(self, plugin):
        _journal(plugin, {"event": "Location", "StarSystem": "Diaguangri", "StarPos": [1.0, 2.0, 3.0]})
        assert plugin._game_route["current"] == "Diaguangri"
        assert plugin._game_route["current_pos"] == [1.0, 2.0, 3.0]

    def test_location_off_route_keeps_index(self, plugin):
        plugin._game_route.update(
            {
                "route": [{"StarSystem": "A", "StarPos": [0.0, 0.0, 0.0]}],
                "index": 0,
                "current": "A",
                "current_pos": [0.0, 0.0, 0.0],
            }
        )
        _journal(plugin, {"event": "Location", "StarSystem": "Nowhere", "StarPos": [99.0, 99.0, 99.0]})
        assert plugin._game_route["index"] == 0

    def test_navrouteclear_clears_route(self, plugin):
        plugin._game_route.update({"route": [{"StarSystem": "A", "StarPos": [0.0, 0.0, 0.0]}], "index": 0})
        _journal(plugin, {"event": "NavRouteClear"})
        assert plugin._game_route["route"] == []
        assert plugin._game_route["index"] == 0

    def test_navroute_event_triggers_nav_route_load(self, plugin, monkeypatch):
        seen = []
        monkeypatch.setattr(plugin, "_nav_route_load", lambda *a, **kw: seen.append(True))
        _journal(plugin, {"event": "NavRoute"})
        assert seen == [True]

    def test_jetconeboost_sets_boost(self, plugin):
        _journal(plugin, {"event": "JetConeBoost", "BoostValue": 3.5})
        assert plugin._jump_range.boost == 3.5

    def test_jetconeboost_ignores_low_value(self, plugin):
        _journal(plugin, {"event": "JetConeBoost", "BoostValue": 0.5})
        assert plugin._jump_range.boost == 1.0

    def test_synthesis_feeds_injection(self, plugin):
        _journal(plugin, {"event": "Synthesis", "Name": "FSD Premium"})
        # FSD premium injection -> boost 2.0 (only applied when boost <= 1.0).
        assert plugin._jump_range.boost == 2.0

    def test_died_spends_boost(self, plugin):
        plugin._jump_range.note_boost(2.0)
        _journal(plugin, {"event": "Died"})
        assert plugin._jump_range.boost == 1.0

    def test_shutdown_spends_boost(self, plugin):
        plugin._jump_range.note_boost(2.0)
        _journal(plugin, {"event": "Shutdown"})
        assert plugin._jump_range.boost == 1.0

    def test_entry_without_event_is_ignored(self, plugin):
        _journal(plugin, {"Foo": "bar"})  # must not raise


class TestDashboardEntry:
    def test_dashboard_feeds_fuel(self, plugin):
        plugin._jump_range.note_loadout({"MaxJumpRange": 30.0, "UnladenMass": 500.0, "Modules": []})
        _dashboard(plugin, {"Fuel": {"FuelMain": 32.0, "FuelReservoir": 1.0}, "Cargo": 0, "Flags": 0})
        assert plugin._jump_range.fuel_main == 32.0
        assert plugin._jump_range.fuel_reserve == 1.0

    def test_dashboard_ignores_bad_entry(self, plugin):
        _dashboard(plugin, {"nonsense": True})  # must not raise


class TestCmdrChanged:
    def test_cmdr_changed_resets_state(self, plugin):
        _activate_route(plugin, [_leg("Leg1")])
        plugin._dismissed = "Sol"
        plugin._plotting = True
        plugin.cmdr_changed("OtherCMDR", False)
        assert plugin._cmdr == "OtherCMDR"
        assert plugin._dismissed is None
        assert plugin._plotting is False
        assert plugin._state.data.get("active") is False
        assert plugin._state.data.get("jumps") == []

    def test_cmdr_changed_keeps_name_when_empty(self, plugin):
        plugin.cmdr_changed("", False)
        assert plugin._cmdr == ""


# ---------------------------------------------------------------------------
# Chat commands (!nr ...) via the SendText journal path
# ---------------------------------------------------------------------------


def _wait_for(predicate, timeout=2.0, interval=0.02):
    """Poll ``predicate`` until true or timeout; returns the final value."""
    import time

    deadline = time.monotonic() + timeout
    value = predicate()
    while not value and time.monotonic() < deadline:
        time.sleep(interval)
        value = predicate()
    return value


def _feed_range(plugin, max_jump_range=50.0, fuel_main=32.0):
    """Give the jump-range model enough data for a valid range."""
    plugin._jump_range.note_loadout({"MaxJumpRange": max_jump_range, "UnladenMass": 250.0, "Modules": []})
    _dashboard(plugin, {"Fuel": {"FuelMain": fuel_main, "FuelReservoir": 0.0}, "Cargo": 0, "Flags": 0})


def _set_game_route(plugin, systems, total_distance=None):
    """Set up a game route. If total_distance is given, scale StarPos to match."""
    route = []
    if total_distance is not None:
        # Scale the route so the total distance matches.
        n_legs = len(systems) - 1
        if n_legs > 0:
            leg_distance = total_distance / n_legs
            for i, s in enumerate(systems):
                route.append({"StarSystem": s, "StarPos": [float(i) * leg_distance, 0.0, 0.0]})
        else:
            route = [{"StarSystem": s, "StarPos": [0.0, 0.0, 0.0]} for s in systems]
    else:
        route = [{"StarSystem": s, "StarPos": [float(i), 0.0, 0.0]} for i, s in enumerate(systems)]
    plugin._game_route.update(
        {
            "route": route,
            "index": 0,
            "current": systems[0],
            "current_pos": route[0]["StarPos"],
        }
    )


class TestChatPlot:
    def test_plot_without_current_system(self, plugin):
        _sendtext(plugin, "!nr plot")
        assert "NO CURRENT SYSTEM - FLY SOMEWHERE FIRST" in plugin._overlay.message_texts()

    def test_plot_without_game_route(self, plugin):
        plugin._game_route["current"] = "Alpha Centauri"
        _sendtext(plugin, "!nr plot")
        assert "NO GAME ROUTE - PLOT A ROUTE IN THE GALAXY MAP FIRST" in plugin._overlay.message_texts()

    def test_plot_without_jump_range(self, plugin):
        plugin._game_route["current"] = "Alpha Centauri"
        _set_game_route(plugin, ["Alpha Centauri", "Sol"])
        _sendtext(plugin, "!nr plot")
        assert "NO JUMP RANGE - FUEL UP OR CHECK THE FSD" in plugin._overlay.message_texts()

    def test_plot_already_plotting(self, plugin):
        plugin._plotting = True
        _sendtext(plugin, "!nr plot")
        assert "ALREADY PLOTTING" in plugin._overlay.message_texts()

    def test_plot_success_loads_route(self, plugin, patched):
        plugin._game_route["current"] = "Alpha Centauri"
        _set_game_route(plugin, ["Alpha Centauri", "Sol"])
        _feed_range(plugin)
        _sendtext(plugin, "!nr plot")
        # The worker runs on its own thread; wait for it to finish.
        assert _wait_for(lambda: plugin._state.data.get("active") is True)
        assert plugin._state.data["status"] == "ready"
        assert plugin._state.data["destination"] == "Sol"
        assert len(plugin._state.data["jumps"]) == 3
        assert plugin._plotting is False
        assert patched["plot_route"], "plot_route should have been called"
        assert "PLOT OK" in " ".join(plugin._overlay.message_texts())

    def test_plot_passes_supercharge_and_via(self, plugin, patched):
        plugin._settings = _mk_settings(supercharge=6)
        plugin._state.data["via"] = ["HIP 12345"]
        plugin._game_route["current"] = "Alpha Centauri"
        _set_game_route(plugin, ["Alpha Centauri", "Sol"])
        _feed_range(plugin)
        _sendtext(plugin, "!nr plot")
        assert _wait_for(lambda: plugin._state.data.get("active") is True)
        current, destination, _jump_range, supercharge, via = patched["plot_route"][0]
        assert current == "Alpha Centauri"
        assert destination == "Sol"
        assert supercharge == 6
        assert via == ("HIP 12345",)

    def test_yes_is_plot(self, plugin, patched):
        plugin._game_route["current"] = "Alpha Centauri"
        _set_game_route(plugin, ["Alpha Centauri", "Sol"])
        _feed_range(plugin)
        _sendtext(plugin, "!nr yes")
        assert _wait_for(lambda: plugin._state.data.get("active") is True)


class TestAutoPlot:
    """Tests for the auto-plot-on-long-route feature (neutronroute_autoask)."""

    def test_auto_plot_triggers_on_long_route(self, plugin, patched, monkeypatch):
        """A route >= min_ly triggers auto-plot when autoask is on."""
        plugin._settings = _mk_settings(autoask=True, min_ly=1000.0)
        plugin._game_route["current"] = "Alpha Centauri"
        # Patch _read_nav_route to return a route with enough distance.
        monkeypatch.setattr(
            plugin,
            "_read_nav_route",
            lambda: {
                "Route": [
                    {"StarSystem": "Alpha Centauri", "StarPos": [0.0, 0.0, 0.0]},
                    {"StarSystem": "Sol", "StarPos": [1500.0, 0.0, 0.0]},
                ]
            },
        )
        _feed_range(plugin)
        # Fire the NavRoute event to trigger _nav_route_load -> _maybe_auto_plot.
        _journal(plugin, {"event": "NavRoute"})
        # The worker runs on its own thread; wait for it to finish.
        assert _wait_for(lambda: plugin._state.data.get("active") is True)
        assert plugin._state.data["destination"] == "Sol"
        assert patched["plot_route"], "plot_route should have been called"

    def test_auto_plot_respects_min_ly_gate(self, plugin, patched, monkeypatch):
        """A route < min_ly does not trigger auto-plot."""
        plugin._settings = _mk_settings(autoask=True, min_ly=1000.0)
        plugin._game_route["current"] = "Alpha Centauri"
        # Patch _read_nav_route to return a short route.
        monkeypatch.setattr(
            plugin,
            "_read_nav_route",
            lambda: {
                "Route": [
                    {"StarSystem": "Alpha Centauri", "StarPos": [0.0, 0.0, 0.0]},
                    {"StarSystem": "Sol", "StarPos": [500.0, 0.0, 0.0]},
                ]
            },
        )
        _feed_range(plugin)
        _journal(plugin, {"event": "NavRoute"})
        # Give the worker a moment to (not) run.
        assert not _wait_for(lambda: plugin._state.data.get("active") is True, timeout=0.1)
        assert not patched["plot_route"]

    def test_auto_plot_disabled_by_setting(self, plugin, patched, monkeypatch):
        """Auto-plot does not fire when autoask is off."""
        plugin._settings = _mk_settings(autoask=False, min_ly=1000.0)
        plugin._game_route["current"] = "Alpha Centauri"
        monkeypatch.setattr(
            plugin,
            "_read_nav_route",
            lambda: {
                "Route": [
                    {"StarSystem": "Alpha Centauri", "StarPos": [0.0, 0.0, 0.0]},
                    {"StarSystem": "Sol", "StarPos": [1500.0, 0.0, 0.0]},
                ]
            },
        )
        _feed_range(plugin)
        _journal(plugin, {"event": "NavRoute"})
        assert not _wait_for(lambda: plugin._state.data.get("active") is True, timeout=0.1)
        assert not patched["plot_route"]

    def test_auto_plot_no_retrigger_same_destination(self, plugin, patched, monkeypatch):
        """The same destination is not auto-plotted twice."""
        plugin._settings = _mk_settings(autoask=True, min_ly=1000.0)
        plugin._game_route["current"] = "Alpha Centauri"
        monkeypatch.setattr(
            plugin,
            "_read_nav_route",
            lambda: {
                "Route": [
                    {"StarSystem": "Alpha Centauri", "StarPos": [0.0, 0.0, 0.0]},
                    {"StarSystem": "Sol", "StarPos": [1500.0, 0.0, 0.0]},
                ]
            },
        )
        _feed_range(plugin)
        _journal(plugin, {"event": "NavRoute"})
        assert _wait_for(lambda: plugin._state.data.get("active") is True)
        assert len(patched["plot_route"]) == 1
        # Fire NavRoute again for the same destination.
        _journal(plugin, {"event": "NavRoute"})
        # Should not trigger a second plot.
        assert len(patched["plot_route"]) == 1

    def test_auto_plot_respects_dismissed(self, plugin, patched, monkeypatch):
        """A dismissed destination is not auto-plotted."""
        plugin._settings = _mk_settings(autoask=True, min_ly=1000.0)
        plugin._game_route["current"] = "Alpha Centauri"
        monkeypatch.setattr(
            plugin,
            "_read_nav_route",
            lambda: {
                "Route": [
                    {"StarSystem": "Alpha Centauri", "StarPos": [0.0, 0.0, 0.0]},
                    {"StarSystem": "Sol", "StarPos": [1500.0, 0.0, 0.0]},
                ]
            },
        )
        _feed_range(plugin)
        # Dismiss the destination.
        plugin._dismissed = "Sol"
        _journal(plugin, {"event": "NavRoute"})
        assert not _wait_for(lambda: plugin._state.data.get("active") is True, timeout=0.1)
        assert not patched["plot_route"]

    def test_auto_plot_clears_on_nav_route_clear(self, plugin, patched, monkeypatch):
        """NavRouteClear resets _autoask_done so a re-plot can trigger."""
        plugin._settings = _mk_settings(autoask=True, min_ly=1000.0)
        plugin._game_route["current"] = "Alpha Centauri"
        monkeypatch.setattr(
            plugin,
            "_read_nav_route",
            lambda: {
                "Route": [
                    {"StarSystem": "Alpha Centauri", "StarPos": [0.0, 0.0, 0.0]},
                    {"StarSystem": "Sol", "StarPos": [1500.0, 0.0, 0.0]},
                ]
            },
        )
        _feed_range(plugin)
        _journal(plugin, {"event": "NavRoute"})
        assert _wait_for(lambda: plugin._state.data.get("active") is True)
        assert plugin._autoask_done == "Sol"
        # Clear the route.
        _journal(plugin, {"event": "NavRouteClear"})
        assert plugin._autoask_done is None
        # Re-plot the same destination should trigger again.
        _journal(plugin, {"event": "NavRoute"})
        assert _wait_for(lambda: plugin._state.data.get("active") is True)
        assert len(patched["plot_route"]) == 2

    def test_auto_plot_clears_on_cmdr_changed(self, plugin, patched, monkeypatch):
        """cmdr_changed resets _autoask_done."""
        plugin._settings = _mk_settings(autoask=True, min_ly=1000.0)
        plugin._game_route["current"] = "Alpha Centauri"
        monkeypatch.setattr(
            plugin,
            "_read_nav_route",
            lambda: {
                "Route": [
                    {"StarSystem": "Alpha Centauri", "StarPos": [0.0, 0.0, 0.0]},
                    {"StarSystem": "Sol", "StarPos": [1500.0, 0.0, 0.0]},
                ]
            },
        )
        _feed_range(plugin)
        _journal(plugin, {"event": "NavRoute"})
        assert _wait_for(lambda: plugin._state.data.get("active") is True)
        assert plugin._autoask_done == "Sol"
        # Change CMDR.
        plugin.cmdr_changed("OtherCMDR", False)
        assert plugin._autoask_done is None


class TestChatNoCancel:
    def test_no_dismisses_destination(self, plugin):
        plugin._game_route["current"] = "Alpha Centauri"
        _set_game_route(plugin, ["Alpha Centauri", "Sol"])
        _sendtext(plugin, "!nr no")
        assert plugin._dismissed == "Sol"
        assert any(t.startswith("DISMISSED") for t in plugin._overlay.message_texts())

    def test_cancel_clears_route(self, plugin):
        _activate_route(plugin, [_leg("Leg1")])
        _sendtext(plugin, "!nr cancel")
        assert plugin._state.data.get("active") is False
        assert "ROUTE CANCELLED" in plugin._overlay.message_texts()


class TestChatStatusHelp:
    def test_status_without_route(self, plugin):
        _sendtext(plugin, "!nr status")
        assert "NO ACTIVE ROUTE" in plugin._overlay.message_texts()

    def test_status_with_route(self, plugin):
        _activate_route(plugin, [_leg("Leg1"), _leg("Leg2"), _leg("Leg3")], index=1)
        _sendtext(plugin, "!nr status")
        assert any("Alpha Centauri -> Sol: 2 jumps remaining" in t for t in plugin._overlay.message_texts())

    def test_help_emits_help_lines(self, plugin):
        from chat_commands import HELP_LINES

        _sendtext(plugin, "!nr help")
        texts = plugin._overlay.message_texts()
        assert HELP_LINES[0] in texts

    def test_unknown_command_emits_help(self, plugin):
        from chat_commands import HELP_LINES

        _sendtext(plugin, "!nr frobnicate")
        assert HELP_LINES[0] in plugin._overlay.message_texts()

    def test_chat_ids_are_nr_chat_namespace(self, plugin):
        _sendtext(plugin, "!nr status")
        ids = plugin._overlay.message_ids()
        assert ids and all(i.startswith("nr_chat_") for i in ids)


# ---------------------------------------------------------------------------
# Plot worker (called synchronously here; load.py runs it on a thread)
# ---------------------------------------------------------------------------


class TestPlotWorker:
    def test_success_loads_legs_and_resets_plotting(self, plugin, patched):
        plugin._plotting = True
        plugin._neutron_plot_worker("Alpha Centauri", "Sol", 50.0)
        data = plugin._state.data
        assert data["active"] is True
        assert data["status"] == "ready"
        assert data["index"] == 0
        assert data["origin"] == "Alpha Centauri"
        assert data["destination"] == "Sol"
        assert data["total_jumps"] == 3
        assert data["total_distance"] == 1500.0
        assert data["seq"] == 1  # RouteState starts at seq=0; the worker bumps it
        assert plugin._plotting is False
        assert patched["arm"] == [True]  # arm is invoked after a successful plot
        # neutron_star coerced to bool, legs passed through
        assert data["jumps"][0]["neutron_star"] is True
        assert data["jumps"][1]["neutron_star"] is False

    def test_success_falls_back_to_arguments(self, plugin, monkeypatch):
        plugin._settings = _mk_settings(min_ly=0.0)  # avoid the TOO SHORT guard
        monkeypatch.setattr(
            plugin,
            "plot_route",
            lambda *a, **kw: {
                "legs": [_leg("Leg1")],
                "origin": None,
                "destination": None,
                "total_distance": 100.0,
                "total_jumps": 1,
            },
        )
        plugin._neutron_plot_worker("Here", "There", 50.0)
        assert plugin._state.data["origin"] == "Here"
        assert plugin._state.data["destination"] == "There"

    def test_too_short_route_fails(self, plugin, monkeypatch):
        plugin._settings = _mk_settings(min_ly=2000.0)
        monkeypatch.setattr(
            plugin,
            "plot_route",
            lambda *a, **kw: _fake_plot_result(n_legs=1, total_distance=1500.0),
        )
        plugin._neutron_plot_worker("A", "B", 50.0)
        data = plugin._state.data
        assert data["status"] == "failed"
        assert data["message"].startswith("TOO SHORT:")
        assert plugin._state.data.get("active") is not True
        assert plugin._plotting is False

    def test_spansh_error_marks_failed(self, plugin, monkeypatch):
        from spansh_client import SpanshError

        def boom(*a, **kw):
            raise SpanshError("route too long")

        monkeypatch.setattr(plugin, "plot_route", boom)
        plugin._neutron_plot_worker("A", "B", 50.0)
        assert plugin._state.data["status"] == "failed"
        assert plugin._state.data["message"] == "PLOT FAILED: route too long"
        assert plugin._plotting is False

    def test_unexpected_error_marks_failed(self, plugin, monkeypatch):
        def boom(*a, **kw):
            raise RuntimeError("network down")

        monkeypatch.setattr(plugin, "plot_route", boom)
        plugin._neutron_plot_worker("A", "B", 50.0)
        assert plugin._state.data["status"] == "failed"
        assert "network down" in plugin._state.data["message"]
        assert plugin._plotting is False

    def test_worker_clears_dismissed_on_success(self, plugin, patched):
        plugin._dismissed = "Sol"
        plugin._neutron_plot_worker("A", "B", 50.0)
        assert plugin._dismissed is None


# ---------------------------------------------------------------------------
# Auto-plot arm / arrived / thread
# ---------------------------------------------------------------------------


class TestAutoplotArm:
    def test_arm_noop_when_setting_off(self, plugin):
        plugin._settings = _mk_settings(autoplot=False)
        _activate_route(plugin, [_leg("Leg1")])
        plugin._neutron_arm_autoplot()
        assert plugin._state.data["autoplot"] is False

    def test_arm_sets_flag_when_on(self, plugin):
        plugin._settings = _mk_settings(autoplot=True)
        _activate_route(plugin, [_leg("Leg1")])
        plugin._neutron_arm_autoplot()
        assert plugin._state.data["autoplot"] is True
        assert plugin._state.data["autoplot_state"] == ""
        assert plugin._state.data["seq"] == 2

    def test_arm_noop_without_active_route(self, plugin):
        plugin._settings = _mk_settings(autoplot=True)
        plugin._neutron_arm_autoplot()
        assert plugin._state.data.get("active") is not True


class TestAutoplotArrived:
    def test_arrived_advances_index(self, plugin):
        _activate_route(plugin, [_leg("Leg1"), _leg("Leg2")])
        plugin._neutron_arrived("Leg1")
        assert plugin._state.data["index"] == 1
        assert plugin._state.data["status"] == "waiting"

    def test_arrived_off_route_ignored(self, plugin):
        _activate_route(plugin, [_leg("Leg1"), _leg("Leg2")])
        plugin._neutron_arrived("Somewhere Else")
        assert plugin._state.data["index"] == 0

    def test_arrived_case_insensitive(self, plugin):
        _activate_route(plugin, [_leg("Leg1"), _leg("Leg2")])
        plugin._neutron_arrived("leg1")
        assert plugin._state.data["index"] == 1

    def test_arrived_last_leg_completes_route(self, plugin):
        _activate_route(plugin, [_leg("Leg1")])
        plugin._neutron_arrived("Leg1")
        assert plugin._state.data["index"] == 1
        assert plugin._state.data["status"] == "ready"
        assert plugin._state.data["message"] == "ARRIVED AT DESTINATION"

    def test_arrived_copies_next_waypoint(self, plugin, patched):
        plugin._settings = _mk_settings(copy=True)
        _activate_route(plugin, [_leg("Leg1"), _leg("Leg2"), _leg("Leg3")])
        plugin._neutron_arrived("Leg1")
        assert patched["clipboard"] == ["Leg2"]
        assert any("COPIED LEG2" in t for t in plugin._overlay.message_texts())

    def test_arrived_no_copy_when_setting_off(self, plugin, patched):
        plugin._settings = _mk_settings(copy=False)
        _activate_route(plugin, [_leg("Leg1"), _leg("Leg2")])
        plugin._neutron_arrived("Leg1")
        assert patched["clipboard"] == []

    def test_arrived_rearms_autoplot_when_on(self, plugin, patched, monkeypatch):
        plugin._settings = _mk_settings(autoplot=True, copy=False)
        _activate_route(plugin, [_leg("Leg1"), _leg("Leg2")])
        threads = []
        monkeypatch.setattr(plugin, "_neutron_autoplot_thread", lambda: threads.append(True))
        plugin._neutron_arrived("Leg1")
        assert plugin._state.data["autoplot"] is True
        assert threads == [True]

    def test_arrived_no_rearm_on_last_leg(self, plugin, monkeypatch):
        plugin._settings = _mk_settings(autoplot=True)
        _activate_route(plugin, [_leg("Leg1")])
        threads = []
        monkeypatch.setattr(plugin, "_neutron_autoplot_thread", lambda: threads.append(True))
        plugin._neutron_arrived("Leg1")
        assert threads == []

    def test_arrived_noop_when_inactive(self, plugin):
        plugin._neutron_arrived("Leg1")  # no active route; must not raise

    def test_arrived_noop_past_end(self, plugin):
        _activate_route(plugin, [_leg("Leg1")], index=1)
        plugin._neutron_arrived("Leg1")
        assert plugin._state.data["index"] == 1


class TestAutoplotThread:
    def test_thread_guard_block_marks_skipped(self, plugin, monkeypatch):
        # Pre-flight guard failures (window not focused, etc.) are not real
        # plot failures: they map to the "skipped" state (GUARD badge).
        monkeypatch.setattr(
            plugin, "plot_next_leg", lambda route, settings, log=print: (False, "game window not in foreground")
        )
        _activate_route(plugin, [_leg("Leg1"), _leg("Leg2")])
        plugin._neutron_autoplot_thread()
        assert _wait_for(lambda: plugin._state.data.get("autoplot_state") == "skipped")
        assert plugin._state.data["autoplot_msg"] == "game window not in foreground"
        assert plugin._state.data["autoplot"] is False

    def test_thread_real_failure_marks_failed(self, plugin, monkeypatch):
        # A genuine SendInput rejection is a real failure -> "failed" state.
        monkeypatch.setattr(
            plugin, "plot_next_leg", lambda route, settings, log=print: (False, "SendInput rejected (Enter)")
        )
        _activate_route(plugin, [_leg("Leg1"), _leg("Leg2")])
        plugin._neutron_autoplot_thread()
        assert _wait_for(lambda: plugin._state.data.get("autoplot_state") == "failed")
        assert plugin._state.data["autoplot_msg"] == "SendInput rejected (Enter)"
        assert plugin._state.data["autoplot"] is False

    def test_thread_success_then_navroute_verifies(self, plugin, monkeypatch):
        monkeypatch.setattr(plugin, "plot_next_leg", lambda route, settings, log=print: (True, "auto-plot sent"))
        # The game writes NavRoute.json; first stop must match the expected leg.
        monkeypatch.setattr(
            plugin,
            "_read_nav_route",
            lambda: {"Route": [{"StarSystem": "Leg1", "StarPos": [0.0, 0.0, 0.0]}]},
        )
        _activate_route(plugin, [_leg("Leg1"), _leg("Leg2")])
        plugin._neutron_autoplot_thread()
        # The thread fires the sequence, then watches for the NavRoute event.
        assert _wait_for(lambda: plugin._state.data.get("autoplot_state") == "sent")
        plugin._nav_route_load()  # simulate the journal NavRoute event
        assert _wait_for(lambda: plugin._state.data.get("autoplot_state") == "")
        assert plugin._state.data.get("autoplot_msg") == ""

    def test_thread_passes_route_and_settings(self, plugin, monkeypatch):
        seen = []

        def fake(route, settings, log=print):
            seen.append((route, settings))
            return False, "stopped"

        monkeypatch.setattr(plugin, "plot_next_leg", fake)
        plugin._settings = _mk_settings(autoplot_delay_ms=250, route_btn_x=50.0, route_btn_y=80.0)
        _activate_route(plugin, [_leg("Leg1"), _leg("Leg2")], index=1)
        plugin._neutron_autoplot_thread()
        assert _wait_for(lambda: bool(seen))
        route, settings = seen[0]
        assert route["index"] == 1
        assert len(route["jumps"]) == 2
        assert settings["autoplot_delay_ms"] == 250
        assert settings["route_btn_x"] == 50.0
        assert settings["route_btn_y"] == 80.0

    def test_thread_noop_without_state(self, plugin, monkeypatch):
        plugin._state = None
        plugin._neutron_autoplot_thread()  # must not raise


# ---------------------------------------------------------------------------
# Panel data (via _build_panel_data -> PanelData.from_state)
# ---------------------------------------------------------------------------


class TestPanelData:
    def test_off_when_disabled(self, plugin):
        plugin._settings = _mk_settings(enabled=False)
        assert plugin._build_panel_data().state == "off"

    def test_plotting_state(self, plugin):
        plugin._state.data["status"] = "plotting"
        assert plugin._build_panel_data().state == "plotting"

    def test_failed_state(self, plugin):
        plugin._state.data["status"] = "failed"
        plugin._state.data["message"] = "PLOT FAILED: boom"
        d = plugin._build_panel_data()
        assert d.state == "failed"
        assert d.message == "PLOT FAILED: boom"

    def test_active_state(self, plugin):
        _activate_route(plugin, [_leg("Leg1"), _leg("Leg2")])
        d = plugin._build_panel_data()
        assert d.state == "active"
        assert d.destination == "Sol"
        assert len(d.jumps) == 2

    def test_ask_state_when_game_route_ahead(self, plugin):
        plugin._settings = _mk_settings(min_ly=0.0)  # isolate: no distance gate
        plugin._game_route["current"] = "Alpha Centauri"
        _set_game_route(plugin, ["Alpha Centauri", "Sol"])
        _feed_range(plugin)  # plotable: a live jump range is required to ask
        d = plugin._build_panel_data()
        assert d.state == "ask"
        assert d.game_route["destination"] == "Sol"

    def test_no_ask_when_dismissed(self, plugin):
        plugin._settings = _mk_settings(min_ly=0.0)  # isolate: no distance gate
        plugin._game_route["current"] = "Alpha Centauri"
        _set_game_route(plugin, ["Alpha Centauri", "Sol"])
        _feed_range(plugin)
        plugin._dismissed = "Sol"
        assert plugin._build_panel_data().state == "idle"

    def test_no_ask_when_already_at_destination(self, plugin):
        plugin._settings = _mk_settings(min_ly=0.0)  # isolate: no distance gate
        plugin._game_route["current"] = "Sol"
        _set_game_route(plugin, ["Alpha Centauri", "Sol"])
        plugin._game_route["index"] = 1  # standing on the destination
        _feed_range(plugin)
        assert plugin._build_panel_data().state == "idle"

    def test_no_ask_when_route_too_short(self, plugin):
        # min_ly gate: a route under the minimum would be rejected TOO SHORT.
        plugin._settings = _mk_settings(min_ly=2000.0)
        plugin._game_route["current"] = "Alpha Centauri"
        _set_game_route(plugin, ["Alpha Centauri", "Sol"])  # ~1 ly apart
        _feed_range(plugin)
        assert plugin._build_panel_data().state == "idle"

    def test_no_ask_without_jump_range(self, plugin):
        # NO JUMP RANGE gate: no live range means the plot would be rejected.
        plugin._settings = _mk_settings(min_ly=0.0)  # isolate: no distance gate
        plugin._game_route["current"] = "Alpha Centauri"
        _set_game_route(plugin, ["Alpha Centauri", "Sol"])
        assert plugin._build_panel_data().state == "idle"

    def test_idle_without_game_route(self, plugin):
        assert plugin._build_panel_data().state == "idle"

    def test_panel_data_carries_settings(self, plugin):
        plugin._settings = _mk_settings(min_ly=1234.0, autoplot=True, copy=False, show_idle=True)
        d = plugin._build_panel_data()
        assert d.min_ly == 1234.0
        assert d.autoplot_setting is True
        assert d.copy_setting is False
        assert d.show_idle is True


# ---------------------------------------------------------------------------
# Plugin lifecycle
# ---------------------------------------------------------------------------


class TestLifecycle:
    def test_start3_wires_everything(self, plugin, tmp_path, monkeypatch):
        monkeypatch.setattr(plugin, "_HERE", tmp_path)  # state file lands in tmp
        assert plugin.plugin_start3(str(tmp_path)) == ""
        assert plugin._state is not None
        assert plugin._overlay is not None
        assert plugin._panel is not None
        assert plugin._chat is not None
        plugin.plugin_stop()

    def test_stop_clears_panel_overlay_chat(self, plugin, tmp_path, monkeypatch):
        monkeypatch.setattr(plugin, "_HERE", tmp_path)
        plugin.plugin_start3(str(tmp_path))
        plugin.plugin_stop()
        assert plugin._panel is None
        assert plugin._overlay is None
        assert plugin._chat is None

    def test_prefs_changed_without_vars_reloads_settings(self, plugin, monkeypatch):
        plugin._prefs_vars = {}
        plugin._settings = _mk_settings(min_ly=777.0)
        plugin.prefs_changed("CaptMIKE", False)
        # No EDMC config outside the game: falls back to defaults.
        assert plugin._settings.min_ly == 1000.0

    def test_prefs_changed_persists_tk_vars(self, plugin, monkeypatch):
        class FakeVar:
            def __init__(self, value):
                self._value = value

            def get(self):
                return self._value

        class FakeConfig:
            def __init__(self):
                self.store = {}

            def set(self, key, value):
                self.store[key] = value

            def get_str(self, key, default=""):
                return self.store.get(key, default)

            def save(self):
                pass

        import sys
        import types

        fake_cfg = FakeConfig()
        # EDMC exposes the singleton as the ``config`` attribute of the
        # ``config`` package, so ``from config import config`` binds it.
        fake_pkg = types.ModuleType("config")
        fake_pkg.config = fake_cfg
        monkeypatch.setitem(sys.modules, "config", fake_pkg)

        plugin._prefs_vars = {
            "neutronroute_enabled": FakeVar(True),
            "neutronroute_min_ly": FakeVar("1500"),
            "neutronroute_supercharge": FakeVar("6"),
        }
        plugin.prefs_changed("CaptMIKE", False)
        assert fake_cfg.store["neutronroute_enabled"] == "1"
        assert fake_cfg.store["neutronroute_min_ly"] == "1500"
        # _load_settings reads the values back through get_str.
        assert plugin._settings.min_ly == 1500.0
        assert plugin._settings.supercharge == 6
        assert plugin._settings.enabled is True


# ---------------------------------------------------------------------------
# Global hotkey wiring (panel toggle, plot yes/no, auto-plot on/off)
# ---------------------------------------------------------------------------


def _install_fake_config(monkeypatch):
    """Install a fake EDMC ``config`` package and return the recording singleton.

    EDMC exposes the singleton as the ``config`` attribute of the ``config``
    package, so ``from config import config`` binds it.
    """
    import sys
    import types

    class FakeConfig:
        def __init__(self):
            self.store = {}
            self.saves = 0

        def set(self, key, value):
            self.store[key] = value

        def get_str(self, key, default=""):
            return self.store.get(key, default)

        def save(self):
            self.saves += 1

    fake_cfg = FakeConfig()
    fake_pkg = types.ModuleType("config")
    fake_pkg.config = fake_cfg
    monkeypatch.setitem(sys.modules, "config", fake_pkg)
    return fake_cfg


class TestHotkeyWiring:
    def test_start3_registers_all_hotkeys(self, plugin, tmp_path, monkeypatch):
        monkeypatch.setattr(plugin, "_HERE", tmp_path)
        plugin.plugin_start3(str(tmp_path))
        try:
            assert set(plugin._hotkeys) == {
                "toggle",
                "yes",
                "no",
                "autoplot_on",
                "autoplot_off",
            }
            # The named handlers are the module-level callables themselves.
            assert plugin._hotkeys["toggle"].callback is plugin._toggle_panel
            assert plugin._hotkeys["yes"].callback is plugin._cmd_yes
            assert plugin._hotkeys["no"].callback is plugin._cmd_no
        finally:
            plugin.plugin_stop()

    def test_start3_default_combos_when_no_cfg(self, plugin, tmp_path, monkeypatch):
        # No hotkey.cfg present -> every action falls back to its default
        # Ctrl+Alt+{J,Y,N,U,I}.
        monkeypatch.setattr(plugin, "_HERE", tmp_path)
        plugin.plugin_start3(str(tmp_path))
        try:
            expected = {
                "toggle": (MOD_CONTROL | MOD_ALT, 0x4A),  # J
                "yes": (MOD_CONTROL | MOD_ALT, 0x59),  # Y
                "no": (MOD_CONTROL | MOD_ALT, 0x4E),  # N
                "autoplot_on": (MOD_CONTROL | MOD_ALT, 0x55),  # U
                "autoplot_off": (MOD_CONTROL | MOD_ALT, 0x49),  # I
            }
            for action, (mods, vk) in expected.items():
                hk = plugin._hotkeys[action]
                assert hk.modifiers == mods, action
                assert hk.vk == vk, action
        finally:
            plugin.plugin_stop()

    def test_start3_reads_hotkey_from_cfg(self, plugin, tmp_path, monkeypatch):
        # hotkey.cfg overrides individual combos; untouched lines keep defaults.
        (tmp_path / "hotkey.cfg").write_text("hotkey = Ctrl+Shift+F12\nhotkey_yes = Alt+F9\n", encoding="utf-8")
        monkeypatch.setattr(plugin, "_HERE", tmp_path)
        plugin.plugin_start3(str(tmp_path))
        try:
            exp_mods, exp_vk = parse_hotkey("Ctrl+Shift+F12")
            assert plugin._hotkeys["toggle"].modifiers == exp_mods == MOD_CONTROL | MOD_SHIFT
            assert plugin._hotkeys["toggle"].vk == exp_vk == 0x7B
            exp_mods, exp_vk = parse_hotkey("Alt+F9")
            assert plugin._hotkeys["yes"].modifiers == exp_mods == MOD_ALT
            assert plugin._hotkeys["yes"].vk == exp_vk == 0x78
            # Untouched actions keep their defaults.
            assert plugin._hotkeys["no"].vk == 0x4E
            assert plugin._hotkeys["autoplot_on"].vk == 0x55
        finally:
            plugin.plugin_stop()

    def test_stop_tears_down_all_hotkeys(self, plugin, tmp_path, monkeypatch):
        monkeypatch.setattr(plugin, "_HERE", tmp_path)
        plugin.plugin_start3(str(tmp_path))
        hks = dict(plugin._hotkeys)
        assert len(hks) == 5
        plugin.plugin_stop()
        assert plugin._hotkeys == {}
        for hk in hks.values():
            assert hk.stop_calls == 1  # each fake hotkey was stopped exactly once

    def test_yes_hotkey_triggers_plot(self, plugin, tmp_path, monkeypatch):
        # The registered yes callback is _cmd_yes, which delegates to _cmd_plot.
        called = []
        monkeypatch.setattr(plugin, "_cmd_plot", lambda: called.append(True))
        monkeypatch.setattr(plugin, "_HERE", tmp_path)
        plugin.plugin_start3(str(tmp_path))
        try:
            plugin._hotkeys["yes"].callback()
            assert called == [True]
        finally:
            plugin.plugin_stop()

    def test_no_hotkey_dismisses_prompt(self, plugin, tmp_path, monkeypatch):
        monkeypatch.setattr(plugin, "_HERE", tmp_path)
        plugin.plugin_start3(str(tmp_path))
        try:
            plugin._game_route.update(
                {
                    "route": [{"StarSystem": "Sol", "StarPos": (0.0, 0.0, 0.0)}],
                    "index": 0,
                    "current": "Alpha Centauri",
                    "current_pos": None,
                }
            )
            plugin._hotkeys["no"].callback()
            assert plugin._dismissed == "Sol"
        finally:
            plugin.plugin_stop()

    def test_autoplot_on_callback_arms_and_persists(self, plugin, tmp_path, monkeypatch):
        fake_cfg = _install_fake_config(monkeypatch)
        monkeypatch.setattr(plugin, "_HERE", tmp_path)
        plugin.plugin_start3(str(tmp_path))
        try:
            _activate_route(plugin, [{"system": "Ross 154", "StarPos": (0.0, 0.0, 0.0)}])
            seq_before = plugin._state.data["seq"]
            plugin._hotkeys["autoplot_on"].callback()
            # Setting flipped, persisted, and the active route armed.
            assert plugin._settings.autoplot is True
            assert fake_cfg.store["neutronroute_autoplot"] == "1"
            assert plugin._state.data["autoplot"] is True
            assert plugin._state.data["seq"] == seq_before + 1
            assert "AUTO-PLOT ON" in plugin._overlay.message_texts()
        finally:
            plugin.plugin_stop()

    def test_autoplot_off_callback_disarms_and_persists(self, plugin, tmp_path, monkeypatch):
        fake_cfg = _install_fake_config(monkeypatch)
        monkeypatch.setattr(plugin, "_HERE", tmp_path)
        plugin.plugin_start3(str(tmp_path))
        try:
            plugin._settings = replace(plugin._settings, autoplot=True)
            _activate_route(
                plugin,
                [{"system": "Ross 154", "StarPos": (0.0, 0.0, 0.0)}],
                autoplot=True,
            )
            plugin._hotkeys["autoplot_off"].callback()
            assert plugin._settings.autoplot is False
            assert fake_cfg.store["neutronroute_autoplot"] == "0"
            assert plugin._state.data["autoplot"] is False
            assert "AUTO-PLOT OFF" in plugin._overlay.message_texts()
        finally:
            plugin.plugin_stop()

    def test_autoplot_callbacks_without_route_still_reply(self, plugin, tmp_path, monkeypatch):
        # No active route: the flag still flips/persists and the press is not
        # silent, but nothing is armed.
        fake_cfg = _install_fake_config(monkeypatch)
        monkeypatch.setattr(plugin, "_HERE", tmp_path)
        plugin.plugin_start3(str(tmp_path))
        try:
            plugin._hotkeys["autoplot_on"].callback()
            assert plugin._settings.autoplot is True
            assert fake_cfg.store["neutronroute_autoplot"] == "1"
            assert "AUTO-PLOT ON" in plugin._overlay.message_texts()
            plugin._hotkeys["autoplot_off"].callback()
            assert plugin._settings.autoplot is False
            assert fake_cfg.store["neutronroute_autoplot"] == "0"
            assert "AUTO-PLOT OFF" in plugin._overlay.message_texts()
        finally:
            plugin.plugin_stop()

    def test_toggle_panel_calls_panel_toggle(self, plugin):
        class FakePanel:
            def __init__(self):
                self.toggled = 0

            def toggle(self):
                self.toggled += 1
                return False

        panel = FakePanel()
        plugin._panel = panel
        plugin._toggle_panel()
        assert panel.toggled == 1

    def test_toggle_panel_safe_when_no_panel(self, plugin):
        plugin._panel = None
        plugin._toggle_panel()  # must not raise

    def test_toggle_panel_swallows_panel_errors(self, plugin):
        class BrokenPanel:
            def toggle(self):
                raise RuntimeError("panel gone")

        plugin._panel = BrokenPanel()
        plugin._toggle_panel()  # must not raise

    def test_prefs_changed_carries_hidden_state(self, plugin):
        from overlay_panel import NeutronPanel

        plugin._prefs_vars = {}
        old = NeutronPanel(plugin._overlay, plugin._build_panel_data)
        old.toggle()  # hide via the hotkey path
        assert old.hidden is True
        plugin._panel = old
        plugin.prefs_changed("CaptMIKE", False)
        # The recreated panel must still be hidden (settings change must not
        # un-hide a panel the user deliberately hid with Ctrl+Alt+J).
        assert plugin._panel is not None
        assert plugin._panel.hidden is True
        assert plugin._panel._thread is None  # hidden => no heartbeat
        plugin._panel.stop()
