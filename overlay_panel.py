"""Overlay panel for the NeutronRoute plugin, rendered via EDMCModernOverlay.

The panel is rendered as text + shape payloads on the ModernOverlay ``Overlay``
API. The visual language follows the standalone
mockup (``neutron_mockup/mockup_v2.html``): a 300 px dark-glass panel with an
orange border, an orange title with a status badge, a light-blue "next jump"
box, and a dot strip whose current marker is orange and whose destination
marker is cyan.

The ModernOverlay shim can only draw text, ``rect`` (fill + border) and
``circle``/``vect`` shapes, so the mockup's HTML-only flourishes (rounded
corners, web fonts, buttons, animations) are approximated with the closest
available primitives: solid dark fills, 1 px borders and coloured text.

Six display states:

* ``OFF``      - plugin disabled in settings
* ``IDLE``     - no route; optionally a hint line (hidden by default)
* ``PLOTTING`` - a Spansh request is in flight
* ``FAILED``   - the last plot attempt failed
* ``ASK``      - a game route exists; offer to plot a neutron route to it
* ``ACTIVE``   - a neutron route is plotted and being followed

ModernOverlay payloads expire after their TTL (default 4s), so the panel
republishes on a heartbeat (:meth:`NeutronPanel.start`). Teardown emits
``legacy_clear`` for every id it owns.

Testability: :meth:`NeutronPanel.build_payloads` is pure - it returns a
list of payload dicts without touching the overlay. :meth:`render` emits
them through the injected ``overlay`` object.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

# Layout constants (screen pixels). The mockup panel is 300 px, but the
# overlay's Eurocaps font renders at up to 12 pt (~16 px) where the mockup's
# web font was smaller, so the panel is widened to 400 px and long lines are
# word-wrapped (the overlay draws text as-is - no wrap, no clip - so the
# wrapping has to happen here). WRAP_W is the per-line pixel budget; it fits
# both the body rows (PANEL_W - 2*PAD = 384 px) and the auto-plot box text
# (which starts 18 px in for its status dot), leaving >= 8 px margins.
LINE_H = 22
PANEL_W = 400
WRAP_W = 356
PAD = 8
HEADER_H = 20
NEXT_BOX_H = 52
STRIP_H = 16
AUTO_BOX_H = 22
DOT_R = 4

# Colours (hex; ModernOverlay accepts hex or CSS names). Mockup scheme.
C_BG = "#0a0d12"  # dark glass fill
C_BORDER = "#a04e00"  # dim orange panel border
C_TITLE = "#ff7a00"  # orange title / plotting / current marker
C_TEXT = "#cfd6dd"  # body text
C_WHITE = "#ffffff"  # emphasised values
C_META = "#8a949e"  # secondary / idle
C_HINT = "#5c6670"  # faint hints
C_BLUE = "#8cc8ff"  # active badge / next-jump box
C_BLUE_DIM = "#bfe0ff"  # neutron-star line / mid strip dots
C_CYAN = "#00e5ff"  # destination marker
C_GREEN = "#4ade80"  # ok / confirm
C_YELLOW = "#ffd166"  # warn / skipped
C_RED = "#ff6b6b"  # error / no route

# Back-compat aliases used by older callers/tests.
C_OK = C_GREEN
C_WARN = C_YELLOW
C_ERR = C_RED
C_DIM = C_META
C_CUR = C_TITLE
C_DEST = C_CYAN

TTL = 5  # seconds each payload stays on screen
HEARTBEAT_S = 3.0  # republish interval (< TTL so the panel never blinks)

# Badge label + colour per state.
_BADGE = {
    "off": ("OFF", C_META),
    "idle": ("IDLE", C_META),
    "plotting": ("PLOTTING", C_TITLE),
    "failed": ("NO ROUTE", C_RED),
    "ask": ("IDLE", C_META),
    "active": ("ACTIVE", C_BLUE),
}


def fmt_ly(v: Any) -> str:
    """Format a ly value: >=100 -> 0dp, else 1dp."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "-"
    return f"{f:.0f}" if f >= 100 else f"{f:.1f}"


# Eurocaps (the overlay HUD font) is proportional with advances of ~3-14 px
# at 12 pt (~16 px). 8 px/char is a safe average for wrapping: the widest
# glyphs (M/W) are rare enough that a line only overruns by a few px, and the
# panel keeps >= 8 px of right margin. Deliberately font-independent so the
# pure payload builder never needs PIL / the TTF.
_WRAP_CHAR_PX = 8


def _wrap_text(text: str, wrap_w: int = WRAP_W) -> list[str]:
    """Word-wrap ``text`` to ``wrap_w`` pixels (Eurocaps advance estimate).

    Pure and deterministic: greedy word wrap using ``_WRAP_CHAR_PX`` per
    character, words longer than the budget are hard-split so no line can
    overflow. Returns at least one line (possibly ``[""]``).
    """
    budget = max(1, wrap_w // _WRAP_CHAR_PX)
    lines: list[str] = []
    for para in text.split("\n"):
        words = para.split(" ")
        cur = ""
        for word in words:
            # Hard-split any single word longer than the budget.
            while len(word) > budget:
                if cur:
                    lines.append(cur)
                    cur = ""
                lines.append(word[:budget])
                word = word[budget:]
            if not cur:
                cur = word
            elif len(cur) + 1 + len(word) <= budget:
                cur = f"{cur} {word}"
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return lines or [""]


class NeutronPanel:
    """Renders the neutron-route panel onto a ModernOverlay ``Overlay``.

    Parameters
    ----------
    overlay:
        An object with ``send_message``, ``send_shape`` and ``send_raw``
        (the EDMCModernOverlay ``Overlay`` shim). Injected for testing.
    get_data:
        Callable returning the current :class:`PanelData`. Called on every
        heartbeat so the panel tracks live state.
    screen_height:
        Primary screen height in pixels. When set (> 0) the panel is
        vertically centred every frame — the box height varies with state,
        so the centring is computed from the live ``box_h``. When ``None``
        the panel anchors at the configured ``y``.
    """

    def __init__(
        self,
        overlay: Any,
        get_data: Callable[[], PanelData],
        *,
        x: int = 24,
        y: int = 24,
        hidden: bool = False,
        screen_height: int | None = None,
    ) -> None:
        self._overlay = overlay
        self._get_data = get_data
        self._x = x
        self._y = y
        self._screen_height = screen_height
        self._ids: set[str] = set()  # ids we own, for teardown
        self._lock = threading.RLock()
        # Guards start()/stop()/toggle() so the hotkey thread and the EDMC
        # thread (prefs_changed / plugin_stop) cannot interleave thread swaps.
        # Distinct from _lock (which guards _ids) and always acquired first.
        self._vis_lock = threading.RLock()
        # Force-hidden via toggle() (Ctrl+Alt+J). Carried across panel
        # recreation in load.prefs_changed so a settings change does not
        # un-hide a panel the user deliberately hid.
        self._hidden = bool(hidden)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- public API -------------------------------------------------------

    def start(self) -> None:
        """Begin the heartbeat republish loop (idempotent).

        A no-op while the panel is force-hidden (see :meth:`toggle`), so a
        hidden panel never runs a heartbeat.
        """
        with self._vis_lock:
            if self._hidden:
                return
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._heartbeat, name="NeutronRoutePanel", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """Stop the heartbeat and clear every payload we own."""
        with self._vis_lock:
            self._stop.set()
            if self._thread:
                self._thread.join(timeout=2.0)
                self._thread = None
            self.clear()

    @property
    def hidden(self) -> bool:
        """True while the panel is force-hidden via :meth:`toggle`."""
        return self._hidden

    def toggle(self) -> bool:
        """Force-show or force-hide the panel; return the new hidden state.

        Called from the global-hotkey thread (Ctrl+Alt+J). Hiding stops the
        heartbeat and clears every payload we own so the panel vanishes; showing
        restarts the heartbeat so it repaints on the next tick. Guarded by
        ``_vis_lock`` so a hotkey press cannot interleave with ``prefs_changed``
        or ``plugin_stop`` swapping the heartbeat thread underneath us.
        """
        with self._vis_lock:
            self._hidden = not self._hidden
            if self._hidden:
                self.stop()
            else:
                self.start()
            return self._hidden

    def render(self) -> None:
        """Build and emit the current frame (one heartbeat tick).

        A no-op while the panel is force-hidden, so a frame that was already
        in flight when :meth:`toggle` hid the panel cannot repaint it. Reads
        ``_hidden`` without ``_vis_lock`` on purpose: the hotkey thread holds
        ``_vis_lock`` across ``toggle()``'s heartbeat join, so taking it here
        would deadlock the join.
        """
        if self._hidden:
            return
        data = self._get_data()
        payloads = self.build_payloads(data)
        self._emit(payloads)

    def clear(self) -> None:
        """Emit legacy_clear for every id we have published."""
        with self._lock:
            ids = sorted(self._ids)
            self._ids.clear()
        for pid in ids:
            try:
                self._overlay.send_raw({"id": pid, "ttl": 0})
            except Exception:
                pass

    # --- pure payload construction (testable) -----------------------------

    def _effective_y(self, box_h: int) -> int:
        """Top-left Y for a box of height ``box_h``.

        When a screen height was injected the box is vertically centred
        (clamped to >= 0 so it can never scroll off the top); otherwise the
        configured ``y`` anchor is used unchanged.
        """
        if self._screen_height and self._screen_height > 0:
            return max(0, (self._screen_height - box_h) // 2)
        return self._y

    def build_payloads(self, d: PanelData) -> list[dict[str, Any]]:
        """Return the list of overlay payloads for the current state.

        Pure: no overlay calls, no mutation. Each dict has a ``kind`` key
        (``text`` / ``rect`` / ``vect`` / ``circle``) plus the fields the
        emitter needs. The panel is laid out top-down inside a 300 px glass
        box: header (title + badge), body rows, then optional next-jump box,
        dot strip and auto-plot box. Vertically centred when a screen height
        was injected (see :meth:`_effective_y`), else anchored at ``y``.
        """
        x = self._x
        rows: list[dict[str, Any]] = []  # ordered content blocks
        badge_text, badge_color = _BADGE.get(d.state, ("IDLE", C_META))
        if d.state == "active" and d.guard_skipped:
            badge_text, badge_color = "GUARD", C_YELLOW  # mockup v2: auto-plot guard skipped

        if d.state == "off":
            rows.append({"kind": "text", "text": "Switched off in settings.", "color": C_META})
        elif d.state == "plotting":
            rows.append({"kind": "spin"})
            rows.append({"kind": "text", "text": "Querying Spansh route planner...", "color": C_TEXT})
            if d.destination:
                rows.append({"kind": "text", "text": f"to {d.destination}", "color": C_META})
            rows.append(
                {"kind": "text", "text": "Usually a few seconds. Long routes can take longer.", "color": C_HINT}
            )
        elif d.state == "failed":
            rows.append({"kind": "text", "text": d.message or "No neutron route found.", "color": C_TEXT})
            rows.append(
                {"kind": "text", "text": "Try: raise supercharge, or plot from a closer system.", "color": C_META}
            )
            rows.append({"kind": "text", "text": "Retry with !nr plot.", "color": C_HINT})
        elif d.state == "ask":
            gr = d.game_route
            dest = gr.get("destination")
            jumps = gr.get("jumps_remaining", 0)
            total_distance = gr.get("total_distance", 0.0)
            rows.append({"kind": "text", "text": f"Plot a neutron route to {dest}?", "color": C_TEXT})
            rows.append(
                {
                    "kind": "text",
                    "text": f"Game route: {fmt_ly(total_distance)} ly, {jumps} jump{'s' if jumps != 1 else ''}.",
                    "color": C_META,
                }
            )
            if d.min_ly > 0:
                # The route already cleared min_ly (see _can_ask), so this is
                # just an informational reminder of the threshold.
                rows.append({"kind": "text", "text": f"Neutron minimum: {fmt_ly(d.min_ly)} ly.", "color": C_META})
            jump_range = gr.get("jump_range")
            if jump_range:
                rows.append({"kind": "text", "text": f"Your jump range: {fmt_ly(jump_range)} ly.", "color": C_META})
            rows.append({"kind": "text", "text": "Confirm with !nr yes  -  dismiss with !nr no", "color": C_GREEN})
        elif d.state == "active":
            self._build_active(d, rows)
        else:  # idle
            if d.show_idle:
                rows.append({"kind": "text", "text": "Plot a route in game, then !nr plot.", "color": C_META})

        # --- layout pass ---------------------------------------------------
        payloads: list[dict[str, Any]] = []
        if not rows and d.state == "idle":
            return payloads  # idle hidden

        content_h = sum(_row_height(r) for r in rows)
        box_h = PAD + HEADER_H + content_h + PAD
        y = self._effective_y(box_h)

        # Background glass box.
        payloads.append(
            {
                "kind": "rect",
                "id": "nr_box",
                "x": x,
                "y": y,
                "w": PANEL_W,
                "h": box_h,
                "fill": C_BG,
                "color": C_BORDER,
            }
        )
        # Header: title left, badge right. The badge x is right-anchored
        # with a 9 px/char estimate (Eurocaps averages ~8.5 px/char at
        # 12 pt), so even the widest badge keeps a margin inside the box.
        payloads.append(
            {"kind": "text", "id": "nr_title", "text": "NEUTRON ROUTE", "color": C_TITLE, "x": x + PAD, "y": y + PAD}
        )
        payloads.append(
            {
                "kind": "text",
                "id": "nr_badge",
                "text": badge_text,
                "color": badge_color,
                "x": x + PANEL_W - PAD - 9 * len(badge_text),
                "y": y + PAD,
            }
        )

        cy = y + PAD + HEADER_H
        for i, r in enumerate(rows):
            rk = r["kind"]
            if rk == "text":
                # Word-wrap so no line can overflow the glass box (the
                # overlay draws text as-is); each wrapped line is its own
                # payload, stacked LINE_H apart.
                lines = _wrap_text(r["text"])
                for k, line in enumerate(lines):
                    payloads.append(
                        {
                            "kind": "text",
                            "id": f"nr_line_{i}_{k}",
                            "text": line,
                            "color": r["color"],
                            "x": x + PAD,
                            "y": cy + k * LINE_H,
                        }
                    )
                cy += LINE_H * len(lines)
            elif rk == "spin":
                for s in range(3):
                    payloads.append(
                        {
                            "kind": "circle",
                            "id": f"nr_spin_{s}",
                            "x": x + PAD + s * 12,
                            "y": cy + 6,
                            "radius": 3,
                            "color": C_TITLE,
                        }
                    )
                cy += 16
            elif rk == "nextbox":
                payloads.append(
                    {
                        "kind": "rect",
                        "id": "nr_nextbox",
                        "x": x + PAD,
                        "y": cy,
                        "w": PANEL_W - 2 * PAD,
                        "h": NEXT_BOX_H,
                        "fill": C_BG,
                        "color": C_BLUE,
                    }
                )
                payloads.append(
                    {
                        "kind": "text",
                        "id": "nr_nextlabel",
                        "text": r["label"],
                        "color": C_BLUE,
                        "x": x + PAD + 6,
                        "y": cy + 5,
                    }
                )
                payloads.append(
                    {
                        "kind": "text",
                        "id": "nr_nextsys",
                        "text": r["system"],
                        "color": C_WHITE,
                        "x": x + PAD + 6,
                        "y": cy + 20,
                    }
                )
                payloads.append(
                    {
                        "kind": "text",
                        "id": "nr_nextdist",
                        "text": r["dist"],
                        "color": C_BLUE,
                        "x": x + PANEL_W - PAD - 60,
                        "y": cy + 20,
                    }
                )
                if r.get("neutron"):
                    payloads.append(
                        {
                            "kind": "text",
                            "id": "nr_neutron",
                            "text": r["neutron"],
                            "color": C_BLUE_DIM,
                            "x": x + PAD + 6,
                            "y": cy + 36,
                        }
                    )
                cy += NEXT_BOX_H
            elif rk == "strip":
                self._add_strip(payloads, x + PAD, cy, r["jumps"], r["index"])
                cy += STRIP_H
            elif rk == "autobox":
                # The box grows with its (wrapped) message so long guard /
                # failure reasons stay inside the border; the status dot
                # stays vertically centred.
                lines = _wrap_text(r["text"])
                box_h = max(AUTO_BOX_H, len(lines) * LINE_H)
                payloads.append(
                    {
                        "kind": "rect",
                        "id": "nr_autobox",
                        "x": x + PAD,
                        "y": cy,
                        "w": PANEL_W - 2 * PAD,
                        "h": box_h,
                        "fill": C_BG,
                        "color": r["color"],
                    }
                )
                payloads.append(
                    {
                        "kind": "circle",
                        "id": "nr_adot",
                        "x": x + PAD + 7,
                        "y": cy + box_h // 2,
                        "radius": 3,
                        "color": r["color"],
                    }
                )
                for k, line in enumerate(lines):
                    payloads.append(
                        {
                            "kind": "text",
                            "id": f"nr_autotext_{k}",
                            "text": line,
                            "color": r["color"],
                            "x": x + PAD + 16,
                            "y": cy + 5 + k * LINE_H,
                        }
                    )
                cy += box_h
        return payloads

    def _add_strip(
        self, payloads: list[dict[str, Any]], sx: int, sy: int, jumps: list[dict[str, Any]], idx: int
    ) -> None:
        """Dot strip: connecting line + mid dots + orange current + cyan dest."""
        n = len(jumps)
        if n == 0:
            return
        y = sy + STRIP_H // 2
        step = (PANEL_W - 2 * PAD) / n
        points = [{"x": int(sx + i * step), "y": y} for i in range(n + 1)]
        payloads.append({"kind": "vect", "id": "nr_strip", "color": C_BLUE_DIM, "vector": points})
        for i in range(1, n):
            payloads.append(
                {
                    "kind": "circle",
                    "id": f"nr_mid_{i}",
                    "x": int(sx + i * step),
                    "y": y,
                    "radius": 2,
                    "color": C_BLUE_DIM,
                }
            )
        cur_i = max(0, min(idx, n))
        payloads.append(
            {"kind": "circle", "id": "nr_cur", "x": int(sx + cur_i * step), "y": y, "radius": DOT_R, "color": C_TITLE}
        )
        payloads.append(
            {"kind": "circle", "id": "nr_dest", "x": int(sx + n * step), "y": y, "radius": DOT_R + 1, "color": C_CYAN}
        )

    def _build_active(self, d: PanelData, rows: list[dict[str, Any]]) -> None:
        jumps = d.jumps
        idx = d.index
        leg = jumps[idx] if 0 <= idx < len(jumps) else None
        if leg:
            rows.append(
                {
                    "kind": "nextbox",
                    "label": f"NEXT JUMP  ·  {idx + 1} / {len(jumps)}",
                    "system": leg.get("system", "-"),
                    "dist": f"{fmt_ly(leg.get('distance_jumped'))} ly",
                    "neutron": f"Neutron star: {leg['system']}" if leg.get("neutron_star") else "",
                }
            )
        if jumps:
            rows.append({"kind": "strip", "jumps": jumps, "index": idx})
        if d.autoplot:
            if d.autoplot_state == "sent":
                rows.append({"kind": "autobox", "text": "AUTO-PLOT SENT — waiting for arrival", "color": C_YELLOW})
            elif d.autoplot_state == "failed":
                rows.append(
                    {"kind": "autobox", "text": f"AUTO-PLOT FAILED: {d.autoplot_msg or 'unknown'}", "color": C_RED}
                )
            elif d.autoplot_state == "skipped":
                rows.append(
                    {"kind": "autobox", "text": f"AUTO-PLOT SKIPPED — {d.autoplot_msg or 'guard'}", "color": C_YELLOW}
                )
            else:
                rows.append({"kind": "autobox", "text": "AUTO-PLOT ON — waiting for arrival", "color": C_GREEN})
        elif d.autoplot_setting:
            rows.append(
                {"kind": "text", "text": "Auto-plot is ON - it takes over once a route is active.", "color": C_META}
            )
        if d.copy_setting:
            rows.append({"kind": "text", "text": "Next waypoint copied to clipboard", "color": C_META})
        rows.append({"kind": "text", "text": "Cancel with !nr cancel", "color": C_HINT})

    # --- emission ----------------------------------------------------------

    def _emit(self, payloads: list[dict[str, Any]]) -> None:
        with self._lock:
            self._ids.update(p["id"] for p in payloads)
        for p in payloads:
            try:
                kind = p["kind"]
                if kind == "text":
                    self._overlay.send_message(p["id"], p["text"], p["color"], p["x"], p["y"], ttl=TTL)
                elif kind == "circle":
                    self._overlay.send_shape(
                        p["id"], "circle", color=p["color"], x=p["x"], y=p["y"], radius=p["radius"], ttl=TTL
                    )
                elif kind == "rect":
                    self._overlay.send_shape(
                        p["id"],
                        "rect",
                        color=p["color"],
                        fill=p["fill"],
                        x=p["x"],
                        y=p["y"],
                        w=p["w"],
                        h=p["h"],
                        ttl=TTL,
                        thickness=1,
                    )
                elif kind == "vect":
                    self._overlay.send_raw(
                        {
                            "type": "shape",
                            "shape": "vect",
                            "id": p["id"],
                            "color": p["color"],
                            "vector": p["vector"],
                            "ttl": TTL,
                        }
                    )
            except Exception:
                # An unavailable overlay must never crash the plugin.
                pass

    def _heartbeat(self) -> None:
        while not self._stop.is_set():
            try:
                self.render()
            except Exception:
                pass
            self._stop.wait(HEARTBEAT_S)


class PanelData:
    """Snapshot of everything the panel needs to render one frame.

    Built by load.py from the route state, settings and game-route summary.
    """

    def __init__(self) -> None:
        self.state: str = "idle"  # off/idle/plotting/failed/ask/active
        self.enabled: bool = True
        self.show_idle: bool = False
        self.destination: str = ""
        self.message: str = ""
        self.jumps: list[dict[str, Any]] = []
        self.index: int = 0
        self.total_distance: float = 0.0
        self.via: list[str] = []
        self.autoplot: bool = False
        self.autoplot_state: str = ""
        self.autoplot_msg: str = ""
        self.guard_skipped: bool = False
        self.autoplot_setting: bool = False
        self.copy_setting: bool = False
        self.min_ly: float = 0.0
        self.game_route: dict[str, Any] = {}

    @classmethod
    def from_state(
        cls,
        route: dict[str, Any],
        *,
        enabled: bool,
        show_idle: bool,
        min_ly: float,
        autoplot_setting: bool,
        copy_setting: bool,
        game_route: dict[str, Any],
        dismissed: str | None,
    ) -> PanelData:
        """Derive the display state from the route dict + settings.

        Implements the display-state decision tree including the ask-first
        ``_can_ask`` logic.
        """
        d = cls()
        d.enabled = enabled
        d.show_idle = show_idle
        d.min_ly = min_ly
        d.autoplot_setting = autoplot_setting
        d.copy_setting = copy_setting
        d.game_route = game_route or {}
        d.destination = route.get("destination") or ""
        d.message = route.get("message") or ""
        d.jumps = route.get("jumps") or []
        d.index = route.get("index") or 0
        d.total_distance = route.get("total_distance") or 0.0
        d.via = route.get("via") or []
        d.autoplot = bool(route.get("autoplot"))
        d.autoplot_state = route.get("autoplot_state") or ""
        d.autoplot_msg = route.get("autoplot_msg") or ""
        d.guard_skipped = bool(d.autoplot) and d.autoplot_state == "skipped"

        status = route.get("status") or ""
        active = bool(route.get("active"))

        if not enabled:
            d.state = "off"
        elif status == "plotting":
            d.state = "plotting"
        elif status == "failed":
            d.state = "failed"
        elif active:
            d.state = "active"
        elif cls._can_ask(d, dismissed):
            d.state = "ask"
        else:
            d.state = "idle"
        return d

    @staticmethod
    def _can_ask(d: PanelData, dismissed: str | None) -> bool:
        """Pure check: should the ask prompt show?

        Gated to *plotable* routes so the prompt never offers something the
        plot worker would reject. Mirrors the guards in ``load._cmd_plot`` /
        ``_neutron_plot_worker``: the route must clear the min-ly threshold
        (else ``TOO SHORT``) and the ship must have a live jump range (else
        ``NO JUMP RANGE``). Jump range is only non-zero while the dashboard
        feed reports trusted ship fuel, so this also keeps the prompt away
        when you are on foot / in an SRV with no range to plot with.
        """
        if not d.enabled or d.game_route.get("destination") is None:
            return False
        gr = d.game_route
        if gr.get("destination") == gr.get("current"):
            return False  # already there
        if not (gr.get("jumps_remaining", 0) > 0):
            return False  # nothing left to fly
        if d.min_ly > 0 and gr.get("total_distance", 0.0) < d.min_ly:
            return False  # would be rejected: TOO SHORT
        jump_range = gr.get("jump_range")
        if jump_range is None or jump_range <= 0:
            return False  # would be rejected: NO JUMP RANGE
        # User said "not now" for this destination.
        return not (dismissed is not None and dismissed == gr.get("destination"))


def _row_height(r: dict[str, Any]) -> int:
    rk = r["kind"]
    if rk == "spin":
        return 16
    if rk == "nextbox":
        return NEXT_BOX_H
    if rk == "strip":
        return STRIP_H
    if rk == "autobox":
        return max(AUTO_BOX_H, len(_wrap_text(r["text"])) * LINE_H)
    return LINE_H * len(_wrap_text(r["text"]))
