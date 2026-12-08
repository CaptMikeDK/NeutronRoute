"""Tests for overlay_panel: fmt_ly, PanelData.from_state decision tree,
_can_ask, and the pure build_payloads / render / clear behaviour."""

from __future__ import annotations

import time

from conftest import FakeOverlay

from overlay_panel import (
    _WRAP_CHAR_PX,
    AUTO_BOX_H,
    LINE_H,
    WRAP_W,
    NeutronPanel,
    PanelData,
    _wrap_text,
    fmt_ly,
)


def _game_route(destination="Sol", current="Alpha Centauri", jumps_remaining=5, total_distance=1500.0, jump_range=50.0):
    return {
        "destination": destination,
        "current": current,
        "jumps_remaining": jumps_remaining,
        "total_distance": total_distance,
        "jump_range": jump_range,
    }


def _route(active=False, status="", **kw):
    base = {
        "active": active,
        "status": status,
        "message": "",
        "jumps": [],
        "index": 0,
        "origin": None,
        "destination": None,
        "total_jumps": 0,
        "total_distance": 0.0,
        "via": [],
        "autoplot": False,
        "autoplot_state": "",
        "autoplot_msg": "",
    }
    base.update(kw)
    return base


def _panel_data(
    route=None,
    *,
    enabled=True,
    show_idle=False,
    min_ly=1000.0,
    autoplot_setting=False,
    copy_setting=False,
    game_route=None,
    dismissed=None,
):
    return PanelData.from_state(
        route if route is not None else _route(),
        enabled=enabled,
        show_idle=show_idle,
        min_ly=min_ly,
        autoplot_setting=autoplot_setting,
        copy_setting=copy_setting,
        game_route=game_route if game_route is not None else _game_route(),
        dismissed=dismissed,
    )


class TestLyFormat:
    def test_ge_100_zero_dp(self):
        assert fmt_ly(100) == "100"
        assert fmt_ly(1500.0) == "1500"
        assert fmt_ly(99.99) == "100.0"  # 99.99 < 100 -> 1dp (rounds to 100.0)

    def test_lt_100_one_dp(self):
        assert fmt_ly(99.9) == "99.9"
        assert fmt_ly(50) == "50.0"
        assert fmt_ly(0) == "0.0"

    def test_non_numeric_is_dash(self):
        assert fmt_ly(None) == "-"
        assert fmt_ly("abc") == "-"
        assert fmt_ly(object()) == "-"

    def test_numeric_string(self):
        assert fmt_ly("250.5") == "250"  # >= 100 -> 0dp


class TestFromStateDecisionTree:
    def test_disabled_is_off(self):
        d = _panel_data(_route(active=True, status="plotting"), enabled=False)
        assert d.state == "off"

    def test_plotting_beats_active(self):
        d = _panel_data(_route(active=True, status="plotting"))
        assert d.state == "plotting"

    def test_failed_beats_active(self):
        d = _panel_data(_route(active=True, status="failed", message="boom"))
        assert d.state == "failed"
        assert d.message == "boom"

    def test_active_when_no_status(self):
        d = _panel_data(_route(active=True))
        assert d.state == "active"

    def test_ask_when_route_and_can_ask(self):
        d = _panel_data(_route(), game_route=_game_route())
        assert d.state == "ask"

    def test_idle_when_no_game_route(self):
        d = _panel_data(_route(), game_route=_game_route(destination=None))
        assert d.state == "idle"

    def test_fields_copied(self):
        route = _route(
            active=True, destination="Sol", total_distance=220.0, jumps=[{"system": "A"}], index=0, via=["X"]
        )
        d = _panel_data(route)
        assert d.destination == "Sol"
        assert d.total_distance == 220.0
        assert d.jumps == [{"system": "A"}]
        assert d.via == ["X"]

    def test_missing_route_keys_use_defaults(self):
        d = _panel_data({})
        assert d.destination == ""
        assert d.jumps == []
        assert d.index == 0
        assert d.total_distance == 0.0


class TestCanAsk:
    def test_destination_none_cannot_ask(self):
        d = _panel_data(game_route=_game_route(destination=None))
        assert d.state == "idle"

    def test_already_there_cannot_ask(self):
        d = _panel_data(game_route=_game_route(destination="Sol", current="Sol"))
        assert d.state == "idle"

    def test_no_jumps_remaining_cannot_ask(self):
        d = _panel_data(game_route=_game_route(jumps_remaining=0))
        assert d.state == "idle"

    def test_dismissed_destination_cannot_ask(self):
        d = _panel_data(game_route=_game_route(destination="Sol"), dismissed="Sol")
        assert d.state == "idle"

    def test_dismissed_other_destination_can_ask(self):
        d = _panel_data(game_route=_game_route(destination="Sol"), dismissed="Other")
        assert d.state == "ask"

    def test_dismissed_none_can_ask(self):
        d = _panel_data(game_route=_game_route(destination="Sol"), dismissed=None)
        assert d.state == "ask"

    def test_disabled_cannot_ask(self):
        d = _panel_data(enabled=False, game_route=_game_route(destination="Sol"))
        assert d.state == "off"

    def test_short_route_cannot_ask(self):
        # Under min_ly the plot worker would reject with TOO SHORT.
        d = _panel_data(min_ly=2000.0, game_route=_game_route(total_distance=1500.0))
        assert d.state == "idle"

    def test_zero_jump_range_cannot_ask(self):
        # No jump range the plot worker would reject with NO JUMP RANGE.
        d = _panel_data(game_route=_game_route(jump_range=0.0))
        assert d.state == "idle"

    def test_none_jump_range_cannot_ask(self):
        d = _panel_data(game_route=_game_route(jump_range=None))
        assert d.state == "idle"

    def test_min_ly_zero_allows_short_route(self):
        # min_ly <= 0 disables the threshold, so a short route can still ask
        # (as long as there is a jump range to plot with).
        d = _panel_data(min_ly=0.0, game_route=_game_route(total_distance=120.0))
        assert d.state == "ask"


class TestBuildPayloadsPure:
    def _texts(self, payloads):
        return [p["text"] for p in payloads if p["kind"] == "text"]

    def test_off_state(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        payloads = p.build_payloads(_panel_data(enabled=False))
        texts = self._texts(payloads)
        assert any("OFF" in t for t in texts)
        # The mockup-v2 design wraps every state in a glass-box rect.
        assert all(pl["kind"] in ("text", "rect") for pl in payloads)

    def test_plotting_state(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        d = _panel_data(_route(status="plotting", destination="Sol"))
        payloads = p.build_payloads(d)
        texts = self._texts(payloads)
        assert any("PLOTTING" in t for t in texts)
        assert any("Sol" in t for t in texts)

    def test_failed_state_shows_message(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        d = _panel_data(_route(status="failed", message="Route too long"))
        payloads = p.build_payloads(d)
        texts = self._texts(payloads)
        assert any("NO ROUTE" in t for t in texts)  # mockup-v2 badge label
        assert any("Route too long" in t for t in texts)

    def test_ask_state_mentions_destination_and_confirm(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        d = _panel_data(game_route=_game_route(destination="Sol"))
        payloads = p.build_payloads(d)
        texts = self._texts(payloads)
        assert any("Sol" in t for t in texts)
        assert any("!nr yes" in t for t in texts)

    def test_ask_state_shows_minimum_info(self):
        # A plotable route (over min_ly) shows the threshold as info. A route
        # under min_ly never reaches the ask state, so no "under minimum" line.
        p = NeutronPanel(FakeOverlay(), lambda: None)
        d = _panel_data(min_ly=1000.0, game_route=_game_route(total_distance=1500.0))
        texts = self._texts(p.build_payloads(d))
        assert any("Neutron minimum" in t for t in texts)
        assert not any("Under the" in t for t in texts)

    def test_idle_hidden_by_default(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        d = _panel_data(show_idle=False, game_route=_game_route(destination=None))
        assert p.build_payloads(d) == []

    def test_idle_shown_when_enabled(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        d = _panel_data(show_idle=True, game_route=_game_route(destination=None))
        texts = self._texts(p.build_payloads(d))
        assert any("IDLE" in t for t in texts)

    def test_active_state_has_strip_and_markers(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        route = _route(
            active=True,
            destination="Sol",
            total_distance=220.0,
            jumps=[
                {"system": "Leg1", "distance_jumped": 100.0, "neutron_star": True},
                {"system": "Leg2", "distance_jumped": 120.0, "neutron_star": False},
            ],
            index=0,
        )
        payloads = p.build_payloads(_panel_data(route))
        kinds = [pl["kind"] for pl in payloads]
        assert "vect" in kinds
        # 2 jumps -> 1 mid dot + current marker + destination marker = 3.
        assert kinds.count("circle") == 3
        strip = next(pl for pl in payloads if pl["kind"] == "vect")
        assert strip["id"] == "nr_strip"
        assert len(strip["vector"]) == 3  # n jumps -> n+1 points
        ids = {pl["id"] for pl in payloads}
        assert "nr_cur" in ids and "nr_dest" in ids

    def test_active_state_next_leg_and_neutron(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        route = _route(
            active=True,
            destination="Sol",
            jumps=[{"system": "Leg1", "distance_jumped": 100.0, "neutron_star": True}],
            index=0,
        )
        texts = self._texts(p.build_payloads(_panel_data(route)))
        assert any("Leg1" in t for t in texts)
        assert any("Neutron star" in t for t in texts)

    def test_active_state_autoplot_lines(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        route = _route(
            active=True, autoplot=True, autoplot_state="sent", jumps=[{"system": "A", "distance_jumped": 10.0}]
        )
        texts = self._texts(p.build_payloads(_panel_data(route)))
        assert any("AUTO-PLOT SENT" in t for t in texts)

    def test_active_state_autoplot_skipped_shows_guard_badge(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        route = _route(
            active=True,
            autoplot=True,
            autoplot_state="skipped",
            autoplot_msg="game window not in foreground",
            jumps=[{"system": "A", "distance_jumped": 10.0}],
        )
        payloads = p.build_payloads(_panel_data(route))
        texts = self._texts(payloads)
        assert any("GUARD" in t for t in texts)
        # The skip message is word-wrapped across nr_autotext_* lines, so no
        # single payload holds the whole string - join them and re-check.
        auto_lines = " ".join(pl["text"] for pl in payloads if pl["id"].startswith("nr_autotext"))
        assert "AUTO-PLOT SKIPPED" in auto_lines
        assert "game window not in foreground" in auto_lines

    def test_active_state_autoplot_failed_shows_error(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        route = _route(
            active=True,
            autoplot=True,
            autoplot_state="failed",
            autoplot_msg="SendInput rejected (Enter)",
            jumps=[{"system": "A", "distance_jumped": 10.0}],
        )
        texts = self._texts(p.build_payloads(_panel_data(route)))
        assert any("AUTO-PLOT FAILED" in t and "SendInput rejected" in t for t in texts)
        assert not any("GUARD" in t for t in texts)

    def test_active_state_autoplot_setting_on(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        route = _route(active=True, jumps=[{"system": "A", "distance_jumped": 10.0}])
        d = _panel_data(route, autoplot_setting=True)
        texts = self._texts(p.build_payloads(d))
        assert any("Auto-plot is ON" in t for t in texts)

    def test_active_state_copy_setting_line(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        route = _route(active=True, jumps=[{"system": "A", "distance_jumped": 10.0}])
        d = _panel_data(route, copy_setting=True)
        texts = self._texts(p.build_payloads(d))
        assert any("clipboard" in t for t in texts)

    def test_build_payloads_is_pure_no_overlay_calls(self):
        overlay = FakeOverlay()
        p = NeutronPanel(overlay, lambda: None)
        p.build_payloads(_panel_data(_route(active=True, jumps=[{"system": "A"}])))
        assert overlay.messages == []
        assert overlay.shapes == []
        assert overlay.raws == []


class TestRenderAndClear:
    def test_render_emits_messages(self):
        overlay = FakeOverlay()
        d = _panel_data(_route(status="plotting", destination="Sol"))
        p = NeutronPanel(overlay, lambda: d)
        p.render()
        assert overlay.messages  # at least one text emitted
        assert any("PLOTTING" in t for t in overlay.message_texts())

    def test_render_active_emits_shapes_and_raw(self):
        overlay = FakeOverlay()
        route = _route(active=True, jumps=[{"system": "A", "distance_jumped": 10.0}])
        p = NeutronPanel(overlay, lambda: _panel_data(route))
        p.render()
        assert overlay.shapes  # circles for cur/dest
        assert overlay.raws  # vect strip via send_raw

    def test_clear_emits_legacy_clear_for_owned_ids(self):
        overlay = FakeOverlay()
        d = _panel_data(_route(status="plotting", destination="Sol"))
        p = NeutronPanel(overlay, lambda: d)
        p.render()
        owned = set(p._ids)
        assert owned
        overlay.raws.clear()
        p.clear()
        cleared = {r["id"] for r in overlay.raws if r.get("ttl") == 0}
        assert cleared == owned
        assert p._ids == set()

    def test_render_swallows_overlay_errors(self):
        class BrokenOverlay:
            def send_message(self, *a, **k):
                raise RuntimeError("overlay down")

            def send_shape(self, *a, **k):
                raise RuntimeError("overlay down")

            def send_raw(self, *a, **k):
                raise RuntimeError("overlay down")

        p = NeutronPanel(BrokenOverlay(), lambda: _panel_data(_route(status="plotting")))
        p.render()  # must not raise

    def test_start_stop_lifecycle(self):
        overlay = FakeOverlay()
        d = _panel_data(_route(status="plotting", destination="Sol"))
        p = NeutronPanel(overlay, lambda: d)
        p.start()
        assert p._thread is not None
        # Heartbeat renders immediately; give it a moment, then stop.
        time.sleep(0.05)
        p.stop()
        assert p._thread is None
        # stop() clears owned ids.
        assert p._ids == set()

    def test_start_is_idempotent(self):
        overlay = FakeOverlay()
        p = NeutronPanel(overlay, lambda: _panel_data())
        p.start()
        first = p._thread
        p.start()  # second start must not spawn a new thread
        assert p._thread is first
        p.stop()


class TestToggleVisibility:
    """Ctrl+Alt+J force show/hide semantics (NeutronPanel.toggle)."""

    def test_hidden_defaults_false(self):
        p = NeutronPanel(FakeOverlay(), lambda: _panel_data())
        assert p.hidden is False

    def test_hidden_constructor_kwarg(self):
        p = NeutronPanel(FakeOverlay(), lambda: _panel_data(), hidden=True)
        assert p.hidden is True
        p.start()  # must NOT spawn a heartbeat when constructed hidden
        assert p._thread is None

    def test_render_is_noop_while_hidden(self):
        overlay = FakeOverlay()
        p = NeutronPanel(overlay, lambda: _panel_data(_route(status="plotting", destination="Sol")))
        p.toggle()  # hide
        overlay.messages.clear()
        overlay.shapes.clear()
        overlay.raws.clear()
        p.render()  # must not emit anything while hidden
        assert not overlay.messages and not overlay.shapes and not overlay.raws

    def test_toggle_hides_clears_payloads(self):
        overlay = FakeOverlay()
        d = _panel_data(_route(status="plotting", destination="Sol"))
        p = NeutronPanel(overlay, lambda: d)
        p.render()  # synchronous: populate _ids deterministically
        assert p._ids
        assert p.toggle() is True  # returns the new hidden state
        assert p.hidden is True
        assert p._ids == set()  # payloads cleared on hide

    def test_toggle_hides_stops_heartbeat(self):
        overlay = FakeOverlay()
        d = _panel_data(_route(status="plotting", destination="Sol"))
        p = NeutronPanel(overlay, lambda: d)
        p.start()
        assert p._thread is not None  # start() sets the thread synchronously
        assert p.toggle() is True
        assert p._thread is None  # heartbeat stopped + joined

    def test_toggle_shows_restarts_heartbeat(self):
        overlay = FakeOverlay()
        d = _panel_data(_route(status="plotting", destination="Sol"))
        p = NeutronPanel(overlay, lambda: d)
        p.start()
        p.toggle()  # hide
        assert p._thread is None
        assert p.toggle() is False  # show again
        assert p.hidden is False
        assert p._thread is not None  # heartbeat restarted
        p.stop()

    def test_start_is_noop_while_hidden(self):
        overlay = FakeOverlay()
        p = NeutronPanel(overlay, lambda: _panel_data())
        p.toggle()  # hide
        assert p.hidden is True
        p.start()  # must NOT spawn a heartbeat while hidden
        assert p._thread is None

    def test_toggle_round_trips_state(self):
        p = NeutronPanel(FakeOverlay(), lambda: _panel_data())
        assert p.toggle() is True  # -> hidden
        assert p.toggle() is False  # -> shown
        assert p.toggle() is True  # -> hidden
        p.stop()  # clean up the (hidden) panel

    def test_hide_emits_legacy_clear_for_owned_ids(self):
        overlay = FakeOverlay()
        d = _panel_data(_route(status="plotting", destination="Sol"))
        p = NeutronPanel(overlay, lambda: d)
        p.render()  # synchronous: own some ids deterministically
        owned = set(p._ids)
        assert owned
        overlay.raws.clear()
        p.toggle()  # hide -> stop -> clear
        cleared = {r["id"] for r in overlay.raws if r.get("ttl") == 0}
        assert cleared == owned


class TestVerticalCentering:
    """Screen-height-aware vertical centring (NeutronPanel._effective_y)."""

    @staticmethod
    def _box(payloads):
        return next(pl for pl in payloads if pl.get("id") == "nr_box")

    def test_centered_when_screen_height_set(self):
        p = NeutronPanel(FakeOverlay(), lambda: None, x=24, y=24, screen_height=1440)
        d = _panel_data(_route(status="plotting", destination="Sol"))
        box = self._box(p.build_payloads(d))
        assert box["y"] == (1440 - box["h"]) // 2
        assert box["x"] == 24  # horizontal anchor unchanged (left margin)

    def test_falls_back_to_configured_y_when_no_screen_height(self):
        p = NeutronPanel(FakeOverlay(), lambda: None, x=24, y=99, screen_height=None)
        d = _panel_data(_route(status="plotting", destination="Sol"))
        box = self._box(p.build_payloads(d))
        assert box["y"] == 99

    def test_zero_screen_height_falls_back(self):
        p = NeutronPanel(FakeOverlay(), lambda: None, x=24, y=99, screen_height=0)
        d = _panel_data(_route(status="plotting", destination="Sol"))
        box = self._box(p.build_payloads(d))
        assert box["y"] == 99

    def test_centering_clamped_to_zero(self):
        # A screen shorter than the box must not push the panel off the top.
        p = NeutronPanel(FakeOverlay(), lambda: None, x=24, y=24, screen_height=50)
        d = _panel_data(_route(status="plotting", destination="Sol"))
        box = self._box(p.build_payloads(d))
        assert box["y"] == 0

    def test_centering_tracks_state_height(self):
        # Different states have different heights; each is centred independently.
        p = NeutronPanel(FakeOverlay(), lambda: None, x=24, y=24, screen_height=1440)
        box_plot = self._box(p.build_payloads(_panel_data(_route(status="plotting", destination="Sol"))))
        box_fail = self._box(p.build_payloads(_panel_data(_route(status="failed", message="boom"))))
        assert box_plot["y"] == (1440 - box_plot["h"]) // 2
        assert box_fail["y"] == (1440 - box_fail["h"]) // 2
        assert box_plot["y"] != box_fail["y"]


class TestWrapText:
    """_wrap_text: pure word-wrap keeping every line inside the pixel budget."""

    def test_short_text_is_one_line(self):
        assert _wrap_text("Cancel with !nr cancel") == ["Cancel with !nr cancel"]

    def test_empty_text_returns_one_empty_line(self):
        assert _wrap_text("") == [""]

    def test_long_text_wraps_and_preserves_words(self):
        text = "AUTO-PLOT SKIPPED — game window not in foreground"
        lines = _wrap_text(text)
        assert len(lines) == 2
        assert " ".join(lines) == text
        budget = WRAP_W // _WRAP_CHAR_PX
        assert all(len(ln) <= budget for ln in lines)

    def test_overlong_word_is_hard_split(self):
        lines = _wrap_text("x" * 100)
        budget = WRAP_W // _WRAP_CHAR_PX
        assert all(len(ln) <= budget for ln in lines)
        assert "".join(lines) == "x" * 100

    def test_newline_paragraphs_stay_separate(self):
        assert _wrap_text("one\ntwo") == ["one", "two"]

    def test_custom_wrap_w(self):
        # 24 px -> 3-char budget -> hard split.
        assert _wrap_text("abcdef", wrap_w=24) == ["abc", "def"]


class TestWrappedPayloads:
    """build_payloads emits one payload per wrapped line (nr_line_i_k / nr_autotext_k)."""

    def test_long_body_line_gets_numbered_payloads(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        # Plotting rows: spin, "Querying..." (fits), "to Sol" (fits),
        # and the hint (too long -> wraps to two payloads).
        d = _panel_data(_route(status="plotting", destination="Sol"))
        payloads = p.build_payloads(d)
        ids = [pl["id"] for pl in payloads if pl["id"].startswith("nr_line_")]
        assert ids == ["nr_line_1_0", "nr_line_2_0", "nr_line_3_0", "nr_line_3_1"]
        ys = {pl["id"]: pl["y"] for pl in payloads if pl["kind"] == "text"}
        assert ys["nr_line_3_1"] == ys["nr_line_3_0"] + LINE_H

    def test_autobox_grows_and_centres_dot_when_wrapped(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        route = _route(
            active=True,
            autoplot=True,
            autoplot_state="skipped",
            autoplot_msg="game window not in foreground",
            jumps=[{"system": "A", "distance_jumped": 10.0}],
        )
        payloads = p.build_payloads(_panel_data(route))
        box = next(pl for pl in payloads if pl["id"] == "nr_autobox")
        dot = next(pl for pl in payloads if pl["id"] == "nr_adot")
        auto_ids = [pl["id"] for pl in payloads if pl["id"].startswith("nr_autotext")]
        assert auto_ids == ["nr_autotext_0", "nr_autotext_1"]
        assert box["h"] == 2 * LINE_H  # grew past AUTO_BOX_H for the second line
        assert dot["y"] == box["y"] + box["h"] // 2  # vertically centred

    def test_autobox_keeps_min_height_for_short_message(self):
        p = NeutronPanel(FakeOverlay(), lambda: None)
        route = _route(
            active=True, autoplot=True, autoplot_state="sent", jumps=[{"system": "A", "distance_jumped": 10.0}]
        )
        payloads = p.build_payloads(_panel_data(route))
        box = next(pl for pl in payloads if pl["id"] == "nr_autobox")
        assert box["h"] == AUTO_BOX_H
        assert [pl["id"] for pl in payloads if pl["id"].startswith("nr_autotext")] == ["nr_autotext_0"]
