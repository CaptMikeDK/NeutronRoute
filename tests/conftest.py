"""Shared pytest fixtures for the NeutronRoute test suite.

Two jobs:

1. Put the plugin root on ``sys.path`` so ``import load`` / ``import
   neutron_config`` etc. work exactly like they do inside EDMC (the plugin
   folder is a namespace package on sys.path; there is no ``__init__.py``).

2. Install a fake ``EDMCOverlay`` package *before* any test imports
   ``load``. ``load.py`` does ``from EDMCOverlay.edmcoverlay import Overlay``
   at module level; outside EDMC that import would pull in the real
   EDMCModernOverlay shim (and its service plumbing). The fake records
   every emission so tests can assert on it without a running overlay.

Nothing in this suite touches the network, the clipboard, SendInput, or
the real journal folder.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


class FakeOverlay:
    """Records every emission; stands in for the ModernOverlay ``Overlay``.

    Signatures mirror EDMCModernOverlay's ``EDMCOverlay/edmcoverlay.py``
    (verified against the installed shim):

    * ``send_message(msgid, text, color, x, y, ttl=4, size="normal")``
    * ``send_shape(shapeid, shape, color, fill, x, y, w, h, ttl, *, radius, thickness)``
    * ``send_raw(msg: dict)``
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.messages: list[tuple] = []
        self.shapes: list[tuple] = []
        self.raws: list[dict] = []

    def send_message(
        self,
        msgid: str,
        text: str,
        color: str,
        x: int,
        y: int,
        ttl: int = 4,
        size: str = "normal",
    ) -> None:
        self.messages.append((msgid, text, color, x, y, ttl, size))

    def send_shape(
        self,
        shapeid: str,
        shape: str,
        color: str = "white",
        fill: str = "",
        x: int = 0,
        y: int = 0,
        w: int | None = None,
        h: int | None = None,
        ttl: int = 4,
        *,
        radius: Any = None,
        thickness: Any = None,
    ) -> None:
        self.shapes.append((shapeid, shape, color, fill, x, y, w, h, ttl, radius, thickness))

    def send_raw(self, msg: dict) -> None:
        self.raws.append(msg)

    # -- convenience for assertions -----------------------------------------

    def message_texts(self) -> list[str]:
        return [m[1] for m in self.messages]

    def message_ids(self) -> list[str]:
        return [m[0] for m in self.messages]


def _install_fake_edmcoverlay() -> None:
    """Make ``from EDMCOverlay.edmcoverlay import Overlay`` resolve to the fake."""
    if "EDMCOverlay" in sys.modules:
        return
    pkg = types.ModuleType("EDMCOverlay")
    mod = types.ModuleType("EDMCOverlay.edmcoverlay")
    mod.Overlay = FakeOverlay  # type: ignore[attr-defined]
    pkg.edmcoverlay = mod  # type: ignore[attr-defined]
    sys.modules["EDMCOverlay"] = pkg
    sys.modules["EDMCOverlay.edmcoverlay"] = mod


_install_fake_edmcoverlay()


class FakeHotkey:
    """Stand-in for :class:`neutron_hotkey.GlobalHotkey` in tests.

    Never touches Win32: records the callback (and the modifiers/vk it was
    built with) and counts ``stop()`` calls so lifecycle tests can assert the
    hotkey was registered and torn down.
    """

    def __init__(self, callback, *, modifiers=None, vk=None):
        self.callback = callback
        self.modifiers = modifiers
        self.vk = vk
        self.registered = True
        self.stop_calls = 0

    def stop(self):
        self.stop_calls += 1
        self.registered = False


def _fake_register_hotkey(callback, *, modifiers=None, vk=None):
    """Patch target for ``load.register_hotkey``: returns a FakeHotkey, no Win32."""
    return FakeHotkey(callback, modifiers=modifiers, vk=vk)


@pytest.fixture
def overlay() -> FakeOverlay:
    """A fresh recording overlay."""
    return FakeOverlay()


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    """The ``load`` module with every global reset to a clean slate.

    Also patches out the journal-directory helpers so no test can ever
    read the real journal folder, and gives the route state a file inside
    ``tmp_path``.
    """
    import load
    from chat_commands import ChatCommands
    from jump_range import JumpRange
    from neutron_config import Settings
    from neutron_state import RouteState

    overlay = FakeOverlay()
    load._settings = Settings()
    load._state = RouteState(str(tmp_path / "neutron_route.json"))
    load._jump_range = JumpRange()
    load._panel = None
    load._overlay = overlay
    load._chat = ChatCommands(load._HANDLERS)
    load._game_route.clear()
    load._game_route.update({"route": [], "index": 0, "current": None, "current_pos": None})
    load._dismissed = None
    load._plotting = False
    load._autoask_done = None
    load._chat_seq = 0
    load._cmdr = ""
    load._prefs_vars = {}
    load._hotkeys.clear()
    # Never touch the real journal folder or bootstrap from disk.
    monkeypatch.setattr(load, "_journal_dir", lambda: None)
    monkeypatch.setattr(load, "_bootstrap_current_system", lambda: None)
    monkeypatch.setattr(load, "_read_nav_route", lambda: {"Route": []})
    # Never register a real Win32 hotkey in tests: swap register_hotkey for a
    # fake that records the callback and returns a stub with stop().
    monkeypatch.setattr(load, "register_hotkey", _fake_register_hotkey)
    # Never query the real display in tests: the panel falls back to its
    # configured y anchor (screen_height=None) unless a test opts in.
    monkeypatch.setattr(load, "_screen_height", lambda: None)
    yield load
    # Leave the module clean for the next test even if an assertion failed.
    load._plotting = False
    load._dismissed = None
    load._autoask_done = None
    load._overlay = None
    load._panel = None
    load._chat = None
    load._state = None
    load._hotkeys.clear()
