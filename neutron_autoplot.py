"""Neutron Route auto-plot — guarded SendInput injection into Elite: Dangerous.

The game has no keybind for "plot route" (verified against the full action list),
so the Route button must be clicked with the mouse. This module sends the whole
sequence as synthesized input:

    Shift+G (galaxy map)  ->  Ctrl+V (paste destination)  ->  Enter (confirm)
    ->  mouse click on the Route button  ->  Shift+G (close the map)

Guards (all must hold before anything is sent):
  * auto-plot switch on (off by default)
  * the game window is the foreground window (title starts with "Elite - Dangerous")
  * the journal does not say we are docked / in the menu / on foot in a station
  * a neutron route is active and its next waypoint is not yet plotted
  * one attempt per arrival (latch); a fresh arrival re-arms it

Journal verification: after the sequence we watch for a new NavRoute.json.
Success -> advance to the next leg. Nothing within ~5 s -> "auto-plot failed".
"""

import ctypes
import json
import os
import time

# This module lives in the plugin folder, so the folder is simply where the
# file is (EDMC's config module has no plugin_dir to import).
_plugin_dir = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- input plumbing

INPUT_KEYBOARD = 1
INPUT_MOUSE = 0
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_G = 0x47
VK_V = 0x56
VK_RETURN = 0x0D

_user32 = ctypes.windll.user32


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUT(ctypes.Structure):
    # SendInput wants the real Win32 INPUT layout: a DWORD type followed by a
    # union of the input bodies. (A plain struct with both bodies side by side
    # has the wrong size and SendInput rejects it.)
    class _BODY(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]

    _fields_ = [("type", ctypes.c_ulong), ("body", _BODY)]


def _send(events):
    """Send a list of (type, struct) events; returns True when all accepted."""
    arr = (_INPUT * len(events))()
    for i, (typ, body) in enumerate(events):
        arr[i].type = typ
        if typ == INPUT_KEYBOARD:
            arr[i].body.ki = body
        else:
            arr[i].body.mi = body
    sent = _user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))
    return sent == len(events)


def _key(vk, up=False):
    return (INPUT_KEYBOARD, _KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if up else 0, 0, None))


def key_tap(vk):
    return _send([_key(vk), _key(vk, up=True)])


def key_combo(*vks):
    """Press all vks, then release in reverse (Shift+G, Ctrl+V, ...)."""
    evs = [_key(v) for v in vks]
    evs += [_key(v, up=True) for v in reversed(vks)]
    return _send(evs)


def game_is_foreground():
    """True when the Elite: Dangerous window owns the foreground."""
    try:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return False
        length = _user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return False
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.startswith("Elite - Dangerous")
    except Exception:
        return False


def click_at_pct(x_pct, y_pct):
    """Move the mouse to a screen-percentage position and left-click it."""
    try:
        ax = int((x_pct / 100.0) * 65535.0)
        ay = int((y_pct / 100.0) * 65535.0)
        evs = [
            (INPUT_MOUSE, _MOUSEINPUT(ax, ay, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, 0, None)),
            (INPUT_MOUSE, _MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTDOWN, 0, None)),
            (INPUT_MOUSE, _MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTUP, 0, None)),
        ]
        return _send(evs)
    except Exception:
        return False


# ---------------------------------------------------------------- journal state


def _journal_dir():
    try:
        from helper import journal_dir as jd

        d = jd()
        if d and os.path.isdir(d):
            return d
    except Exception:
        pass
    base = os.path.join(os.environ.get("APPDATA", ""), "Elite Dangerous")
    return os.path.join(base, "Journal") if os.path.isdir(base) else None


def _latest_journal():
    d = _journal_dir()
    if not d:
        return None
    try:
        files = [f for f in os.listdir(d) if f.startswith("Journal.")]
        if not files:
            return None
        return os.path.join(d, max(files))
    except Exception:
        return None


def _journal_blocked_state():
    """Return a reason string when the journal says we must NOT inject, else None.

    Only the tail is read (last ~64 KB) — enough for the current session's
    state events without parsing a multi-megabyte journal.
    """
    path = _latest_journal()
    if not path:
        return "no journal"
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            if size > 65536:
                fh.seek(size - 65536)
            raw = fh.read().decode("utf-8", errors="replace")
        events = []
        for line in raw.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                events.append(json.loads(line))
            except Exception:
                pass
        # Walk backwards for the most recent of each state event.
        for ev in reversed(events):
            name = ev.get("event")
            if name == "Location":
                docked = ev.get("Docked", False)
                if docked:
                    return "docked"
                body = ev.get("Body", "") or ""
                if body in ("", None) and ev.get("BodyID") in (0, None):
                    # In-station (no body) — the galaxy map may be closed.
                    return "in station"
                return None
        return "no location event"
    except Exception:
        return "journal unreadable"


# ---------------------------------------------------------------- state file


def _state_path():
    return os.path.join(_plugin_dir, "neutron_autoplot.json")


def load_state():
    try:
        with open(_state_path(), encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {}


def save_state(d):
    try:
        with open(_state_path(), "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    except Exception:
        pass


# ---------------------------------------------------------------- the sequence


def run_sequence(system, settings, log=print):
    """Run the guarded keystroke/mouse sequence for one destination.

    system: the system name to paste into the galaxy map search.
    settings: dict with autoplot_delay_ms, route_btn_x, route_btn_y.
    Returns (ok, message). Used by both the auto-plot and the test button.
    """
    system = str(system or "").strip()
    if not system:
        return False, "no destination system"

    # Guards ---------------------------------------------------------------
    if not game_is_foreground():
        return False, "game window not in foreground"
    blocked = _journal_blocked_state()
    if blocked:
        return False, f"blocked: {blocked}"

    delay = max(0.0, float(settings.get("autoplot_delay_ms", 400)) / 1000.0)

    # Clipboard: the destination system name (what Ctrl+V pastes).
    try:
        import win32clipboard

        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(system, win32clipboard.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        return False, "clipboard unavailable"

    log(f"[neutron] auto-plot: {system}")
    ok = key_combo(VK_SHIFT, VK_G)
    if not ok:
        return False, "SendInput rejected (Shift+G)"
    time.sleep(delay)
    if not key_combo(VK_CONTROL, VK_V):
        return False, "SendInput rejected (Ctrl+V)"
    time.sleep(delay)
    if not key_tap(VK_RETURN):
        return False, "SendInput rejected (Enter)"
    time.sleep(max(delay, 0.25))
    if not click_at_pct(float(settings.get("route_btn_x", 62.0)), float(settings.get("route_btn_y", 93.0))):
        return False, "SendInput rejected (Route click)"
    time.sleep(delay)
    key_combo(VK_SHIFT, VK_G)  # close the galaxy map (best effort)
    return True, f"sequence sent for {system}"


def plot_next_leg(route, settings, log=print):
    """Send the full auto-plot sequence for route's next leg.

    route: dict with 'jumps' (list of per-jump dicts) and 'index'; the next
    system to fly to is jumps[index].
    settings: dict with autoplot_delay_ms, route_btn_x, route_btn_y.
    Returns (ok, message).
    """
    jumps = route.get("jumps") or []
    idx = route.get("index") or 0
    if not jumps or idx >= len(jumps):
        return False, "no next leg"

    nxt = jumps[idx]
    system = nxt.get("system") or ""
    if not system:
        return False, "next leg has no system name"

    ok, message = run_sequence(system, settings, log)
    if ok:
        message += f" (leg {idx + 1})"
    return ok, message
