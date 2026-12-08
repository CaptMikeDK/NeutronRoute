"""Global hotkey support for the NeutronRoute plugin (Windows only).

Registers system-wide hotkeys (panel show/hide, plot yes/no, auto-plot on/off)
through the Win32 ``RegisterHotKey`` API via :mod:`ctypes` — no third-party
dependencies, no visible window, no polling. Each hotkey is a :class:`GlobalHotkey`
whose dedicated daemon thread owns a *message-only* window and pumps the Win32
message loop; when the hotkey fires Windows posts ``WM_HOTKEY`` to that window
and the loop invokes the registered callback.

Because the hotkey is registered system-wide it works even while Elite
Dangerous (or any other application) holds the keyboard focus — which is the
whole point for an in-game overlay panel.

Design notes
------------
* :func:`register_hotkey` is the only place that touches Win32. On non-Windows
  platforms, or when the combination is already taken by another application,
  it returns ``None`` and the caller keeps working without a hotkey.
* The callback runs on the hotkey thread, so callers must keep it thread-safe
  (NeutronRoute's toggle reads the panel reference and delegates to the panel's
  own ``_vis_lock`` — it deliberately does *not* take ``load._lock``).
* Everything is defensive: a failure to register must never stop the plugin.
* The key combinations are configurable: :func:`read_hotkey_map` reads an
  optional ``hotkey.cfg`` (``hotkey = …`` / ``hotkey_yes = …`` / … lines) from
  the plugin dir and falls back to the per-action default when a line is
  missing or unparseable. :func:`read_hotkey_config` is the single-combo
  convenience view of the same file.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from collections.abc import Callable
from ctypes import wintypes as wt
from pathlib import Path
from typing import Any

log = logging.getLogger("NeutronRoute")

#: True when running on Windows and the Win32 DLLs are reachable.
try:
    _user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    _kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    IS_WINDOWS = True
except Exception:  # pragma: no cover - non-Windows / exotic embedders
    _user32 = None  # type: ignore[assignment]
    _kernel32 = None  # type: ignore[assignment]
    IS_WINDOWS = False

# --- Win32 constants --------------------------------------------------------
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
WS_POPUP = 0x80000000
HWND_MESSAGE = -3  # message-only window parent (never shown, no taskbar entry)
ERROR_CLASS_ALREADY_EXISTS = 1410

# A stable id for our single hotkey (arbitrary, non-zero) and the window class.
HOTKEY_ID = 0x4E52  # "NR"
_CLASS_NAME = "NeutronRouteHotkeyWindow"

# Default binding: Ctrl+Alt+J. VK 'J' == 0x4A.
DEFAULT_MODIFIERS = MOD_CONTROL | MOD_ALT
DEFAULT_VK = 0x4A

# --- human-readable hotkey spec ("Ctrl+Alt+J") ------------------------------
# Modifier name -> Win32 flag. Lookup is case-insensitive.
MODIFIER_MAP: dict[str, int] = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
    "super": MOD_WIN,
}

# Named non-modifier keys -> virtual-key code. Single letters (A-Z), digits
# (0-9) and function keys (F1-F24) are handled without a table (see
# ``_key_to_vk``). Lookup is case-insensitive.
_NAMED_VK: dict[str, int] = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
}

# The optional config file the user can edit to rebind the hotkeys. It lives
# next to load.py (the plugin dir) and holds one ``<key> = <spec>`` line per
# action (see :data:`HOTKEY_ACTIONS`).
HOTKEY_CFG_FILENAME = "hotkey.cfg"
HOTKEY_CFG_KEY = "hotkey"

# The hotkeys NeutronRoute registers: action name -> (cfg key, default
# modifiers, default vk). Every action can be rebound in ``hotkey.cfg``; a
# missing / unparseable line falls back to that action's default. The defaults
# are Ctrl+Alt+{J,Y,N,U,I}: toggle the panel, confirm/dismiss the plot prompt,
# and switch auto-plot on/off. VKs: J=0x4A, Y=0x59, N=0x4E, U=0x55, I=0x49.
HOTKEY_ACTIONS: dict[str, tuple[str, int, int]] = {
    "toggle": ("hotkey", DEFAULT_MODIFIERS, 0x4A),
    "yes": ("hotkey_yes", DEFAULT_MODIFIERS, 0x59),
    "no": ("hotkey_no", DEFAULT_MODIFIERS, 0x4E),
    "autoplot_on": ("hotkey_autoplot_on", DEFAULT_MODIFIERS, 0x55),
    "autoplot_off": ("hotkey_autoplot_off", DEFAULT_MODIFIERS, 0x49),
}

if IS_WINDOWS:  # pragma: no cover - prototypes only exist on Windows
    _WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM)

    class _WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", ctypes.c_uint),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wt.HINSTANCE),
            ("hIcon", wt.HICON),
            # HCURSOR is a handle typedef (void*), so wt.HANDLE is
            # layout-identical. Use it instead of wt.HCURSOR: that attribute
            # does not exist in ctypes.wintypes on every supported Python
            # (EDMC bundles 3.13, which lacks it — referencing it made the
            # whole plugin fail to import there).
            ("hCursor", wt.HANDLE),
            ("hbrBackground", wt.HBRUSH),
            ("lpszMenuName", wt.LPCWSTR),
            ("lpszClassName", wt.LPCWSTR),
        ]

    # Explicit prototypes so Python str args are marshalled as wide strings and
    # return values are not truncated.
    _user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
    _user32.RegisterClassExW.restype = wt.ATOM
    _user32.CreateWindowExW.argtypes = [
        wt.DWORD,
        wt.LPCWSTR,
        wt.LPCWSTR,
        wt.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wt.HWND,
        wt.HMENU,
        wt.HINSTANCE,
        wt.LPARAM,
    ]
    _user32.CreateWindowExW.restype = wt.HWND
    _user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
    _user32.RegisterHotKey.restype = wt.BOOL
    _user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
    _user32.UnregisterHotKey.restype = wt.BOOL
    _user32.DestroyWindow.argtypes = [wt.HWND]
    _user32.DestroyWindow.restype = wt.BOOL
    _user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
    _user32.PeekMessageW.restype = wt.BOOL
    _user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    _user32.GetMessageW.restype = ctypes.c_int
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    _user32.TranslateMessage.restype = wt.BOOL
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    _user32.DispatchMessageW.restype = ctypes.c_ssize_t
    _user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
    _user32.PostThreadMessageW.restype = wt.BOOL
    _user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    _user32.DefWindowProcW.restype = ctypes.c_ssize_t
    _kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wt.HINSTANCE
    _kernel32.GetCurrentThreadId.argtypes = []
    _kernel32.GetCurrentThreadId.restype = wt.DWORD
    _kernel32.GetLastError.argtypes = []
    _kernel32.GetLastError.restype = wt.DWORD


class GlobalHotkey:
    """A single system-wide hotkey that invokes ``callback`` when pressed.

    Parameters
    ----------
    callback:
        Called (on the hotkey thread) every time the hotkey fires. Must be
        thread-safe.
    modifiers:
        Win32 modifier flags (``MOD_CONTROL | MOD_ALT`` etc.).
    vk:
        The virtual-key code of the non-modifier key (e.g. ``0x4A`` for ``J``).

    The instance keeps the Win32 window-procedure callback and the message
    loop thread alive for as long as it is registered.
    """

    def __init__(
        self,
        callback: Callable[[], None],
        *,
        modifiers: int = DEFAULT_MODIFIERS,
        vk: int = DEFAULT_VK,
    ) -> None:
        self._callback = callback
        self._modifiers = modifiers
        self._vk = vk
        self._thread: threading.Thread | None = None
        self._hwnd: Any = None
        self._tid: int | None = None
        self._registered = False
        # Keep a strong reference to the WNDPROC so ctypes does not collect it
        # while Windows still holds the function pointer.
        self._wndproc: Any = None
        self._ready = threading.Event()

    # -- public API ---------------------------------------------------------

    @property
    def registered(self) -> bool:
        """True while the hotkey is successfully registered."""
        return self._registered

    def start(self) -> bool:
        """Register the hotkey and start the message loop. Idempotent.

        Returns True when the hotkey is active. Never raises: on failure the
        plugin simply runs without the hotkey.
        """
        if self._registered:
            return True
        if not IS_WINDOWS:  # pragma: no cover - exercised via monkeypatch
            log.debug("NeutronRoute: hotkey unavailable (not Windows)")
            return False
        try:
            return self._start()
        except Exception:
            log.exception("NeutronRoute: hotkey registration failed")
            self._registered = False
            return False

    def stop(self) -> None:
        """Unregister the hotkey and stop the message loop. Idempotent."""
        if self._thread is None and not self._registered:
            return
        self._registered = False
        if IS_WINDOWS and self._hwnd is not None:
            try:
                _user32.UnregisterHotKey(self._hwnd, HOTKEY_ID)
                _user32.DestroyWindow(self._hwnd)
            except Exception:
                pass
        # Wake the message loop with WM_QUIT and reap the thread.
        if self._tid is not None:
            try:
                _user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self._hwnd = None
        self._tid = None
        self._wndproc = None

    # -- internals (Windows) ------------------------------------------------

    def _start(self) -> bool:  # pragma: no cover - requires real Win32
        hinst = _kernel32.GetModuleHandleW(None)

        def wnd_proc(hwnd, msg, wparam, lparam):
            if msg == WM_HOTKEY and (wparam & 0xFFFF) == HOTKEY_ID:
                try:
                    self._callback()
                except Exception:
                    log.exception("NeutronRoute: hotkey callback failed")
            return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc = _WNDPROC(wnd_proc)

        wc = _WNDCLASSW()
        wc.style = 0
        wc.lpfnWndProc = self._wndproc
        wc.cbClsExtra = 0
        wc.cbWndExtra = 0
        wc.hInstance = hinst
        wc.hIcon = None
        wc.hCursor = None
        wc.hbrBackground = None
        wc.lpszMenuName = None
        wc.lpszClassName = _CLASS_NAME
        if not _user32.RegisterClassExW(ctypes.byref(wc)):
            # ERROR_CLASS_ALREADY_EXISTS (1410) is fine on a re-start.
            err = _kernel32.GetLastError()
            if err != ERROR_CLASS_ALREADY_EXISTS:
                log.warning("NeutronRoute: RegisterClassExW failed (err=%s)", err)
                return False

        self._hwnd = _user32.CreateWindowExW(
            0,
            _CLASS_NAME,
            "",
            WS_POPUP,
            0,
            0,
            0,
            0,
            HWND_MESSAGE,
            None,
            hinst,
            None,
        )
        if not self._hwnd:
            log.warning("NeutronRoute: CreateWindowExW failed (err=%s)", _kernel32.GetLastError())
            return False

        if not _user32.RegisterHotKey(self._hwnd, HOTKEY_ID, self._modifiers, self._vk):
            log.warning(
                "NeutronRoute: RegisterHotKey failed (err=%s) - is %s already in use?",
                _kernel32.GetLastError(),
                format_hotkey(self._modifiers, self._vk),
            )
            # Don't leak the message-only window we just created.
            try:
                _user32.DestroyWindow(self._hwnd)
            except Exception:
                pass
            self._hwnd = None
            return False

        self._ready.clear()
        self._thread = threading.Thread(target=self._message_loop, name="NeutronRouteHotkey", daemon=True)
        self._thread.start()
        # Wait until the thread has created its message queue so a later stop()
        # can always deliver WM_QUIT.
        self._ready.wait(timeout=2.0)
        self._registered = True
        log.info(
            "NeutronRoute: hotkey registered (%s)",
            format_hotkey(self._modifiers, self._vk),
        )
        return True

    def _message_loop(self) -> None:  # pragma: no cover - requires real Win32
        self._tid = _kernel32.GetCurrentThreadId()
        msg = wt.MSG()
        # PeekMessage creates the thread's message queue; signal readiness.
        _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)
        self._ready.set()
        while True:
            ret = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:  # WM_QUIT or error
                break
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))


# --- hotkey spec parsing / config file --------------------------------------


def _key_to_vk(token: str) -> int | None:
    """Map a single key token to its Win32 virtual-key code, or ``None``.

    Understands function keys (``F1``-``F24``), the named keys in
    :data:`_NAMED_VK`, and single letters (``A``-``Z``) / digits (``0``-``9``).
    Matching is case-insensitive.
    """
    t = token.strip().lower()
    if not t:
        return None
    if t.startswith("f") and t[1:].isdigit():
        n = int(t[1:])
        if 1 <= n <= 24:
            return 0x70 + n - 1  # VK_F1 == 0x70
    if t in _NAMED_VK:
        return _NAMED_VK[t]
    if len(t) == 1 and (("a" <= t <= "z") or ("0" <= t <= "9")):
        return ord(t.upper())
    return None


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    """Parse a human-readable hotkey spec into ``(modifiers, vk)``.

    The spec is one or more ``+``-separated tokens: any number of modifiers
    (``ctrl``/``alt``/``shift``/``win``, in any order) plus exactly one key
    (a letter, digit, ``F1``-``F24``, or a named key such as ``space``).
    Examples: ``"Ctrl+Alt+J"``, ``"ctrl+shift+F12"``, ``"Alt+F9"``.

    Returns ``None`` when the spec is empty or cannot be understood (unknown
    token, more than one key, or modifiers with no key) so the caller can fall
    back to a default.
    """
    if not spec or not spec.strip():
        return None
    tokens = [tok.strip() for tok in spec.split("+")]
    tokens = [tok for tok in tokens if tok]
    if not tokens:
        return None
    modifiers = 0
    vk: int | None = None
    for tok in tokens:
        low = tok.lower()
        if low in MODIFIER_MAP:
            modifiers |= MODIFIER_MAP[low]
        elif vk is None:
            key_vk = _key_to_vk(tok)
            if key_vk is None:
                return None
            vk = key_vk
        else:
            return None  # a second non-modifier token is not understood
    if vk is None:
        return None  # modifiers only, no key
    return modifiers, vk


def format_hotkey(modifiers: int, vk: int) -> str:
    """Render ``(modifiers, vk)`` back into a readable spec (for logs).

    Best-effort: known modifiers and single-letter/digit/F-key codes are
    spelled out; anything else falls back to ``0x`` hex.
    """
    parts: list[str] = []
    for flag, name in (
        (MOD_CONTROL, "Ctrl"),
        (MOD_ALT, "Alt"),
        (MOD_SHIFT, "Shift"),
        (MOD_WIN, "Win"),
    ):
        if modifiers & flag:
            parts.append(name)
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:  # A-Z or 0-9
        parts.append(chr(vk))
    elif 0x70 <= vk <= 0x87:  # F1-F24
        parts.append(f"F{vk - 0x70 + 1}")
    else:
        parts.append(f"0x{vk:02X}")
    return "+".join(parts) if parts else "(none)"


def _read_cfg_specs(cfg_dir: str | Path) -> dict[str, str]:
    """Parse ``cfg_dir/hotkey.cfg`` into a ``{key: spec}`` mapping.

    Keys are lower-cased; the first occurrence of a key wins. ``#``/``;`` lines
    and blank lines are ignored. Returns ``{}`` when the file is missing or
    unreadable. Never raises.
    """
    path = Path(cfg_dir) / HOTKEY_CFG_FILENAME
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return {}
    specs: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().lower()
        if key and key not in specs:
            specs[key] = value.strip()
    return specs


def read_hotkey_config(cfg_dir: str | Path) -> tuple[int, int]:
    """Read the panel show/hide hotkey from ``cfg_dir/hotkey.cfg``.

    Convenience view of :func:`read_hotkey_map` for the ``toggle`` action:
    returns ``(modifiers, vk)`` — the parsed ``hotkey`` line, or the default
    Ctrl+Alt+J when the file is missing, unreadable, has no ``hotkey`` line, or
    the value cannot be parsed. Never raises.
    """
    _cfg_key, def_mods, def_vk = HOTKEY_ACTIONS["toggle"]
    spec = _read_cfg_specs(cfg_dir).get(_cfg_key)
    if spec is None:
        return def_mods, def_vk
    parsed = parse_hotkey(spec)
    if parsed is None:
        log.warning(
            "NeutronRoute: could not parse hotkey %r in %s - using default %s",
            spec,
            HOTKEY_CFG_FILENAME,
            format_hotkey(def_mods, def_vk),
        )
        return def_mods, def_vk
    return parsed


def read_hotkey_map(cfg_dir: str | Path) -> dict[str, tuple[int, int]]:
    """Read every NeutronRoute hotkey from ``cfg_dir/hotkey.cfg``.

    Returns ``{action: (modifiers, vk)}`` for each action in
    :data:`HOTKEY_ACTIONS`. A missing / unreadable / unparseable line falls back
    to that action's default, so the returned map always has an entry for every
    action. Never raises.
    """
    specs = _read_cfg_specs(cfg_dir)
    result: dict[str, tuple[int, int]] = {}
    for action, (cfg_key, def_mods, def_vk) in HOTKEY_ACTIONS.items():
        spec = specs.get(cfg_key)
        if spec is None:
            result[action] = (def_mods, def_vk)
            continue
        parsed = parse_hotkey(spec)
        if parsed is None:
            log.warning(
                "NeutronRoute: could not parse %s hotkey %r in %s - using default %s",
                action,
                spec,
                HOTKEY_CFG_FILENAME,
                format_hotkey(def_mods, def_vk),
            )
            result[action] = (def_mods, def_vk)
        else:
            result[action] = parsed
    return result


def register_hotkey(
    callback: Callable[[], None],
    *,
    modifiers: int = DEFAULT_MODIFIERS,
    vk: int = DEFAULT_VK,
) -> GlobalHotkey | None:
    """Convenience: build + start a :class:`GlobalHotkey` for ``callback``.

    ``modifiers`` / ``vk`` select the key combination (defaults to Ctrl+Alt+J;
    see :func:`read_hotkey_config` for reading them from ``hotkey.cfg``).

    Returns the started hotkey, or ``None`` when it could not be registered
    (non-Windows, or the combination is taken). Never raises.
    """
    hk = GlobalHotkey(callback, modifiers=modifiers, vk=vk)
    if hk.start():
        return hk
    return None
