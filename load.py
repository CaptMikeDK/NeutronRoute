"""NeutronRoute — Neutron Route panel for EDMC.

EDMC plugin entrypoint. Renders the neutron-route panel via the
EDMCModernOverlay shim (no HTTP server, no OBS), tracks a live jump range
from the journal + dashboard feed, and offers guarded SendInput auto-plot
(off by default, requires game focus and a non-blocked journal state).

Chat commands (sent by the local CMDR in game chat): ``!nr plot``,
``!nr yes``, ``!nr no``, ``!nr cancel``, ``!nr status``, ``!nr help``.

EDMC hooks used: plugin_start3, plugin_stop, plugin_prefs, prefs_changed,
journal_entry, dashboard_entry, cmdr_changed.
"""

from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

# --- sys.path bootstrap: ModernOverlay plugin root for the shim ------------
_HERE = Path(__file__).resolve().parent
# EDMC appends the plugins dir to sys.path; ModernOverlay is a sibling.
_MO_ROOT = _HERE.parent / "EDMCModernOverlay"
if not _MO_ROOT.is_dir():
    _MO_ROOT = Path(os.environ.get("LOCALAPPDATA", "")) / "EDMarketConnector" / "plugins" / "EDMCModernOverlay"
if str(_MO_ROOT) not in sys.path:
    sys.path.insert(0, str(_MO_ROOT))

from EDMCOverlay.edmcoverlay import Overlay

from chat_commands import ChatCommands
from jump_range import JumpRange
from neutron_autoplot import plot_next_leg
from neutron_config import (
    DEFAULTS,
    KEY_AUTOASK,
    KEY_AUTOLOT,
    KEY_AUTOLOT_DELAY,
    KEY_COPY,
    KEY_ENABLED,
    KEY_MIN_LY,
    KEY_PANEL_X,
    KEY_PANEL_Y,
    KEY_ROUTE_BTN_X,
    KEY_ROUTE_BTN_Y,
    KEY_SHOW_IDLE,
    KEY_SUPERCHARGE,
    Settings,
)
from neutron_hotkey import GlobalHotkey, format_hotkey, read_hotkey_map, register_hotkey
from neutron_state import RouteState
from overlay_panel import NeutronPanel, PanelData
from spansh_client import SpanshError, plot_route

log = logging.getLogger("NeutronRoute")

PLUGIN_NAME = "NeutronRoute"
PLUGIN_VERSION = "1.0.0"

# --- module metadata expected by the EDMC plugin loader --------------------
name = PLUGIN_NAME
plugin_name = PLUGIN_NAME
version = PLUGIN_VERSION
cmdr = ""

# --- shared state (everything guarded by _lock) -----------------------------
_lock = threading.RLock()
_settings = Settings()
_state: RouteState | None = None
_jump_range = JumpRange()
_panel: NeutronPanel | None = None
_overlay: Overlay | None = None
_chat: ChatCommands | None = None

#: Registered global hotkeys keyed by action name ("toggle", "yes", "no",
#: "autoplot_on", "autoplot_off" — see ``neutron_hotkey.HOTKEY_ACTIONS``). An
#: action is absent when its hotkey could not be registered (non-Windows, or
#: the combination is taken). Only read/written on the EDMC thread (start/stop),
#: never from a hotkey callback.
_hotkeys: dict[str, GlobalHotkey] = {}

#: The game's plotted route: {"route": [dict], "index": int, "current": str|None,
#: "current_pos": list|None}. route[0] is the ORIGIN (where the route was
#: plotted from); index points at the system the CMDR is currently in.
_game_route: dict[str, Any] = {"route": [], "index": 0, "current": None, "current_pos": None}

#: Set when the user dismissed the ask-state prompt (a destination name, not a
#: bool); cleared on a new plot or a CMDR change.
_dismissed: str | None = None

#: Destination the auto-ask feature has already auto-plotted (see
#: :func:`_maybe_auto_plot`). Prevents the same game route re-triggering a
#: Spansh plot on every NavRoute event; cleared on a new destination, a
#: NavRouteClear or a CMDR change.
_autoask_done: str | None = None

#: True while a Spansh plot request is in flight (guards double-plot).
_plotting = False

#: The CMDR the plugin is currently tracking (set by the hooks).
_cmdr: str = ""

#: Chat reply counter for the nr_chat_N id namespace (never collides with the
#: panel's nr_line_N / nr_strip / nr_cur / nr_dest ids).
_chat_seq = 0

#: tk variables from the last plugin_prefs call, keyed by full config key.
#: prefs_changed reads these and persists them to EDMC config (the OK button).
_prefs_vars: dict[str, Any] = {}


# ---------------------------------------------------------------------------
# Settings helpers
# ---------------------------------------------------------------------------


def _load_settings() -> Settings:
    """Read persisted settings from EDMC config (keys are lower-cased by EDMC)."""
    try:
        from config import config as edmc_config
    except Exception:  # pragma: no cover - outside EDMC
        return Settings()
    mapping: dict[str, Any] = {}
    for key, default in DEFAULTS.items():
        try:
            mapping[key] = edmc_config.get_str(key, default)
        except Exception:
            mapping[key] = default
    try:
        return Settings.from_mapping(mapping)
    except Exception:  # pragma: no cover - defensive
        return Settings()


def _save_settings() -> None:
    try:
        from config import config as edmc_config

        edmc_config.save()
    except Exception:  # pragma: no cover
        log.exception("NeutronRoute: failed to save config")


def _screen_height() -> int | None:
    """Return the primary screen height in pixels, or ``None`` if unknown.

    Used to vertically centre the panel (see :meth:`NeutronPanel._effective_y`).
    Win32-only via ``GetSystemMetrics(SM_CYSCREEN)``; on any other platform —
    or if the call fails — this returns ``None`` and the panel falls back to
    its configured ``y`` anchor. Isolated here so tests can monkeypatch it and
    never touch the real Win32 layer.
    """
    try:
        value = ctypes.windll.user32.GetSystemMetrics(1)  # SM_CYSCREEN
    except Exception:  # pragma: no cover - non-Windows / no display
        return None
    try:
        height = int(value)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return None
    return height if height > 0 else None


# ---------------------------------------------------------------------------
# Journal location helpers
# ---------------------------------------------------------------------------


def _journal_dir() -> Path | None:
    """Resolve the journal directory: EDMC config first, then the usual spots."""
    try:
        from config import config as edmc_config

        d = edmc_config.get_str("journaldir", "")
        if not d:
            djj = edmc_config.default_journal_dir
            d = djj() if callable(djj) else djj
    except Exception:
        d = ""
    if d:
        try:
            p = Path(d)
            if p.is_dir():
                return p
        except Exception:
            pass
    home = Path(os.path.expanduser("~"))
    for cand in (
        home / "Saved Games" / "Frontier Developments" / "Elite Dangerous",
        home / "OneDrive" / "Saved Games" / "Frontier Developments" / "Elite Dangerous",
    ):
        try:
            if cand.is_dir():
                return cand
        except Exception:
            continue
    return None


def _read_nav_route() -> dict[str, Any]:
    """Read NavRoute.json (the game writes it when a route is plotted; the
    NavRoute journal event itself carries no Route array)."""
    jdir = _journal_dir()
    if jdir is None:
        return {"Route": []}
    path = jdir / "NavRoute.json"
    try:
        with path.open("r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {"Route": []}


def _bootstrap_current_system() -> str | None:
    """Scan the newest journal files for the last FSDJump/Location/CarrierJump
    that carries a StarSystem (and StarPos when present)."""
    jdir = _journal_dir()
    if jdir is None:
        return None
    try:
        files = sorted(jdir.glob("Journal.*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    except Exception:
        return None
    for path in files[:15]:
        try:
            with path.open("r", encoding="utf-8-sig", errors="replace") as fh:
                lines = fh.readlines()
        except Exception:
            continue
        current: str | None = None
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except Exception:
                continue
            if entry.get("event") in ("FSDJump", "Location", "CarrierJump"):
                star_system = entry.get("StarSystem")
                if star_system:
                    current = star_system
        if current:
            return current
    return None


def _route_clean(route: Any) -> list[dict[str, Any]]:
    """Keep only well-formed route entries."""
    out: list[dict[str, Any]] = []
    for r in route or []:
        if not isinstance(r, dict):
            continue
        pos = r.get("StarPos")
        if isinstance(pos, list) and len(pos) == 3:
            try:
                pos = [float(v) for v in pos]
            except (TypeError, ValueError):
                continue
            out.append(
                {
                    "StarSystem": r.get("StarSystem") or "?",
                    "StarPos": pos,
                    "StarClass": r.get("StarClass") or "",
                    "SystemAddress": r.get("SystemAddress"),
                }
            )
    return out


def _locate_in_route(route: list[dict[str, Any]], system: str | None, pos: Any) -> bool:
    """Point index at the current system if it's on the route (case-insensitive
    name match, falling back to StarPos within 0.1 on each axis). Off-route
    jumps keep the last known index. Called with _lock held."""
    cur = (system or "").lower()
    for i, r in enumerate(route):
        if str(r.get("StarSystem", "")).lower() == cur:
            _game_route["index"] = i
            return True
    if isinstance(pos, (list, tuple)) and len(pos) == 3:
        for i, r in enumerate(route):
            sp = r.get("StarPos")
            if (
                isinstance(sp, (list, tuple))
                and len(sp) == 3
                and abs(sp[0] - pos[0]) < 0.1
                and abs(sp[1] - pos[1]) < 0.1
                and abs(sp[2] - pos[2]) < 0.1
            ):
                _game_route["index"] = i
                _game_route["current"] = r.get("StarSystem")
                return True
    return False


def _set_game_route(route: Any, from_startup: bool = False) -> None:
    """Install a freshly plotted game route. Called with _lock held."""
    route = _route_clean(route)
    if len(route) < 2:
        route = []
    _game_route["route"] = route
    _game_route["index"] = 0
    if route and not from_startup:
        # The game always plots from the system you're in, so a freshly
        # plotted route's first stop IS where you are now.
        _game_route["current"] = route[0]["StarSystem"]
        _game_route["current_pos"] = list(route[0]["StarPos"])
    found = _locate_in_route(route, _game_route.get("current"), _game_route.get("current_pos"))
    if from_startup and route and (not found or _game_route["index"] >= len(route) - 1):
        # A leftover NavRoute.json from an earlier session that you're not on
        # (or have already finished) - don't show a stale route.
        _game_route["route"] = []
        _game_route["index"] = 0


def _nav_route_load(attempts_left: int = 6) -> None:
    """Read NavRoute.json, retrying briefly as the game may still be writing
    it when the NavRoute event fires.
    Also verifies a pending auto-plot against the plotted route."""
    nav = _read_nav_route()
    route = nav.get("Route") or []
    if not route and attempts_left > 0:
        # Empty file mid-write: try again shortly.
        t = threading.Timer(0.25, _nav_route_load, kwargs={"attempts_left": attempts_left - 1})
        t.daemon = True
        t.start()
        return
    with _lock:
        _set_game_route(route, from_startup=False)
        armed = _state is not None and _state.data.get("autoplot_state") == "sent"
        jumps = (_state.data.get("jumps") or []) if _state else []
        idx = (_state.data.get("index") or 0) if _state else 0
        expected = (jumps[idx].get("system") if 0 <= idx < len(jumps) else None) or ""
    _maybe_auto_plot()
    if not armed:
        return
    # Verify the plotted route really starts at the expected next leg.
    first = str((route[0] or {}).get("StarSystem") or "") if route else ""
    with _lock:
        if _state is None:
            return
        if first and expected and first.lower() != expected.lower():
            _state.data["autoplot_state"] = "failed"
            _state.data["autoplot_msg"] = f"auto-plot failed: game plotted to {first}, expected {expected}"
            _state.data["seq"] += 1
        else:
            _state.data["autoplot_state"] = ""
            _state.data["autoplot_msg"] = ""
            _state.data["seq"] += 1
        _state.save()


# ---------------------------------------------------------------------------
# Game-route summary
# ---------------------------------------------------------------------------


def _game_route_summary() -> dict[str, Any]:
    """Summary dict consumed by the panel: current system, route destination,
    jumps remaining, total distance left, and the live jump range."""
    route = _game_route.get("route") or []
    idx = _game_route.get("index", 0)
    if not route:
        return {
            "current": _game_route.get("current"),
            "destination": None,
            "jumps_remaining": 0,
            "total_distance": 0.0,
            "jump_range": _jump_range.current_jump_range(),
        }
    destination = str(route[-1].get("StarSystem", ""))
    jumps_remaining = max(0, len(route) - 1 - idx)
    total = 0.0
    for i in range(max(0, idx), len(route) - 1):
        try:
            a = route[i].get("StarPos")
            b = route[i + 1].get("StarPos")
            if a and b:
                total += math.dist(a, b)
        except Exception:
            continue
    return {
        "current": _game_route.get("current"),
        "destination": destination,
        "jumps_remaining": jumps_remaining,
        "total_distance": round(total, 2),
        "jump_range": _jump_range.current_jump_range(),
    }


# ---------------------------------------------------------------------------
# Journal entry handling
# ---------------------------------------------------------------------------


def _handle_journal_entry(entry: dict[str, Any]) -> None:
    """Process one journal event under the lock."""
    event = entry.get("event")
    if event is None:
        return

    if event == "LoadGame":
        _jump_range.note_loadout(entry)
        _jump_range.jump_completed()  # a fresh session: the boost is spent
        return

    if event == "Loadout":
        _jump_range.note_loadout(entry)
        return

    if event in ("FSDJump", "CarrierJump"):
        system = entry.get("StarSystem")
        if system:
            _game_route["current"] = system
            if isinstance(entry.get("StarPos"), list):
                _game_route["current_pos"] = entry.get("StarPos")
            _locate_in_route(_game_route.get("route") or [], system, _game_route.get("current_pos"))
        _neutron_arrived(system)
        _jump_range.jump_completed(entry.get("JumpDist"))
        return

    if event == "Location":
        system = entry.get("StarSystem")
        if system:
            _game_route["current"] = system
            if isinstance(entry.get("StarPos"), list):
                _game_route["current_pos"] = entry.get("StarPos")
            _locate_in_route(_game_route.get("route") or [], system, _game_route.get("current_pos"))
        _neutron_arrived(system)
        return

    if event == "NavRoute":
        # The journal event carries no Route array - the game writes the full
        # route to NavRoute.json, so re-read it (with retries) instead.
        _nav_route_load()
        return

    if event == "NavRouteClear":
        global _autoask_done
        with _lock:
            _game_route["route"] = []
            _game_route["index"] = 0
            _autoask_done = None
        return

    if event == "JetConeBoost":
        try:
            value = float(entry.get("BoostValue") or 0)
        except (TypeError, ValueError):
            value = 0.0
        if value > 1:
            _jump_range.note_boost(value)
        return

    if event == "Synthesis":
        name = entry.get("Name")
        if isinstance(name, str):
            _jump_range.note_injection(name)
        return

    if event in ("Died", "Shutdown"):
        _jump_range.jump_completed()  # the boost is spent; booster state unknown
        return


# ---------------------------------------------------------------------------
# Chat commands (!nr ...)
# ---------------------------------------------------------------------------


def _chat_reply(lines: Any) -> None:
    """Emit chat reply lines as overlay text in the nr_chat_N namespace
    (never collides with the panel's ids). ttl ~7 s so they linger a beat.
    Placed to the right of the panel (x=380) so the two never overlap."""
    global _chat_seq
    if _overlay is None:
        return
    if isinstance(lines, str):
        lines = [lines]
    for line in lines:
        with _lock:
            _chat_seq += 1
            seq = _chat_seq
        try:
            _overlay.send_message(f"nr_chat_{seq}", str(line), "#e8e8e8", 380, 24 + (seq % 8) * 26, ttl=7)
        except Exception:
            pass


def _cmd_plot() -> None:
    """!nr plot — plot a neutron route to the current game-route destination."""
    global _plotting, _dismissed
    with _lock:
        if _plotting:
            _chat_reply("ALREADY PLOTTING")
            return
        current = _game_route.get("current")
        if not current:
            _chat_reply("NO CURRENT SYSTEM - FLY SOMEWHERE FIRST")
            return
        destination = _game_route_summary().get("destination")
        if not destination:
            _chat_reply("NO GAME ROUTE - PLOT A ROUTE IN THE GALAXY MAP FIRST")
            return
        jump_range = _jump_range.current_jump_range()
        if jump_range is None or jump_range <= 0:
            _chat_reply("NO JUMP RANGE - FUEL UP OR CHECK THE FSD")
            return
        _plotting = True
        _dismissed = None
        if _state is not None:
            _state.data["status"] = "plotting"
            _state.data["message"] = f"PLOTTING {current.upper()} -> {destination.upper()}..."
        _chat_reply(f"PLOTTING {current} -> {destination}")
    threading.Thread(
        target=_neutron_plot_worker,
        args=(current, destination, float(jump_range)),
        name="NeutronRoute-Plot",
        daemon=True,
    ).start()


def _maybe_auto_plot() -> None:
    """Auto-plot the neutron route when a long game route is plotted.

    Called after a :func:`_nav_route_load` installs a fresh game route. Fires
    :func:`_cmd_plot` (the same path ``!nr yes`` uses) when the route is at
    least ``min_ly`` long and every plot guard would pass, so the ask-first
    prompt is skipped for routes worth plotting. Gated by
    ``neutronroute_autoask`` (on by default).

    Guards (all must hold):

    * the plugin is enabled and ``autoask`` is on;
    * nothing is already plotting;
    * the game route has a destination that is not the current system and has
      jumps remaining;
    * the route clears ``min_ly`` (when ``min_ly > 0``);
    * a live jump range is available (else the plot would be rejected);
    * the destination was not dismissed (``!nr no``);
    * this destination has not already been auto-plotted.
    """
    global _autoask_done
    if not _settings.enabled or not _settings.autoask:
        return
    with _lock:
        if _plotting:
            return
        summary = _game_route_summary()
        destination = summary.get("destination")
        if not destination:
            return
        if destination == summary.get("current"):
            return  # already there
        if not (summary.get("jumps_remaining", 0) > 0):
            return  # nothing left to fly
        if _settings.min_ly > 0 and summary.get("total_distance", 0.0) < _settings.min_ly:
            return  # below the neutron minimum
        jump_range = summary.get("jump_range")
        if jump_range is None or jump_range <= 0:
            return  # no live range (on foot / in an SRV) - the plot would be rejected
        if _dismissed == destination:
            return  # the user said no to this destination
        if _autoask_done == destination:
            return  # already auto-plotted for this destination
        _autoask_done = destination
    _chat_reply(f"AUTO-PLOTTING {destination}")
    _cmd_plot()


def _cmd_yes() -> None:
    """!nr yes — confirm the ask-first prompt (same as plot)."""
    _cmd_plot()


def _cmd_no() -> None:
    """!nr no — dismiss the ask-first prompt for this destination."""
    global _dismissed
    with _lock:
        destination = _game_route_summary().get("destination")
        if destination:
            _dismissed = str(destination)
        _chat_reply(f"DISMISSED {destination or ''}".strip())


def _cmd_cancel() -> None:
    """!nr cancel — abort the active route."""
    with _lock:
        if _state is not None:
            _state.clear()
            _state.save()
        _chat_reply("ROUTE CANCELLED")


def _cmd_status(lines: Any) -> None:
    """!nr status — report the current route status."""
    with _lock:
        if _state is None or not _state.data.get("active"):
            _chat_reply("NO ACTIVE ROUTE")
            return
        data = _state.data
        jumps = data.get("jumps") or []
        idx = int(data.get("index") or 0)
        remaining = max(0, len(jumps) - idx)
        _chat_reply(f"{data.get('origin', '?')} -> {data.get('destination', '?')}: {remaining} jumps remaining")


def _cmd_help(lines: Any) -> None:
    """!nr help — show the help lines."""
    _chat_reply(lines)


_HANDLERS = {
    "plot": _cmd_plot,
    "yes": _cmd_yes,
    "no": _cmd_no,
    "cancel": _cmd_cancel,
    "status": _cmd_status,
    "help": _cmd_help,
}


# ---------------------------------------------------------------------------
# Plot worker (runs on its own thread)
# ---------------------------------------------------------------------------


def _neutron_plot_worker(current: str, destination: str, jump_range: float) -> None:
    """POST the route request to Spansh, poll for the result, then load the
    jumps into the panel. Never blocks the journal thread."""
    global _plotting, _dismissed
    try:
        result = plot_route(
            current,
            destination,
            jump_range,
            _settings.supercharge,
            via=(_state.data.get("via") if _state else ()) or (),
        )
        legs = result.get("legs") or []
        total_distance = float(result.get("total_distance") or 0.0)
        min_ly = _settings.min_ly
        if min_ly > 0 and total_distance < min_ly:
            with _lock:
                if _state is not None:
                    _state.data["status"] = "failed"
                    _state.data["message"] = f"TOO SHORT: {total_distance:.1f} ly < {min_ly:.0f} ly minimum"
            _chat_reply(f"TOO SHORT: {total_distance:.1f} ly < {min_ly:.0f} ly minimum")
            return
        with _lock:
            if _state is not None:
                _state.data.update(
                    {
                        "active": True,
                        "status": "ready",
                        "message": "",
                        "jumps": [
                            {
                                "system": j.get("system"),
                                "x": j.get("x"),
                                "y": j.get("y"),
                                "z": j.get("z"),
                                "distance_jumped": j.get("distance_jumped"),
                                "distance_left": j.get("distance_left"),
                                "jumps": j.get("jumps"),
                                "neutron_star": bool(j.get("neutron_star")),
                                "id64": j.get("id64"),
                            }
                            for j in legs
                        ],
                        "index": 0,
                        "origin": result.get("origin") or current,
                        "destination": result.get("destination") or destination,
                        "total_jumps": result.get("total_jumps") or len(legs),
                        "total_distance": total_distance,
                        "via": list((_state.data.get("via") if _state else ()) or ()),
                        "seq": int(_state.data.get("seq") or 0) + 1,
                        "autoplot": False,
                        "autoplot_state": "",
                        "autoplot_msg": "",
                    }
                )
                _state.save()
            _dismissed = None
        _chat_reply(f"PLOT OK: {len(legs)} jumps, {total_distance:.1f} ly")
        _neutron_arm_autoplot()
        log.info("NeutronRoute: route plotted to %s", result.get("destination") or destination)
    except SpanshError as exc:
        with _lock:
            if _state is not None:
                _state.data["status"] = "failed"
                _state.data["message"] = f"PLOT FAILED: {exc}"[:120]
        _chat_reply(f"PLOT FAILED: {str(exc)[:120]}")
    except Exception as exc:  # pragma: no cover - defensive
        log.exception("NeutronRoute: plot worker failed")
        with _lock:
            if _state is not None:
                _state.data["status"] = "failed"
                _state.data["message"] = f"PLOT FAILED: {exc}"[:120]
        _chat_reply(f"PLOT FAILED: {str(exc)[:120]}")
    finally:
        with _lock:
            _plotting = False


# ---------------------------------------------------------------------------
# Auto-plot (arm / next / arrived / thread; guarded, off by default)
# ---------------------------------------------------------------------------


def _neutron_arm_autoplot() -> None:
    """If auto-plot is on, arm the first leg. Called with _lock NOT held."""
    if not _settings.autoplot:
        return
    with _lock:
        if _state is None or not _state.data.get("active"):
            return
        _state.data["autoplot"] = True
        _state.data["autoplot_state"] = ""
        _state.data["autoplot_msg"] = ""
        _state.data["seq"] += 1


def _set_autoplot(enabled: bool) -> None:
    """Hotkey handler: switch auto-plot on/off (Ctrl+Alt+U / Ctrl+Alt+I).

    Runs on the hotkey thread. Mirrors the "Auto-plot" checkbox in the EDMC
    prefs dialog: the flag is written back to the ``neutronroute_autoplot``
    config key so the panel badge and a later ``prefs_changed`` stay consistent.
    Turning it **on** arms the next leg when a route is active (via
    :func:`_neutron_arm_autoplot`); turning it **off** disarms the active route.
    A no-op setting change still replies, so the press is never silent.
    """
    global _settings
    with _lock:
        _settings = replace(_settings, autoplot=enabled)
    # Persist the flag (best-effort: a config error must never break the hotkey).
    try:
        from config import config as edmc_config

        edmc_config.set(KEY_AUTOLOT, "1" if enabled else "0")
        edmc_config.save()
    except Exception:
        log.exception("NeutronRoute: failed to persist auto-plot flag")
    if enabled:
        _chat_reply("AUTO-PLOT ON")
        # Arms only when a route is active; must run with _lock NOT held.
        _neutron_arm_autoplot()
    else:
        with _lock:
            if _state is not None and _state.data.get("active"):
                _state.data["autoplot"] = False
                _state.data["autoplot_state"] = ""
                _state.data["autoplot_msg"] = ""
                _state.data["seq"] += 1
                _state.save()
        _chat_reply("AUTO-PLOT OFF")


def _neutron_next_leg() -> dict[str, Any] | None:
    """The jump to fly to next, or None when the route is done. _lock held."""
    if _state is None:
        return None
    jumps = _state.data.get("jumps") or []
    idx = _state.data.get("index") or 0
    if idx < len(jumps):
        return jumps[idx]
    return None


def _set_clipboard(text: str) -> bool:
    """Puts text on the Windows clipboard, ready to paste into the galaxy map."""
    import ctypes
    from ctypes import wintypes

    CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    data = (text + "\0").encode("utf-16-le")
    for _ in range(5):  # another app may have the clipboard open for a moment
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        return False
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        ptr = kernel32.GlobalLock(h)
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(h)
        return bool(user32.SetClipboardData(CF_UNICODETEXT, h))
    finally:
        user32.CloseClipboard()


def _neutron_arrived(system_name: str | None) -> None:
    """A jump just landed in system_name. Advance the route, copy the next
    waypoint, and (when armed) fire the auto-plot for the next leg."""
    with _lock:
        if _state is None:
            return
        jumps = _state.data.get("jumps") or []
        idx = _state.data.get("index") or 0
        if not _state.data.get("active") or idx >= len(jumps):
            return
        leg = jumps[idx]
        if str(leg.get("system") or "").lower() != str(system_name or "").lower():
            return  # jumped somewhere off-route; leave the route alone
        _state.data["index"] = idx + 1
        _state.data["autoplot"] = False
        _state.data["autoplot_state"] = ""
        _state.data["autoplot_msg"] = ""
        _state.data["seq"] += 1
        done = idx + 1 >= len(jumps)
        if done:
            _state.data["status"] = "ready"
            _state.data["message"] = "ARRIVED AT DESTINATION"
        else:
            _state.data["status"] = "waiting"
            _state.data["message"] = ""
        next_leg = jumps[idx + 1] if not done else None
        copy_on = _settings.copy
        armed = _settings.autoplot and not done
    if done:
        if _state is not None:
            _state.save()
        return
    if copy_on and next_leg:
        try:
            if _set_clipboard(str(next_leg.get("system") or "")):
                _chat_reply("NEUTRON ROUTE: COPIED " + str(next_leg.get("system") or "").upper())
        except Exception:
            pass
    if armed:
        with _lock:
            if _state is not None:
                _state.data["autoplot"] = True
        _neutron_autoplot_thread()
    if _state is not None:
        _state.save()


# Pre-flight guard failures from neutron_autoplot.plot_next_leg: the game
# simply was not ready (no destination, window not focused, or a blocked
# state), so this is not a real plot failure. The panel shows a yellow GUARD
# badge for these instead of a red FAILED one.
_GUARD_PREFIXES = ("no destination system", "game window not in foreground", "blocked:")


def _is_guard_block(message: str) -> bool:
    """True when plot_next_leg was stopped by a pre-flight guard."""
    return (message or "").lower().startswith(_GUARD_PREFIXES)


def _neutron_autoplot_thread() -> None:
    """Run the guarded auto-plot sequence on its own thread (it sleeps
    between keystrokes, so it must never run on the journal thread)."""
    if _state is None:
        return

    def run() -> None:
        with _lock:
            if _state is None:
                return
            route = {"jumps": list(_state.data.get("jumps") or []), "index": _state.data.get("index") or 0}
            settings = {
                "autoplot_delay_ms": int(_settings.autoplot_delay_ms),
                "route_btn_x": float(_settings.route_btn_x),
                "route_btn_y": float(_settings.route_btn_y),
            }
        try:
            ok, message = plot_next_leg(route, settings, log=log)
        except Exception as e:  # pragma: no cover - defensive
            ok, message = False, f"auto-plot error: {e!r}"
        with _lock:
            if _state is None:
                return
            _state.data["autoplot"] = False
            _state.data["autoplot_state"] = "sent" if ok else ("skipped" if _is_guard_block(message) else "failed")
            _state.data["autoplot_msg"] = message
            _state.data["seq"] += 1
        if ok:
            # Watchdog: the game must write a NavRoute journal entry within
            # ~6 s. The journal hook clears autoplot_state on success; if it
            # is still "sent" after the timeout the plot did not happen.
            for _ in range(24):
                time.sleep(0.25)
                with _lock:
                    if _state is None or _state.data.get("autoplot_state") != "sent":
                        break
            else:
                with _lock:
                    if _state is not None:
                        _state.data["autoplot_state"] = "failed"
                        _state.data["autoplot_msg"] = "auto-plot failed: no NavRoute within 6 s"
                        _state.data["seq"] += 1
                        _state.save()

    threading.Thread(target=run, name="NeutronRoute-Autoplot", daemon=True).start()


# ---------------------------------------------------------------------------
# Panel data
# ---------------------------------------------------------------------------


def _build_panel_data() -> PanelData:
    with _lock:
        return PanelData.from_state(
            _state.data if _state else {},
            enabled=_settings.enabled,
            show_idle=_settings.show_idle,
            min_ly=_settings.min_ly,
            autoplot_setting=_settings.autoplot,
            copy_setting=_settings.copy,
            game_route=_game_route_summary(),
            dismissed=_dismissed,
        )


def _toggle_panel() -> None:
    """Ctrl+Alt+J handler: force-show or force-hide the overlay panel.

    Runs on the hotkey thread (see :mod:`neutron_hotkey`). Reads the current
    ``_panel`` reference and delegates to :meth:`NeutronPanel.toggle`, which is
    serialised by the panel's own ``_vis_lock``. Deliberately does *not* hold
    ``_lock`` here: the panel heartbeat calls :func:`_build_panel_data` (which
    takes ``_lock``), so holding ``_lock`` across ``toggle()``'s heartbeat join
    would stall the journal thread for the join's duration.
    """
    panel = _panel
    if panel is None:
        return
    try:
        hidden = panel.toggle()
        log.info("NeutronRoute: panel %s via hotkey", "hidden" if hidden else "shown")
    except Exception:
        log.exception("NeutronRoute: panel toggle failed")


# ---------------------------------------------------------------------------
# EDMC plugin hooks
# ---------------------------------------------------------------------------


def plugin_start3(plugin_dir: str) -> str:
    """EDMC hook: plugin loaded. Wire everything up."""
    global _settings, _state, _panel, _overlay, _chat, _cmdr, _hotkeys

    _settings = _load_settings()
    _state = RouteState(str(_HERE / "neutron_route.json"))
    _state.load()

    # Bootstrap: current system from the newest journals, then NavRoute.json.
    current = _bootstrap_current_system()
    if current:
        _game_route["current"] = current
    nav = _read_nav_route()
    route = nav.get("Route") or []
    if isinstance(route, list) and route:
        with _lock:
            _set_game_route(route, from_startup=True)

    # Overlay + panel (the panel runs its own heartbeat; no second one here).
    try:
        _overlay = Overlay()
        _panel = NeutronPanel(
            _overlay,
            _build_panel_data,
            x=int(_settings.panel_x),
            y=int(_settings.panel_y),
            screen_height=_screen_height(),
        )
        _panel.start()
    except Exception:
        log.exception("NeutronRoute: overlay init failed")
        _panel = None

    # Global hotkeys: panel show/hide, plot confirm/dismiss, auto-plot on/off.
    # The combos come from hotkey.cfg (defaults Ctrl+Alt+{J,Y,N,U,I}). Each
    # hotkey is independent: a failure to register one (non-Windows, or the
    # combo is taken) must not stop the plugin or the other hotkeys.
    _hk_actions: dict[str, Callable[[], None]] = {
        "toggle": _toggle_panel,
        "yes": _cmd_yes,
        "no": _cmd_no,
        "autoplot_on": lambda: _set_autoplot(True),
        "autoplot_off": lambda: _set_autoplot(False),
    }
    try:
        _hk_map = read_hotkey_map(_HERE)
        for _action, _callback in _hk_actions.items():
            _hk_mods, _hk_vk = _hk_map[_action]
            _hk = register_hotkey(_callback, modifiers=_hk_mods, vk=_hk_vk)
            if _hk is None:
                log.info(
                    "NeutronRoute: %s hotkey unavailable (combo taken or non-Windows)",
                    format_hotkey(_hk_mods, _hk_vk),
                )
            else:
                _hotkeys[_action] = _hk
    except Exception:
        log.exception("NeutronRoute: hotkey registration failed")

    # Chat commands.
    _chat = ChatCommands(_HANDLERS)

    log.info(
        "NeutronRoute: started (current=%s, route_jumps=%d, autoplot=%s)",
        _game_route.get("current"),
        len(_game_route.get("route") or []),
        _settings.autoplot,
    )
    return ""


def plugin_stop() -> None:
    """EDMC hook: plugin unloading."""
    global _panel, _overlay, _chat, _hotkeys
    # Stop the hotkeys FIRST: each stop() joins its hotkey thread, so no
    # hotkey callback (_toggle_panel / _cmd_yes / _set_autoplot / …) can run
    # while we tear the panel down below.
    for _action, _hk in list(_hotkeys.items()):
        try:
            _hk.stop()
        except Exception:
            log.exception("NeutronRoute: %s hotkey stop failed", _action)
    _hotkeys.clear()
    if _panel is not None:
        try:
            _panel.stop()
        except Exception:
            log.exception("NeutronRoute: panel stop failed")
        _panel = None
    _overlay = None
    _chat = None
    log.info("NeutronRoute: stopped")


def plugin_prefs(parent, cmdr, is_beta):
    """EDMC hook: File > Settings > Plugins tab for NeutronRoute.

    Builds the settings frame with tk variables keyed by the full
    ``neutronroute_*`` config keys. :func:`prefs_changed` (the OK button)
    reads these variables and persists them — there is no Save button.
    """
    global _prefs_vars
    try:
        import tkinter as tk

        import myNotebook as nb
    except Exception:  # pragma: no cover - outside EDMC
        return None

    frame = nb.Frame(parent)
    s = _settings
    vars_: dict[str, Any] = {}
    row = 0

    def check(label: str, key: str, value: bool) -> None:
        nonlocal row
        var = tk.BooleanVar(value=value)
        nb.Checkbutton(frame, text=label, variable=var).grid(
            row=row, column=0, columnspan=2, padx=10, pady=2, sticky=tk.W
        )
        vars_[key] = var
        row += 1

    def entry(label: str, key: str, default: str) -> None:
        nonlocal row
        nb.Label(frame, text=label).grid(row=row, column=0, padx=10, pady=2, sticky=tk.W)
        var = tk.StringVar(value=str(default))
        nb.EntryMenu(frame, textvariable=var).grid(row=row, column=1, padx=10, pady=2, sticky=tk.EW)
        vars_[key] = var
        row += 1

    check("Panel enabled", KEY_ENABLED, s.enabled)
    check("Copy next waypoint to clipboard", KEY_COPY, s.copy)
    check("Auto-plot (SendInput, off by default)", KEY_AUTOLOT, s.autoplot)
    check("Auto-plot long routes (≥ min_ly)", KEY_AUTOASK, s.autoask)
    check("Show idle hint", KEY_SHOW_IDLE, s.show_idle)
    entry("Minimum route distance (ly)", KEY_MIN_LY, s.min_ly)
    entry("Supercharge (4 or 6)", KEY_SUPERCHARGE, s.supercharge)
    entry("Auto-plot delay (ms)", KEY_AUTOLOT_DELAY, s.autoplot_delay_ms)
    entry("Panel X (screen pixels)", KEY_PANEL_X, s.panel_x)
    entry("Panel Y (screen pixels)", KEY_PANEL_Y, s.panel_y)
    entry("Route button X (screen percent)", KEY_ROUTE_BTN_X, s.route_btn_x)
    entry("Route button Y (screen percent)", KEY_ROUTE_BTN_Y, s.route_btn_y)

    _prefs_vars = vars_
    return frame


def prefs_changed(cmdr, is_beta) -> None:
    """EDMC hook: settings saved (the OK button) — persist, reload, reposition.

    EDMC calls this when the settings dialog is dismissed. The tk variables
    built by :func:`plugin_prefs` are written into EDMC config here (bools
    become ``"1"``/``"0"`` so :func:`neutron_config._as_flag` reads them
    correctly), then settings are reloaded and the panel repositioned.
    """
    global _settings, _panel, _overlay, _prefs_vars
    if _prefs_vars:
        try:
            from config import config as edmc_config

            for key, var in _prefs_vars.items():
                value = var.get()
                if isinstance(value, bool):
                    value = "1" if value else "0"
                edmc_config.set(key, str(value))
        except Exception:
            log.exception("NeutronRoute: failed to persist prefs")
    _prefs_vars = {}
    _settings = _load_settings()
    if _panel is not None and _overlay is not None:
        try:
            # Carry the force-hidden state (Ctrl+Alt+J) across the recreation
            # so a settings change does not un-hide a panel the user hid.
            was_hidden = _panel.hidden
            _panel.stop()
            _panel = NeutronPanel(
                _overlay,
                _build_panel_data,
                x=int(_settings.panel_x),
                y=int(_settings.panel_y),
                hidden=was_hidden,
                screen_height=_screen_height(),
            )
            _panel.start()
        except Exception:
            log.exception("NeutronRoute: panel reposition failed")


def journal_entry(
    cmdr: str,
    is_beta: bool,
    system: str,
    station: str,
    entry: dict[str, Any],
    state: dict[str, Any],
) -> None:
    """EDMC hook: journal event."""
    global _cmdr
    _cmdr = cmdr or _cmdr
    try:
        with _lock:
            _handle_journal_entry(entry)
            # Chat commands: only SendText from the local CMDR (no "From").
            if _chat is not None and entry.get("event") == "SendText":
                _chat.handle_entry(entry)
    except Exception:
        log.exception("NeutronRoute: journal_entry failed")


def dashboard_entry(cmdr: str, is_beta: bool, entry: dict[str, Any]) -> None:
    """EDMC hook: Status.json dashboard feed — live fuel/cargo."""
    try:
        with _lock:
            _jump_range.note_status(entry)
    except Exception:
        log.exception("NeutronRoute: dashboard_entry failed")


def cmdr_changed(cmdr: str, is_beta: bool) -> None:
    """EDMC hook: the logged-in CMDR changed — reset all route state."""
    global _cmdr, _dismissed, _plotting, _autoask_done
    _cmdr = cmdr or ""
    with _lock:
        _dismissed = None
        _plotting = False
        _autoask_done = None
        if _state is not None:
            _state.clear()
            _state.save()
