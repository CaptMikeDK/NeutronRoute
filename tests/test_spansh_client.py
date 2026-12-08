"""Tests for spansh_client.plot_route — all HTTP is faked via the opener."""

from __future__ import annotations

import json

import pytest

import spansh_client
from spansh_client import SpanshError, plot_route


class FakeResponse:
    """Context-manager response wrapping a JSON-serialisable payload."""

    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """Returns queued responses in order and records every request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []  # (url, method, data-or-None)
        self.request_objs = []  # the urllib Request objects (for header checks)

    def __call__(self, request, timeout):
        self.requests.append((request.full_url, request.get_method(), request.data))
        self.request_objs.append(request)
        if not self.responses:
            raise AssertionError("FakeOpener ran out of queued responses")
        return FakeResponse(self.responses.pop(0))


def _result_payload(n_jumps=3, distance=2500.0, total_jumps=None):
    """A Spansh /api/results payload: system_jumps[0] is the ORIGIN."""
    jumps = [
        {
            "system": "Origin",
            "x": 0.0,
            "y": 0.0,
            "z": 0.0,
            "distance_jumped": 0.0,
            "distance_left": distance,
            "jumps": n_jumps - 1,
            "neutron_star": False,
            "id64": 1,
        },
    ]
    for i in range(1, n_jumps):
        jumps.append(
            {
                "system": f"Leg{i}",
                "x": float(i),
                "y": float(i),
                "z": 0.0,
                "distance_jumped": distance / (n_jumps - 1),
                "distance_left": distance - i * distance / (n_jumps - 1),
                "jumps": n_jumps - 1 - i,
                "neutron_star": True,
                "id64": 100 + i,
            }
        )
    return {
        "result": {
            "system_jumps": jumps,
            "distance": distance,
            "total_jumps": total_jumps if total_jumps is not None else n_jumps - 1,
            "source_system": {"name": "Origin"},
            "destination_system": {"name": "Destination"},
        }
    }


class TestValidation:
    def test_missing_current_raises(self):
        with pytest.raises(SpanshError, match="Both current and destination systems are required"):
            plot_route("", "X", 30.0, 4, opener=FakeOpener())

    def test_missing_destination_raises(self):
        with pytest.raises(SpanshError, match="Both current and destination systems are required"):
            plot_route("X", "", 30.0, 4, opener=FakeOpener())

    def test_short_jump_range_raises(self):
        with pytest.raises(SpanshError, match="Jump range must be at least 1.0 ly"):
            plot_route("X", "Y", 0.5, 4, opener=FakeOpener())

    def test_validation_never_calls_opener(self):
        opener = FakeOpener()
        with pytest.raises(SpanshError):
            plot_route("", "", 0.0, 4, opener=opener)
        assert opener.requests == []


class TestPlotRoute:
    def test_success_strips_origin_leg(self):
        opener = FakeOpener({"job": "job-123"}, _result_payload(n_jumps=3))
        out = plot_route("Origin", "Destination", 30.0, 4, opener=opener)

        assert out["origin"] == "Origin"
        assert out["destination"] == "Destination"
        assert out["total_distance"] == 2500.0
        assert out["total_jumps"] == 2
        # legs[0] must be the NEXT system to fly to, not the origin.
        assert [leg["system"] for leg in out["legs"]] == ["Leg1", "Leg2"]

    def test_post_request_shape(self):
        opener = FakeOpener({"job": "job-123"}, _result_payload())
        plot_route("Origin", "Destination", 30.0, 6, via=("A", "B"), opener=opener)

        url, method, data = opener.requests[0]
        assert url == "https://spansh.co.uk/api/route"
        assert method == "POST"
        fields = dict(pair.split("=", 1) for pair in data.decode("utf-8").split("&"))
        assert fields["from"] == "Origin"
        assert fields["to"] == "Destination"
        assert fields["range"] == "30.0"
        assert fields["supercharge_multiplier"] == "6"
        # via stops are repeated form fields (doseq encoding)
        assert "via=A" in data.decode("utf-8")
        assert "via=B" in data.decode("utf-8")

    def test_via_capped_at_five(self):
        opener = FakeOpener({"job": "job-123"}, _result_payload())
        plot_route("A", "Z", 30.0, 4, via=("1", "2", "3", "4", "5", "6", "7"), opener=opener)
        data = opener.requests[0][2].decode("utf-8")
        assert data.count("via=") == 5

    def test_polls_results_endpoint(self):
        opener = FakeOpener({"job": "job-123"}, _result_payload())
        plot_route("Origin", "Destination", 30.0, 4, opener=opener)
        assert opener.requests[1][0] == "https://spansh.co.uk/api/results/job-123"
        assert opener.requests[1][1] == "GET"

    def test_user_agent_header(self):
        opener = FakeOpener({"job": "job-123"}, _result_payload())
        plot_route("Origin", "Destination", 30.0, 4, opener=opener)
        # urllib capitalises header names ("User-agent"); the client must
        # identify itself so Spansh can rate-limit per plugin.
        post_req = opener.request_objs[0]
        assert post_req.get_header("User-agent") == spansh_client.USER_AGENT
        poll_req = opener.request_objs[1]
        assert poll_req.get_header("User-agent") == spansh_client.USER_AGENT

    def test_missing_job_id_raises(self):
        opener = FakeOpener({"error": "nope"})
        with pytest.raises(SpanshError, match="did not return a job id"):
            plot_route("A", "B", 30.0, 4, opener=opener)

    def test_error_payload_raises(self):
        opener = FakeOpener({"job": "job-1"}, {"error": "Route too long"})
        with pytest.raises(SpanshError, match="Route too long"):
            plot_route("A", "B", 30.0, 4, opener=opener)

    def test_empty_route_raises(self):
        opener = FakeOpener({"job": "job-1"}, {"result": {"system_jumps": []}})
        with pytest.raises(SpanshError, match="empty route"):
            plot_route("A", "B", 30.0, 4, opener=opener)

    def test_single_jump_keeps_that_leg(self):
        # A one-jump route: system_jumps has origin + 1 leg; stripping the
        # origin must still leave the leg.
        payload = {
            "result": {
                "system_jumps": [
                    {"system": "A", "distance_jumped": 0.0},
                    {"system": "B", "distance_jumped": 100.0},
                ],
                "distance": 100.0,
                "total_jumps": 1,
            }
        }
        opener = FakeOpener({"job": "job-1"}, payload)
        out = plot_route("A", "B", 30.0, 4, opener=opener)
        assert [leg["system"] for leg in out["legs"]] == ["B"]

    def test_origin_destination_fall_back_to_arguments(self):
        payload = {"result": {"system_jumps": [{"system": "A"}, {"system": "B"}], "distance": 50.0}}
        opener = FakeOpener({"job": "job-1"}, payload)
        out = plot_route("Alpha Centauri", "Sol", 30.0, 4, opener=opener)
        assert out["origin"] == "Alpha Centauri"
        assert out["destination"] == "Sol"
        assert out["total_jumps"] == 1  # falls back to len(legs)

    def test_poll_timeout_raises(self, monkeypatch):
        # Every poll returns "still working"; the client must give up.
        monkeypatch.setattr(spansh_client.time, "sleep", lambda s: None)
        opener = _NeverReadyOpener()
        with pytest.raises(SpanshError, match="timed out after 20 polls"):
            plot_route("A", "B", 30.0, 4, opener=opener)
        # 1 POST + 20 polls
        assert len(opener.requests) == 21

    def test_default_open_is_urlopen_based(self):
        # Sanity: the production opener exists and is not the fake.
        assert callable(spansh_client._default_open)
        assert spansh_client._default_open is not FakeOpener()


class _NeverReadyOpener:
    """Answers the POST with a job id, then every poll with 'still working'."""

    def __init__(self):
        self.requests = []
        self.calls = 0

    def __call__(self, request, timeout):
        self.requests.append(request.full_url)
        self.calls += 1
        if self.calls == 1:
            return FakeResponse({"job": "job-1"})
        return FakeResponse({})
