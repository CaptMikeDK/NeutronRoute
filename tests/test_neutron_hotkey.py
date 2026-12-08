"""Tests for neutron_hotkey: the GlobalHotkey lifecycle and register_hotkey().

These tests NEVER touch the real Win32 API. ``GlobalHotkey._start`` (the only
method that calls RegisterHotKey/CreateWindowExW) is replaced with a fake, and
the module-level ``_user32``/``_kernel32`` DLL handles are replaced with
recorders so ``stop()``'s UnregisterHotKey/PostThreadMessageW calls are
captured instead of executed. ``IS_WINDOWS`` is pinned True for determinism.
"""

from __future__ import annotations

import pytest

import neutron_hotkey
from neutron_hotkey import (
    DEFAULT_MODIFIERS,
    DEFAULT_VK,
    HOTKEY_ACTIONS,
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    MOD_WIN,
    GlobalHotkey,
    format_hotkey,
    parse_hotkey,
    read_hotkey_config,
    read_hotkey_map,
    register_hotkey,
)


class FakeUser32:
    """Records Win32 calls instead of executing them."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def UnregisterHotKey(self, hwnd, hid):
        self.calls.append(("UnregisterHotKey", hwnd, hid))
        return True

    def PostThreadMessageW(self, tid, msg, w, l):
        self.calls.append(("PostThreadMessageW", tid, msg))
        return True

    def DestroyWindow(self, hwnd):
        self.calls.append(("DestroyWindow", hwnd))
        return True


@pytest.fixture
def fake_win32(monkeypatch):
    """Pin IS_WINDOWS and swap the DLL handles + _start for fakes."""
    user32 = FakeUser32()
    monkeypatch.setattr(neutron_hotkey, "IS_WINDOWS", True, raising=True)
    monkeypatch.setattr(neutron_hotkey, "_user32", user32, raising=True)
    # _start is the only real-Win32 entry point; replace it wholesale.
    started: list[bool] = []

    def fake_start(self) -> bool:
        started.append(True)
        self._registered = True
        self._hwnd = 0xABCD  # fake window handle
        return True

    monkeypatch.setattr(GlobalHotkey, "_start", fake_start, raising=True)
    return {"user32": user32, "started": started}


class TestStart:
    def test_start_success(self, fake_win32):
        hk = GlobalHotkey(lambda: None)
        assert hk.start() is True
        assert hk.registered is True
        assert hk._hwnd == 0xABCD

    def test_start_is_idempotent(self, fake_win32):
        hk = GlobalHotkey(lambda: None)
        assert hk.start() is True
        # Second start must short-circuit (already registered), not re-run _start.
        assert hk.start() is True
        assert len(fake_win32["started"]) == 1

    def test_start_failure_returns_false(self, monkeypatch):
        monkeypatch.setattr(neutron_hotkey, "IS_WINDOWS", True, raising=True)
        monkeypatch.setattr(GlobalHotkey, "_start", lambda self: False, raising=True)
        hk = GlobalHotkey(lambda: None)
        assert hk.start() is False
        assert hk.registered is False

    def test_start_swallows_exception(self, monkeypatch):
        def boom(self):
            raise RuntimeError("win32 exploded")

        monkeypatch.setattr(neutron_hotkey, "IS_WINDOWS", True, raising=True)
        monkeypatch.setattr(GlobalHotkey, "_start", boom, raising=True)
        hk = GlobalHotkey(lambda: None)
        assert hk.start() is False  # must not raise
        assert hk.registered is False

    def test_start_on_non_windows_returns_false(self, monkeypatch):
        monkeypatch.setattr(neutron_hotkey, "IS_WINDOWS", False, raising=True)
        # _start must NOT be called when not on Windows.
        called: list[bool] = []
        monkeypatch.setattr(GlobalHotkey, "_start", lambda self: called.append(True) or True, raising=True)
        hk = GlobalHotkey(lambda: None)
        assert hk.start() is False
        assert called == []


class TestStop:
    def test_stop_unregisters_and_clears(self, fake_win32):
        hk = GlobalHotkey(lambda: None)
        hk.start()
        hk.stop()
        assert hk.registered is False
        assert hk._hwnd is None
        # UnregisterHotKey was called with our fake handle + hotkey id.
        assert ("UnregisterHotKey", 0xABCD, neutron_hotkey.HOTKEY_ID) in fake_win32["user32"].calls

    def test_stop_is_idempotent(self, fake_win32):
        hk = GlobalHotkey(lambda: None)
        hk.start()
        hk.stop()
        calls_after_first = len(fake_win32["user32"].calls)
        hk.stop()  # second stop must be a no-op (thread None, not registered)
        assert len(fake_win32["user32"].calls) == calls_after_first

    def test_stop_without_start_is_safe(self, fake_win32):
        hk = GlobalHotkey(lambda: None)
        hk.stop()  # must not raise
        assert hk.registered is False

    def test_stop_posts_wm_quit_when_thread_present(self, fake_win32, monkeypatch):
        # Simulate a started hotkey with a live thread id so stop() posts WM_QUIT.
        hk = GlobalHotkey(lambda: None)
        hk.start()
        hk._tid = 999

        # Replace join target with a no-op so we don't need a real thread.
        class DummyThread:
            def join(self, timeout=None):
                return None

        hk._thread = DummyThread()
        hk.stop()
        assert ("PostThreadMessageW", 999, neutron_hotkey.WM_QUIT) in fake_win32["user32"].calls


class TestRegisterHotkey:
    def test_returns_hotkey_on_success(self, fake_win32):
        cb = lambda: None
        hk = register_hotkey(cb)
        assert isinstance(hk, GlobalHotkey)
        assert hk.registered is True
        assert hk._callback is cb

    def test_returns_none_on_failure(self, monkeypatch):
        monkeypatch.setattr(neutron_hotkey, "IS_WINDOWS", True, raising=True)
        monkeypatch.setattr(GlobalHotkey, "_start", lambda self: False, raising=True)
        assert register_hotkey(lambda: None) is None

    def test_callback_stored(self, fake_win32):
        calls: list[int] = []
        hk = GlobalHotkey(lambda: calls.append(1))
        # The callback is retained for the Win32 wnd_proc to invoke on WM_HOTKEY.
        assert hk._callback is not None
        hk._callback()
        assert calls == [1]

    def test_custom_combo_passed_through(self, fake_win32):
        # register_hotkey must forward modifiers/vk to the GlobalHotkey it builds.
        hk = register_hotkey(lambda: None, modifiers=MOD_CONTROL | MOD_SHIFT, vk=0x7B)
        assert isinstance(hk, GlobalHotkey)
        assert hk._modifiers == MOD_CONTROL | MOD_SHIFT
        assert hk._vk == 0x7B

    def test_default_combo_when_not_specified(self, fake_win32):
        hk = register_hotkey(lambda: None)
        assert hk._modifiers == DEFAULT_MODIFIERS
        assert hk._vk == DEFAULT_VK


class TestKeyToVk:
    """``_key_to_vk`` maps a single key token to its Win32 virtual-key code."""

    @pytest.mark.parametrize(
        "token,vk",
        [
            ("J", 0x4A),
            ("j", 0x4A),  # case-insensitive
            ("A", 0x41),
            ("z", 0x5A),
            ("0", 0x30),
            ("5", 0x35),
            ("9", 0x39),
            ("F1", 0x70),
            ("F5", 0x74),
            ("F12", 0x7B),
            ("F24", 0x87),
            ("space", 0x20),
            ("enter", 0x0D),
            ("return", 0x0D),
            ("tab", 0x09),
            ("esc", 0x1B),
            ("escape", 0x1B),
            ("up", 0x26),
            ("down", 0x28),
            ("left", 0x25),
            ("right", 0x27),
            ("home", 0x24),
            ("end", 0x23),
            ("delete", 0x2E),
            ("SPACE", 0x20),  # named keys are case-insensitive too
        ],
    )
    def test_known_tokens(self, token, vk):
        assert neutron_hotkey._key_to_vk(token) == vk

    @pytest.mark.parametrize(
        "token",
        ["", "   ", "foo", "F0", "F25", "F99", "ctrl", "alt", "J7", "++", "ё"],
    )
    def test_unknown_tokens_return_none(self, token):
        assert neutron_hotkey._key_to_vk(token) is None


class TestParseHotkey:
    """``parse_hotkey`` turns a human spec into ``(modifiers, vk)`` or None."""

    def test_ctrl_alt_j(self):
        assert parse_hotkey("Ctrl+Alt+J") == (MOD_CONTROL | MOD_ALT, 0x4A)

    def test_case_insensitive(self):
        assert parse_hotkey("ctrl+alt+j") == parse_hotkey("CTRL+ALT+J")

    def test_key_before_modifiers(self):
        # Token order does not matter.
        assert parse_hotkey("J+Ctrl+Alt") == (MOD_CONTROL | MOD_ALT, 0x4A)

    def test_function_key(self):
        assert parse_hotkey("Ctrl+Shift+F12") == (MOD_CONTROL | MOD_SHIFT, 0x7B)

    def test_digit_key(self):
        assert parse_hotkey("Alt+1") == (MOD_ALT, 0x31)

    def test_named_key(self):
        assert parse_hotkey("Ctrl+Space") == (MOD_CONTROL, 0x20)

    def test_win_modifier(self):
        assert parse_hotkey("Win+E") == (MOD_WIN, 0x45)

    def test_windows_modifier_alias(self):
        assert parse_hotkey("Windows+E") == (MOD_WIN, 0x45)

    def test_no_modifier(self):
        assert parse_hotkey("F5") == (0, 0x74)

    def test_surrounding_whitespace(self):
        assert parse_hotkey("  Ctrl + Alt + J  ") == (MOD_CONTROL | MOD_ALT, 0x4A)

    @pytest.mark.parametrize(
        "spec",
        ["", "   ", "Ctrl+Foo", "Ctrl+J+K", "Ctrl+Alt", "Alt+", "+Ctrl"],
    )
    def test_invalid_returns_none(self, spec):
        assert parse_hotkey(spec) is None


class TestFormatHotkey:
    """``format_hotkey`` renders ``(modifiers, vk)`` back to a readable spec."""

    def test_round_trip_ctrl_alt_j(self):
        assert format_hotkey(MOD_CONTROL | MOD_ALT, 0x4A) == "Ctrl+Alt+J"

    def test_function_key(self):
        assert format_hotkey(MOD_CONTROL | MOD_SHIFT, 0x7B) == "Ctrl+Shift+F12"

    def test_digit(self):
        assert format_hotkey(MOD_ALT, 0x31) == "Alt+1"

    def test_win(self):
        assert format_hotkey(MOD_WIN, 0x45) == "Win+E"

    def test_key_only(self):
        assert format_hotkey(0, 0x4A) == "J"

    def test_unknown_vk_falls_back_to_hex(self):
        # Space (0x20) is not a letter/digit/F-key, so it renders as hex.
        assert format_hotkey(0, 0x20) == "0x20"

    def test_round_trip_all_specs(self):
        for spec in ["Ctrl+Alt+J", "Ctrl+Shift+F12", "Alt+1", "Win+E", "F5"]:
            parsed = parse_hotkey(spec)
            assert parsed is not None
            assert format_hotkey(*parsed) == spec


class TestReadHotkeyConfig:
    """``read_hotkey_config`` reads hotkey.cfg and falls back to the default."""

    def _write(self, tmp_path, text):
        (tmp_path / neutron_hotkey.HOTKEY_CFG_FILENAME).write_text(text, encoding="utf-8")

    def test_reads_custom_combo(self, tmp_path):
        self._write(tmp_path, "hotkey = Ctrl+Shift+F12\n")
        assert read_hotkey_config(tmp_path) == (MOD_CONTROL | MOD_SHIFT, 0x7B)

    def test_missing_file_returns_default(self, tmp_path):
        # No hotkey.cfg at all.
        assert read_hotkey_config(tmp_path) == (DEFAULT_MODIFIERS, DEFAULT_VK)

    def test_no_hotkey_line_returns_default(self, tmp_path):
        self._write(tmp_path, "some_other = value\n")
        assert read_hotkey_config(tmp_path) == (DEFAULT_MODIFIERS, DEFAULT_VK)

    def test_unparseable_value_returns_default(self, tmp_path):
        self._write(tmp_path, "hotkey = definitely not a hotkey\n")
        assert read_hotkey_config(tmp_path) == (DEFAULT_MODIFIERS, DEFAULT_VK)

    def test_empty_value_returns_default(self, tmp_path):
        self._write(tmp_path, "hotkey =\n")
        assert read_hotkey_config(tmp_path) == (DEFAULT_MODIFIERS, DEFAULT_VK)

    def test_comments_and_blank_lines_ignored(self, tmp_path):
        self._write(tmp_path, "# a comment\n\n; another\nhotkey = Alt+F9\n")
        assert read_hotkey_config(tmp_path) == (MOD_ALT, 0x78)

    def test_key_is_case_insensitive(self, tmp_path):
        self._write(tmp_path, "HOTKEY = Ctrl+J\n")
        assert read_hotkey_config(tmp_path) == (MOD_CONTROL, 0x4A)

    def test_first_hotkey_line_wins(self, tmp_path):
        self._write(tmp_path, "hotkey = Ctrl+J\nhotkey = Alt+K\n")
        assert read_hotkey_config(tmp_path) == (MOD_CONTROL, 0x4A)

    def test_accepts_path_and_str(self, tmp_path):
        self._write(tmp_path, "hotkey = Ctrl+J\n")
        assert read_hotkey_config(str(tmp_path)) == read_hotkey_config(tmp_path)


class TestReadHotkeyMap:
    """``read_hotkey_map`` reads every action's combo with per-action fallback."""

    def _write(self, tmp_path, text):
        (tmp_path / neutron_hotkey.HOTKEY_CFG_FILENAME).write_text(text, encoding="utf-8")

    def test_hotkey_actions_table_defaults(self):
        # The five defaults are Ctrl+Alt+{J,Y,N,U,I} (user-confirmed).
        expected = {
            "toggle": (DEFAULT_MODIFIERS, 0x4A),
            "yes": (DEFAULT_MODIFIERS, 0x59),
            "no": (DEFAULT_MODIFIERS, 0x4E),
            "autoplot_on": (DEFAULT_MODIFIERS, 0x55),
            "autoplot_off": (DEFAULT_MODIFIERS, 0x49),
        }
        for action, (mods, vk) in expected.items():
            _cfg_key, def_mods, def_vk = HOTKEY_ACTIONS[action]
            assert (def_mods, def_vk) == (mods, vk), action
        assert set(HOTKEY_ACTIONS) == set(expected)

    def test_missing_file_returns_all_defaults(self, tmp_path):
        result = read_hotkey_map(tmp_path)
        assert set(result) == set(HOTKEY_ACTIONS)
        for action, (_cfg_key, def_mods, def_vk) in HOTKEY_ACTIONS.items():
            assert result[action] == (def_mods, def_vk), action

    def test_reads_all_custom_combos(self, tmp_path):
        self._write(
            tmp_path,
            "hotkey = Ctrl+Shift+F12\n"
            "hotkey_yes = Alt+F9\n"
            "hotkey_no = Ctrl+Alt+D\n"
            "hotkey_autoplot_on = Win+U\n"
            "hotkey_autoplot_off = Ctrl+Shift+I\n",
        )
        result = read_hotkey_map(tmp_path)
        assert result["toggle"] == (MOD_CONTROL | MOD_SHIFT, 0x7B)
        assert result["yes"] == (MOD_ALT, 0x78)
        assert result["no"] == (MOD_CONTROL | MOD_ALT, 0x44)
        assert result["autoplot_on"] == (MOD_WIN, 0x55)
        assert result["autoplot_off"] == (MOD_CONTROL | MOD_SHIFT, 0x49)

    def test_partial_cfg_falls_back_per_action(self, tmp_path):
        # Only hotkey_yes is set; every other action keeps its own default.
        self._write(tmp_path, "hotkey_yes = Alt+F9\n")
        result = read_hotkey_map(tmp_path)
        assert result["yes"] == (MOD_ALT, 0x78)
        for action, (_cfg_key, def_mods, def_vk) in HOTKEY_ACTIONS.items():
            if action != "yes":
                assert result[action] == (def_mods, def_vk), action

    def test_unparseable_line_falls_back_to_that_actions_default(self, tmp_path):
        self._write(
            tmp_path,
            "hotkey = Ctrl+Alt+J\nhotkey_no = definitely not a hotkey\nhotkey_autoplot_on = Ctrl+Alt+U\n",
        )
        result = read_hotkey_map(tmp_path)
        assert result["toggle"] == (MOD_CONTROL | MOD_ALT, 0x4A)
        _cfg_key, def_mods, def_vk = HOTKEY_ACTIONS["no"]
        assert result["no"] == (def_mods, def_vk)  # default, not the garbage value
        assert result["autoplot_on"] == (MOD_CONTROL | MOD_ALT, 0x55)

    def test_empty_value_falls_back(self, tmp_path):
        self._write(tmp_path, "hotkey_yes =\n")
        result = read_hotkey_map(tmp_path)
        _cfg_key, def_mods, def_vk = HOTKEY_ACTIONS["yes"]
        assert result["yes"] == (def_mods, def_vk)

    def test_first_line_wins_per_key(self, tmp_path):
        self._write(tmp_path, "hotkey_yes = Alt+F9\nhotkey_yes = Ctrl+J\n")
        assert read_hotkey_map(tmp_path)["yes"] == (MOD_ALT, 0x78)

    def test_accepts_path_and_str(self, tmp_path):
        self._write(tmp_path, "hotkey = Ctrl+J\n")
        assert read_hotkey_map(str(tmp_path)) == read_hotkey_map(tmp_path)


class TestPy313Compat:
    """Regression guard for the Python version EDMC actually bundles.

    EDMC ships its own CPython (3.13), whose ``ctypes.wintypes`` has **no**
    ``HCURSOR`` — it was only added in a later release. The dev/test machine
    runs a newer Python where the attribute exists, so a plain import here can
    never catch a reference to it. EDMC's log showed the consequence: the whole
    plugin failed to load with ``AttributeError: module 'ctypes.wintypes' has
    no attribute 'HCURSOR'`` raised while defining ``_WNDCLASSW``.

    These tests reproduce that environment in a throw-away subprocess (so no
    module state leaks into the rest of the suite) and assert the plugin still
    imports cleanly. Importing ``neutron_hotkey`` only defines classes and sets
    ctypes function prototypes — it never calls RegisterHotKey or creates a
    window — so the subprocess touches no real Win32 state.
    """

    # wintypes attributes present on newer CPython but absent on EDMC's 3.13.
    # Referencing any of them at import time breaks the plugin inside EDMC.
    PY313_MISSING = ("HCURSOR", "HCONV", "HCONVLIST", "HDDEDATA", "HDROP", "HFILE", "HRESULT", "HSZ")

    def _run_import_probe(self, missing):
        """Import neutron_hotkey in a subprocess with ``missing`` stripped."""
        import subprocess
        import sys
        from pathlib import Path

        strip = "".join(f"if hasattr(wt, {name!r}): del wt.{name}\n" for name in missing)
        code = (
            "import ctypes.wintypes as wt\n"
            f"{strip}"
            "import neutron_hotkey\n"
            "assert hasattr(neutron_hotkey, '_WNDCLASSW')\n"
            "print('IMPORT-OK')\n"
        )
        plugin_dir = str(Path(neutron_hotkey.__file__).resolve().parent)
        return subprocess.run(
            [sys.executable, "-c", code],
            check=False,  # we inspect returncode/stderr ourselves
            capture_output=True,
            text=True,
            cwd=plugin_dir,
        )

    def test_imports_without_py313_missing_wintypes(self):
        # Simulate EDMC's Python 3.13: strip every wintypes attribute that is
        # missing there, then import. Must not raise AttributeError.
        if not neutron_hotkey.IS_WINDOWS:  # pragma: no cover - non-Windows dev
            pytest.skip("_WNDCLASSW only exists on Windows")
        result = self._run_import_probe(self.PY313_MISSING)
        assert result.returncode == 0, (
            f"neutron_hotkey failed to import without the 3.13-missing wintypes attributes:\n{result.stderr}"
        )
        assert "IMPORT-OK" in result.stdout

    def test_wndclass_uses_handle_not_hcursor(self):
        # Direct check: the struct field that EDMC's 3.13 cannot resolve must
        # be a plain handle, not wt.HCURSOR.
        if not neutron_hotkey.IS_WINDOWS:  # pragma: no cover - non-Windows dev
            pytest.skip("_WNDCLASSW only exists on Windows")
        import ctypes.wintypes as wt

        field_types = {name: ftype for name, ftype in neutron_hotkey._WNDCLASSW._fields_}
        assert "hCursor" in field_types
        assert field_types["hCursor"] is wt.HANDLE
