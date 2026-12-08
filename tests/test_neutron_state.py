"""Tests for neutron_state.RouteState: persistence, load gating, clear."""

from __future__ import annotations

import json

from neutron_state import PERSISTED_KEYS, RouteState


def _active_route() -> dict:
    return {
        "active": True,
        "status": "ready",
        "message": "",
        "jumps": [
            {
                "system": "Leg1",
                "x": 1.0,
                "y": 2.0,
                "z": 3.0,
                "distance_jumped": 17.0,
                "distance_left": 100.0,
                "jumps": 1,
                "neutron_star": True,
                "id64": 7,
            },
        ],
        "index": 0,
        "origin": "Home",
        "destination": "Far",
        "total_jumps": 1,
        "total_distance": 117.0,
        "via": [],
        "seq": 3,
    }


class TestInitialState:
    def test_initial_data_has_all_keys(self):
        data = RouteState().data
        for key in (
            "active",
            "status",
            "message",
            "jumps",
            "index",
            "origin",
            "destination",
            "total_jumps",
            "total_distance",
            "via",
            "seq",
            "autoplot",
            "autoplot_state",
            "autoplot_msg",
        ):
            assert key in data
        assert data["active"] is False
        assert data["status"] == ""
        assert data["jumps"] == []
        assert data["seq"] == 0

    def test_persisted_keys_are_subset_of_data(self):
        data = RouteState().data
        for key in PERSISTED_KEYS:
            assert key in data


class TestSave:
    def test_save_writes_only_persisted_keys(self, tmp_path):
        path = str(tmp_path / "state.json")
        st = RouteState(path)
        st.data.update(_active_route())
        st.data["status"] = "plotting"  # runtime-only key
        st.data["autoplot"] = True  # runtime-only key
        st.save()

        with open(path, encoding="utf-8") as fh:
            snap = json.load(fh)
        assert set(snap) == set(PERSISTED_KEYS)
        assert "status" not in snap
        assert "autoplot" not in snap

    def test_save_is_atomic_no_tmp_leftover(self, tmp_path):
        path = str(tmp_path / "state.json")
        st = RouteState(path)
        st.data.update(_active_route())
        st.save()
        assert not (tmp_path / "state.json.tmp").exists()
        assert (tmp_path / "state.json").exists()

    def test_save_without_path_is_noop(self):
        st = RouteState(None)
        st.data.update(_active_route())
        st.save()  # must not raise

    def test_save_swallows_unwritable_path(self, tmp_path):
        # A directory where the file should go -> open() fails -> logged, not raised.
        st = RouteState(str(tmp_path))
        st.data.update(_active_route())
        st.save()  # must not raise


class TestLoad:
    def test_load_restores_active_route(self, tmp_path):
        path = tmp_path / "state.json"
        path.write_text(json.dumps(_active_route()), encoding="utf-8")
        st = RouteState(str(path))
        st.load()
        assert st.data["active"] is True
        assert st.data["destination"] == "Far"
        assert len(st.data["jumps"]) == 1
        assert st.data["status"] == "ready"  # jumps exist -> ready
        assert st.data["seq"] == 3

    def test_load_ignores_inactive_route(self, tmp_path):
        path = tmp_path / "state.json"
        snap = _active_route()
        snap["active"] = False
        path.write_text(json.dumps(snap), encoding="utf-8")
        st = RouteState(str(path))
        st.load()
        assert st.data["active"] is False
        assert st.data["jumps"] == []  # not restored

    def test_load_missing_file_is_noop(self, tmp_path):
        st = RouteState(str(tmp_path / "nope.json"))
        st.load()  # must not raise
        assert st.data["active"] is False

    def test_load_corrupt_file_is_noop(self, tmp_path):
        path = tmp_path / "state.json"
        path.write_text("{not json", encoding="utf-8")
        st = RouteState(str(path))
        st.load()  # must not raise
        assert st.data["active"] is False

    def test_load_non_dict_json_is_noop(self, tmp_path):
        path = tmp_path / "state.json"
        path.write_text("[1, 2, 3]", encoding="utf-8")
        st = RouteState(str(path))
        st.load()
        assert st.data["active"] is False

    def test_roundtrip_save_then_load(self, tmp_path):
        path = str(tmp_path / "state.json")
        st1 = RouteState(path)
        st1.data.update(_active_route())
        st1.save()

        st2 = RouteState(path)
        st2.load()
        assert st2.data["jumps"] == st1.data["jumps"]
        assert st2.data["total_distance"] == 117.0
        assert st2.data["origin"] == "Home"


class TestClear:
    def test_clear_resets_everything_and_bumps_seq(self):
        st = RouteState()
        st.data.update(_active_route())
        st.data["autoplot"] = True
        st.data["autoplot_state"] = "sent"
        before_seq = st.data["seq"]
        st.clear()

        assert st.data["active"] is False
        assert st.data["jumps"] == []
        assert st.data["index"] == 0
        assert st.data["origin"] is None
        assert st.data["destination"] is None
        assert st.data["total_jumps"] == 0
        assert st.data["total_distance"] == 0.0
        assert st.data["via"] == []
        assert st.data["status"] == ""
        assert st.data["message"] == ""
        assert st.data["autoplot"] is False
        assert st.data["autoplot_state"] == ""
        assert st.data["autoplot_msg"] == ""
        assert st.data["seq"] == before_seq + 1

    def test_clear_keeps_same_dict_object(self):
        st = RouteState()
        data_ref = st.data
        st.clear()
        assert st.data is data_ref
