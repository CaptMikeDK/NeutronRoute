"""Spansh neutron-route API client.

HTTP client for the Spansh neutron-route API. Contract (verified live
against the API):

* ``POST https://spansh.co.uk/api/route`` with form-encoded fields
  ``from``, ``to``, ``range``, ``supercharge_multiplier`` and optional
  repeated ``via`` fields -> ``202`` with ``{"job": "<id>"}``.
* Poll ``GET /api/results/<job>`` until ``result`` appears (or the poll
  budget runs out). The result carries ``system_jumps`` where index 0 is
  the ORIGIN system - the client strips it so ``legs[0]`` is always the
  next system to fly to.

Pure logic: the opener is injectable so tests never touch the network.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

API_BASE = "https://spansh.co.uk"
USER_AGENT = "NeutronRoute-EDMC-plugin"

#: A leg as stored in the route state.
Leg = dict[str, Any]


class SpanshError(RuntimeError):
    """A readable failure message from the Spansh API (or our polling)."""


def _default_open(request: urllib.request.Request, timeout: float) -> Any:
    """urlopen, but turn HTTP errors into a readable Spansh message."""
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        try:
            msg = json.loads(body).get("error") or body
        except Exception:
            msg = body
        raise SpanshError(f"Spansh HTTP {e.code}: {msg}") from e


def _post_route(
    opener: Callable[..., Any],
    current: str,
    destination: str,
    jump_range: float,
    supercharge: int,
    via: Sequence[str],
    timeout: float,
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "from": current,
        "to": destination,
        "range": f"{jump_range:.1f}",
        "supercharge_multiplier": str(supercharge),
    }
    for v in via[:5]:  # Spansh accepts at most 5 via stops
        fields.setdefault("via", []).append(v)
    data = urllib.parse.urlencode(fields, doseq=True).encode("utf-8")
    req = urllib.request.Request(
        f"{API_BASE}/api/route",
        data=data,
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with opener(req, timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _poll_result(
    opener: Callable[..., Any],
    job_id: str,
    timeout: float,
    poll_interval: float = 1.0,
    max_polls: int = 20,
) -> dict[str, Any]:
    url = f"{API_BASE}/api/results/{job_id}"
    for _ in range(max_polls):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with opener(req, timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
        if payload.get("error"):
            raise SpanshError(str(payload["error"]))
        if "result" in payload:
            return payload["result"]
        time.sleep(poll_interval)
    raise SpanshError(f"Spansh job {job_id} timed out after {max_polls} polls")


def plot_route(
    current: str,
    destination: str,
    jump_range: float,
    supercharge: int,
    via: Sequence[str] = (),
    *,
    opener: Callable[..., Any] = _default_open,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Plot a neutron route and return the full result.

    Returns a dict with keys:

    * ``legs``           - list of legs (origin stripped, so ``legs[0]``
      is the next system to fly to)
    * ``origin``         - source system name (falls back to ``current``)
    * ``destination``    - destination system name (falls back to ``destination``)
    * ``total_distance`` - total route distance in ly
    * ``total_jumps``    - jump count reported by Spansh

    Raises :class:`SpanshError` on any API or network failure.
    """
    if not current or not destination:
        raise SpanshError("Both current and destination systems are required")
    if jump_range < 1.0:
        raise SpanshError("Jump range must be at least 1.0 ly")

    post = _post_route(opener, current, destination, jump_range, supercharge, via, timeout)
    job_id = post.get("job")
    if not job_id:
        raise SpanshError(f"Spansh did not return a job id: {post}")

    result = _poll_result(opener, job_id, timeout)
    jumps = result.get("system_jumps") or []
    if not jumps:
        raise SpanshError("Spansh returned an empty route")

    # Index 0 is the origin system - strip it so legs[0] is the next stop.
    legs = jumps[1:] if len(jumps) > 1 else jumps
    source = result.get("source_system") or {}
    dest = result.get("destination_system") or {}
    return {
        "legs": legs,
        "origin": source.get("name") or current,
        "destination": dest.get("name") or destination,
        "total_distance": result.get("distance") or 0.0,
        "total_jumps": result.get("total_jumps") or len(legs),
    }
