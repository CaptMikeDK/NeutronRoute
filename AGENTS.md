# AGENTS.md — working on NeutronRoute

Guidance for AI agents (and humans) editing this repository. Read this before changing
any code. It maps every file, states the contracts that must not break, and lists the
rules that keep the project safe to run next to other EDMC plugins.

---

## 0. Non-negotiable rules

1. **Keep coexistence safe.** NeutronRoute must run alongside other EDMC
   plugins: separate config keys (`neutronroute_*`), separate state file,
   separate overlay ids (`nr_*`), no shared port. Never reuse another
   plugin's keys or ports.
2. **No HTTP server, no listening port.** All I/O is EDMC callbacks (journal /
   dashboard), the ModernOverlay `Overlay` shim, and the Spansh HTTPS API (outbound
   client only). Do not add a server.
3. **Back up before edits.** Copy the files you are about to change into
   `F:\Projects\Backup` before modifying them.
4. **Verify before claiming done.** After the final edit, run a fresh verification
   command and confirm exit code `0`. For this project that means:
   `ruff check . --config "F:\Projects\pyproject.toml"`,
   `py -3.13 -u -m pytest tests/`, and `py -3.13 -m py_compile <every module>`.
   **Always use Python 3.13** (`py -3.13`) — the version EDMC bundles — never the
    default `python` (3.15.x); see §4. Quote the command and its passing output.
    Never say "done / fixed / working"
   without it.
5. **Keep README.md and AGENTS.md updated.** Any change to a file's behaviour, a new
   config key, a new module, or a changed contract must be reflected in both docs in
   the same change.
6. **Lint fixes must be behaviour-preserving.** If ruff forces a change that alters
   behaviour, stop and reconsider — do not silently change semantics to satisfy a
   linter.
7. **Auto-plot is dangerous and off by default.** Never enable
   `neutronroute_autoplot` by default, never remove its guards (foreground + journal),
   and never test real `SendInput` / clipboard injection in unit tests (mock them).
8. **Ask before publishing.** Never publish (gist, repo, issue, release, comment)
   without explicit user confirmation. GitHub account is **CaptMikeDK**.

---

## 1. What this project is

An EDMC plugin that renders a **Neutron Route** panel via EDMCModernOverlay, tracks a
**live jump range**, plots neutron highways through **Spansh**, and can **auto-plot**
the next leg with guarded synthesized input. It is a slim, standalone plugin.

- Developed at `F:\Projects\NeutronRoute`, deployed by junction into
  `%LOCALAPPDATA%\EDMarketConnector\plugins\NeutronRoute`.
- EDMC imports `load.py` as `NeutronRoute.load` (namespace package — there is **no
  `__init__.py`**, and none should be added).
- The plugin folder **and** EDMC's plugins dir are on `sys.path` at runtime, so plain
  `import neutron_config` etc. works.

---

## 2. File map

### `load.py` — EDMC entry point / orchestration hub
The only file EDMC loads directly. Everything else is imported by it. Responsibilities:

- **sys.path bootstrap**: insert the EDMCModernOverlay plugin root so
  `from EDMCOverlay.edmcoverlay import Overlay` resolves. The shim's own relative
  imports resolve to top-level `version` / `overlay_plugin`, so the **ModernOverlay
  plugin root must be on `sys.path`** (not just the `EDMCOverlay` package). Fallback
  order: sibling `EDMCModernOverlay` next to `__file__`, then
  `%LOCALAPPDATA%\EDMarketConnector\plugins\EDMCModernOverlay`.
- **Module metadata** expected by the loader: `name`, `plugin_name`, `version`,
  `cmdr = ""`.
- **Globals** (all guarded by one `threading.RLock` `_lock`): `_settings` (Settings),
  `_state` (RouteState at `plugin_dir/neutron_route.json`), `_jump_range` (JumpRange),
  `_game_route` (`{"route": [...], "index": int, "current": str|None, "current_pos": ...}`),
  `_dismissed` (`str | None` — a *destination name*, not a bool), `_plotting` (bool
  guard), stored `_cmdr`, and the `_overlay` / `_panel` / `_chat` instances. `_hotkeys`
  (`dict[str, GlobalHotkey]`, keyed by action: `toggle`/`yes`/`no`/`autoplot_on`/
  `autoplot_off`) is the one global **not** guarded by `_lock` — it is only
  read/written on the EDMC thread (start/stop), never from a hotkey callback.
- **`_screen_height() -> int | None`** — the only Win32 call in load.py:
  `GetSystemMetrics(SM_CYSCREEN)` via `ctypes`, wrapped in try/except, returns `None`
  off-Windows or on any failure. Both `NeutronPanel` construction sites pass it as
  `screen_height=` so the panel is vertically centred (see `overlay_panel.py`). The
  `plugin` test fixture monkeypatches it to `lambda: None` so no test touches the real
  display.
- **EDMC hooks** (exact signatures — do not change):
  - `plugin_start3(plugin_dir) -> str` — load settings, `RouteState.load()`, bootstrap
    current system, read `NavRoute.json` once, build `Overlay()` + `NeutronPanel` +
    `ChatCommands`, `panel.start()`, then register the five global hotkeys
    (`read_hotkey_map(_HERE)` → one `register_hotkey(callback, modifiers=…, vk=…)`
    per action: `toggle`→`_toggle_panel`, `yes`→`_cmd_yes`, `no`→`_cmd_no`,
    `autoplot_on`/`autoplot_off`→`_set_autoplot(True/False)`; the combos come from
    `hotkey.cfg`, defaulting to Ctrl+Alt+{J,Y,N,U,I}). A hotkey failure
    (non-Windows / combo taken) is logged and ignored — it must never stop the
    plugin or the other hotkeys. Return `""` to keep the folder name.
  - `plugin_stop()` — stop **all** hotkeys **first** (each `GlobalHotkey.stop()`
    joins its hotkey thread, so no hotkey callback can run during teardown), then
    `panel.stop()` (clears emitted ids, stops heartbeat).
  - `plugin_prefs(parent, cmdr, is_beta)` — must return a `myNotebook.Frame`
    (`nb.Frame(parent)`); grid layout, `tk.StringVar`/`tk.BooleanVar` fields.
  - `prefs_changed(cmdr, is_beta)` — re-read Settings from EDMC config, persist, and
    reposition/recreate the panel. EDMC's OK button triggers this; there is no Save
    button. The recreation **carries the force-hidden state across** (read
    `_panel.hidden` before `stop()`, pass `hidden=` and `screen_height=` to the new `NeutronPanel`) so a
    settings change never un-hides a panel the user hid with Ctrl+Alt+J.
  - `journal_entry(cmdr, is_beta, system, station, entry, state)` — per journal event.
  - `dashboard_entry(cmdr, is_beta, entry)` — Status.json feed → `JumpRange.note_status`.
- **Plot worker** (`_neutron_plot_worker` equivalent): runs on its own thread; sets
  `status="plotting"` at start, `status="failed"` + `message` on failure, clears
  status on success. Guards: `"NO CURRENT SYSTEM - FLY SOMEWHERE FIRST"`,
  `"NO JUMP RANGE - FUEL UP OR CHECK THE FSD"`, min-ly check
  `f"TOO SHORT: {total_distance:.1f} ly < {min_ly:.0f} ly minimum"`, and
  `f"PLOT FAILED: {e}"[:120]`.
- **Auto-plot arm / next / arrived / thread**: `_neutron_arm_autoplot`
  / `_neutron_next_leg` / `_neutron_arrived` / `_neutron_autoplot_thread`. The caller
  (load.py) must check the autoplot config flag and verify a `NavRoute` journal event
  within ~6 s whose first plotted system matches the expected leg — `neutron_autoplot`
  itself does **not** do this. `_neutron_autoplot_thread` maps a pre-flight guard
  failure to `autoplot_state="skipped"` via `_is_guard_block` (message starts with
  `no destination system` / `game window not in foreground` / `blocked:`); genuine
  failures (clipboard, SendInput, no next leg) stay `"failed"`.
- **Chat handlers**: `plot` / `yes` / `no` / `cancel` are **zero-argument** callables;
  `status` / `help` each receive a single `Sequence[str]` (`HELP_LINES`). Replies are
  emitted as overlay text in a **separate id namespace** (`nr_chat_N`, ttl ~6–8 s) so
  they never collide with panel ids (`nr_line_N_K` / `nr_strip` / `nr_cur` / `nr_dest`).
- **Hotkey callback** (`_toggle_panel`): the Ctrl+Alt+J handler, runs on the hotkey
  thread. Reads the global `_panel` reference (atomic in CPython), guards `None`, and
  calls `_panel.toggle()`. **Deliberately does NOT take `_lock`**: the panel heartbeat
  calls `_build_panel_data()` (which takes `_lock`), and `toggle()` → `stop()` joins the
  heartbeat thread — holding `_lock` across that join would stall the journal thread for
  the join's duration (up to 2 s) and risk a late re-emitted frame. Serialisation is the
  panel's own `_vis_lock`'s job.
- **Other hotkey handlers**: `yes` / `no` reuse the guarded `_cmd_yes` / `_cmd_no` chat
  handlers (safe no-op + chat reply when there is nothing to act on). `_set_autoplot(enabled)`
  (Ctrl+Alt+U / Ctrl+Alt+I) flips `_settings.autoplot` via `dataclasses.replace`, persists
  `neutronroute_autoplot` through EDMC's `config.set` (best-effort — a config error never
  breaks the hotkey), then turns it **on** by arming the active route
  (`_neutron_arm_autoplot()`, `_lock` NOT held) or **off** by disarming it, and replies
  `AUTO-PLOT ON` / `AUTO-PLOT OFF` so the press is never silent. All handlers run on
  hotkey threads and must stay thread-safe.

### `neutron_config.py` — settings keys + typed view
- `KEY_*` constants and `ALL_KEYS` tuple. Keys: `neutronroute_{enabled, min_ly,
  supercharge, copy, autoplot, autoask, autoplot_delay, panel_x, panel_y, show_idle,
  route_btn_x, route_btn_y}`.
- `DEFAULTS: dict[str, str]` — `1 / 1000 / 4 / 1 / 0 / 1 / 400 / 24 / 24 / 0 / 62 / 93`.
  Note **autoplot defaults to `"0"` (off)**, **autoask defaults to `"1"` (on)**.
- `Settings` — **frozen** dataclass. Fields: `enabled: bool=True`, `min_ly: float=1000`,
  `supercharge: int=4`, `copy: bool=True`, `autoplot: bool=False`, `autoask: bool=True`,
  `autoplot_delay_ms: int=400`, `panel_x: int=24`, `panel_y: int=24`,
  `show_idle: bool=False`, `route_btn_x: float=62.0`, `route_btn_y: float=93.0`.
- `Settings.from_mapping(values)` — missing/empty keys fall back to `DEFAULTS`;
  `supercharge` coerced to `4` unless it is `4` or `6`; flags are ON unless the value
  is exactly `"0"`.
- **`panel_x`/`panel_y` are screen PIXELS; `route_btn_x`/`route_btn_y` are screen
  PERCENT.** Keep the prefs labels honest about this. Note `panel_y` is now only a
  *fallback* anchor: when the screen height is known the panel is vertically centred
  automatically (see `overlay_panel.py`), so `panel_y` only takes effect when the height
  cannot be determined. `panel_x` remains the left margin.

### `spansh_client.py` — Spansh API client
- `SpanshError` exception.
- `plot_route(current, destination, jump_range, supercharge, via=(), *, opener=_default_open, timeout=15.0) -> dict`
  returning `legs / origin / destination / total_distance / total_jumps`.
- POST `/api/route` (form-encoded), then poll `/api/results/<job>` up to 20× at 1 s.
  User-Agent `"NeutronRoute-EDMC-plugin"`.
- Raises `SpanshError("Both current and destination systems are required")` /
  `SpanshError("Jump range must be at least 1.0 ly")`.
- **Strips the origin leg**, so `legs[0]` is the *next* system to fly to.
- Returns **raw Spansh leg dicts** (lowercase keys: `system/x/y/z/distance_jumped/
  distance_left/jumps/neutron_star/id64`). load.py may coerce `neutron_star` to bool
  but otherwise passes legs through.
- The `opener` parameter exists so tests can inject a fake — **always use it in tests,
  never hit the real network.**

### `neutron_state.py` — route state + persistence
- `RouteState(state_path)` owns the canonical `data` dict.
- `PERSISTED_KEYS = (active, jumps, index, origin, destination, total_jumps,
  total_distance, via, seq)`.
- `.data` initial keys also include the **runtime-only** `status`, `message`,
  `autoplot`, `autoplot_state`, `autoplot_msg` (these are *not* persisted).
  `autoplot_state` ∈ `{"", "sent", "skipped", "failed"}` — `skipped` is set by
  load.py when `plot_next_leg` was stopped by a pre-flight guard (`_is_guard_block`).
- `.save()` — atomic (tmp + `os.replace`), writes only `PERSISTED_KEYS`.
- `.load()` — only restores if `active`; sets `status="ready"` when jumps exist.
- `.clear()` — resets everything, `seq += 1`.
- Internal `RLock`; mutate `data` from threads under load.py's `_lock`.

### `jump_range.py` — live jump-range model
- `JumpRange` with `note_loadout(entry)`, `note_status(entry)`, `note_boost(value)`,
  `note_injection(name)`, `jump_completed(distance_ly)`, `current_jump_range()`,
  `guardian_infer_on(distance_ly)`.
- `note_status` expects the **Status.json shape**: `entry["Fuel"]["FuelMain"]`,
  `Fuel.FuelReservoir`, `entry["Cargo"]`, `entry["Flags"]` bitmask. Fuel is only
  trusted while `vehicle in (None, "ship")`.
- `note_loadout` reads `MaxJumpRange`, `UnladenMass`, and scans `Modules` for the FSD
  (class/rating/engineering) and Guardian FSD booster.
- FSDJump / CarrierJump / LoadGame / Died / Shutdown reset boost to 1.0; FSDJump also
  guardian-infers from `JumpDist`.

### `overlay_panel.py` — panel rendering
- `NeutronPanel(overlay, get_data, *, x=24, y=24, hidden=False, screen_height=None)`
  with `start()` / `stop()` / `render()` / `clear()` / `build_payloads()` / `toggle()`.
- **Vertical centring**: when `screen_height` is injected (> 0), `build_payloads`
  computes the box top-left Y via `_effective_y(box_h)` = `max(0, (screen_height -
  box_h) // 2)`, so the panel stays vertically centred regardless of the state-dependent
  box height (ACTIVE ≈ 170 px, ASK ≈ 146 px, PLOTTING ≈ 140 px — heights vary with
  how many lines text wraps to). With `screen_height`
  `None`/`0` it falls back to the configured `y` anchor. `x` is always the left margin
  (never centred horizontally). load.py passes `screen_height=_screen_height()` at both
  construction sites; `build_payloads` stays **pure** (the height is injected, never
  queried inside).
- **`render()` takes NO arguments** — it calls the injected `get_data()` itself. It is a
  **no-op while the panel is force-hidden** (so an in-flight frame cannot repaint it).
- `start()` spawns the panel's **own** heartbeat thread (`HEARTBEAT_S=3.0`, `TTL=5`).
  load.py must **not** run a second heartbeat. It is a **no-op while hidden**.
- **Force show/hide** (Ctrl+Alt+J): `toggle() -> bool` flips `_hidden` and returns the
  new state — hiding stops the heartbeat and clears every owned payload, showing restarts
  the heartbeat. `start()` / `stop()` / `toggle()` are serialised by `_vis_lock` (an RLock
  always acquired **before** `_lock`), so a hotkey press can never interleave with
  `prefs_changed` / `plugin_stop` swapping the heartbeat thread. The `hidden` property
  exposes the state; the `hidden=` constructor kwarg carries it across panel recreation.
- `PanelData.from_state(route, *, enabled, show_idle, min_ly, autoplot_setting,
  copy_setting, game_route, dismissed: Optional[str])` derives one of six states:
  `off / idle / plotting / failed / ask / active`.
- **`dismissed` is `Optional[str]` (a destination name), not a bool.** `_can_ask`
  returns False when `dismissed == game_route.destination`.
- **`_can_ask` is gated to *plotable* routes** (mirrors the `load._cmd_plot` /
  `_neutron_plot_worker` rejections, so the prompt never offers something that would
  fail): besides the checks above it also requires `total_distance >= min_ly` (else
  the plot would be rejected `TOO SHORT`) and a live `jump_range > 0` (else
  `NO JUMP RANGE` — jump range is only non-zero while the dashboard feed reports
  trusted ship fuel, so the prompt stays hidden on foot / in an SRV). `min_ly <= 0`
  disables the distance gate. Consequently the ask body only ever shows the
  informational "Neutron minimum: N ly" line — the old "Under the minimum" warning
  is unreachable and was removed.
- Visual design follows `mockups/mockup_v2.html`: 400 px glass box
  (`nr_box` rect), header (`nr_title` orange + `nr_badge` per-state label), body rows
  (`nr_line_N_K`), next-jump box (`nr_nextbox` / `nr_nextlabel` / `nr_nextsys` /
  `nr_nextdist` / `nr_neutron`), dot strip (`nr_strip` vect polyline, `nr_mid_N` mid
  dots, `nr_cur` orange, `nr_dest` cyan), auto-plot box (`nr_autobox` / `nr_adot` /
  `nr_autotext_K`), plotting spinner (`nr_spin_N`). `build_payloads` is **pure** (no
  overlay calls) — test it directly.
- **Text wrapping**: the overlay draws text as-is (no wrap, no clip) at up to 12 pt
  (~16 px) Eurocaps, so the panel is widened from the mockup's 300 px to `PANEL_W =
  400` and long lines are word-wrapped in `_wrap_text(text, wrap_w=WRAP_W)` — greedy
  word wrap with a character budget of `wrap_w // _WRAP_CHAR_PX` (356 // 8 = 44
  chars), hard-splitting overlong words, preserving `\n` paragraphs. The estimate is
  deliberately font-independent (no PIL in the pure builder). Each wrapped line is its
  own payload: body rows `nr_line_{i}_{k}` (one `LINE_H` each), auto-plot text
  `nr_autotext_{k}`. The auto-plot box grows to `max(AUTO_BOX_H, len(lines) * LINE_H)`
  with `nr_adot` vertically centred; `_row_height` accounts for wrapped lines so the
  glass box and vertical centring stay correct. The badge x-position uses a 9 px/char
  estimate.
- `PanelData.guard_skipped` (derived: `autoplot and autoplot_state == "skipped"`)
  switches the active-state badge to a yellow **GUARD** and the auto-plot line to
  *AUTO-PLOT SKIPPED — {msg}*.
- The shim's `send_shape` cannot emit `vect` points; the panel uses `send_raw` for the
  polyline.

### `chat_commands.py` — `!nr` parsing / dispatch
- `ChatCommands(handlers, *, prefix="!nr")` with `handle_entry(entry) -> bool`.
- Only `SendText` events (local CMDR) match; they have `To`/`Message` and **no
  `From`**. Received messages are `ReceiveText` (they carry `From`) and never match.
- Tokenises with `shlex` (falls back to `.split()`).
- **Handler contract**: `plot` / `yes` / `no` / `cancel` are zero-arg callables;
  `status` / `help` each receive a single `Sequence[str]` (`HELP_LINES`, a 7-tuple).
- Unknown / empty command → `_emit_help()`.
- `!nr plot` takes **no destination argument** — it plots to the current game-route
  destination.

### `neutron_autoplot.py` — guarded SendInput auto-plot
- **Self-contained module**; deliberately kept stable — do not casually edit.
- `run_sequence(system, settings, log=print)` and `plot_next_leg(route, settings,
  log=print)` both return `(ok, message)`.
- Guards return `"no destination system"` / `"game window not in foreground"` /
  `f"blocked: {blocked}"`.
- `settings` dict needs `autoplot_delay_ms` (400), `route_btn_x` (62.0),
  `route_btn_y` (93.0).
- Sequence: Shift+G → Ctrl+V (clipboard destination) → Enter → click Route button at
  screen-% coords → Shift+G.
- State file `neutron_autoplot.json` in the plugin dir.
- **Does NOT** check the autoplot config flag or NavRoute success — the caller
  (load.py) must guard the flag and verify the journal.
- Uses `win32clipboard` and `ctypes.windll.user32.SendInput` — **mock both in tests;
  never inject for real.**

### `neutron_hotkey.py` — global hotkeys (Windows only)
- Dependency-free Win32 `RegisterHotKey` via `ctypes` — no `keyboard` library, no
  visible window, no polling, no listening port.
- `register_hotkey(callback, *, modifiers=DEFAULT_MODIFIERS, vk=DEFAULT_VK) -> GlobalHotkey | None` — the **only** entry point that
  touches Win32. Returns the started hotkey, or `None` on non-Windows / when the
  combination is taken. Never raises.
- **Configurable combos via `hotkey.cfg`** (a plain-text file shipped next to `load.py`,
  committed — not gitignored):
  - `HOTKEY_ACTIONS: dict[str, tuple[str, int, int]]` maps each action
    (`toggle` / `yes` / `no` / `autoplot_on` / `autoplot_off`) to its cfg key
    (`hotkey` / `hotkey_yes` / `hotkey_no` / `hotkey_autoplot_on` /
    `hotkey_autoplot_off`) and default combo — Ctrl+Alt+{J,Y,N,U,I}
    (VKs J=0x4A, Y=0x59, N=0x4E, U=0x55, I=0x49).
  - `read_hotkey_map(cfg_dir) -> {action: (modifiers, vk)}` reads every action's line
    (`#`/`;` comments, first occurrence of a key wins); a missing / unreadable /
    unparseable line falls back to **that action's** default, so the returned map always
    has an entry for every action. **Never raises** (logs a warning on a bad value).
  - `read_hotkey_config(cfg_dir) -> (modifiers, vk)` is the single-combo convenience
    view of the same file for the `toggle` action (default Ctrl+Alt+J). **Never raises**.
  - `parse_hotkey(spec) -> (modifiers, vk) | None` — pure parser. Splits on `+`, ORs the
    modifiers (`ctrl`/`control`, `alt`, `shift`, `win`/`windows`/`super`) and requires
    exactly one key (`_key_to_vk`: F1-F24, named keys like `space`/`enter`/arrows, or a
    single letter/digit). Returns `None` on empty / unknown / two keys / modifiers-only.
  - `format_hotkey(modifiers, vk) -> str` — renders a combo back to a readable spec
    (`"Ctrl+Alt+J"`, `"Ctrl+Shift+F12"`; unknown vks as `0xHH`) for log messages.
  - `load.py` calls `read_hotkey_map(_HERE)` in `plugin_start3` and registers one
    `GlobalHotkey` per action; the `_start()` log lines use `format_hotkey`.
- `GlobalHotkey(callback, *, modifiers=DEFAULT_MODIFIERS, vk=DEFAULT_VK)` with
  `.start() -> bool` (idempotent), `.stop()` (idempotent) and a `.registered` property.
- Runs a **message-only window** (`HWND_MESSAGE`) on a dedicated daemon thread
  (`NeutronRouteHotkey`) pumping a Win32 message loop; Windows posts `WM_HOTKEY` to the
  window and the loop invokes the callback.
- Constants: `HOTKEY_ID = 0x4E52`, `DEFAULT_MODIFIERS = MOD_CONTROL | MOD_ALT`,
  `DEFAULT_VK = 0x4A` (`J`), `WM_HOTKEY = 0x0312`, `WM_QUIT = 0x0012`, `IS_WINDOWS` flag,
  `HOTKEY_CFG_FILENAME = "hotkey.cfg"`, `HOTKEY_CFG_KEY = "hotkey"`, `HOTKEY_ACTIONS`.
  `HOTKEY_ID` is per-window, so registering several `GlobalHotkey` instances (one per
  action) with the same id is safe — each owns its own message-only window.
- **The callback runs on the hotkey thread** — callers must keep it thread-safe.
  NeutronRoute's `_toggle_panel` reads the panel reference and delegates to the panel's
  `_vis_lock`; it deliberately does **not** take `load._lock` (see the deadlock note in
  the `load.py` section).
- `stop()` unregisters the hotkey, destroys the message-only window, posts `WM_QUIT` and
  joins the thread. `_start()` destroys the window if `RegisterHotKey` fails (no leak);
  `RegisterClassExW` error 1410 (`ERROR_CLASS_ALREADY_EXISTS`) is tolerated on re-start.
- **Tests must never register a real hotkey**: patch `IS_WINDOWS`, `_user32` and
  `GlobalHotkey._start` (see `tests/test_neutron_hotkey.py`), and the `plugin` fixture
  patches `load.register_hotkey` with a `FakeHotkey`. The parser / `read_hotkey_map` /
  `read_hotkey_config` / `format_hotkey` are pure and tested directly (no Win32).

### `tests/` — unit tests (388, all passing)
- Files: `test_spansh_client.py`, `test_neutron_config.py`, `test_neutron_state.py`,
  `test_jump_range.py`, `test_overlay_panel.py`, `test_chat_commands.py`,
  `test_neutron_hotkey.py`, `test_load_orchestration.py`; `conftest.py` provides the
  fake `overlay` package and a `FakeHotkey` (patches `load.register_hotkey`).
- Cover `spansh_client` (fake `opener`), `neutron_state`, `jump_range`,
  `overlay_panel` (`build_payloads` is pure; plus `toggle()` / `hidden` show-hide
  semantics and `_effective_y` vertical centring), `neutron_hotkey` (lifecycle with the Win32 layer faked — **never** a real
  hotkey, plus the pure `parse_hotkey` / `_key_to_vk` / `format_hotkey` / `read_hotkey_map`
  / `read_hotkey_config` combo parsing and per-action `hotkey.cfg` fallback, and
  `TestPy313Compat` which re-imports the module in a subprocess with the
  Python-3.13-missing `ctypes.wintypes` attributes stripped — see the env-quirks
  note),
  `chat_commands`, and load.py orchestration
  (journal hooks, plot worker, autoplot thread incl. the guard-skip vs real-failure
  mapping, and the hotkey wiring: all five actions register on start / tear down on
  stop / `_toggle_panel` / yes-no-autoplot callback behaviour / `_set_autoplot`
  persist+arm+disarm / hidden carry-over across `prefs_changed` / combos read from
  `hotkey.cfg`).
- Patch `game_is_foreground` / `_journal_blocked_state` / `key_combo`; fake
  `win32clipboard` via `sys.modules`; fake the hotkey Win32 layer. **Never** real
  SendInput / clipboard / hotkey registration.
- Run with `py -3.13 -u -m pytest tests/` (3.13 = EDMC's bundled Python; see §4).

### `mockups/` — HTML design mockups
- Static browser mockups of the overlay panel, no build step. `mockup_v3.html` is
  the current one and mirrors the shipping code: geometry and colours copied from
  `overlay_panel.py`, all six states plus the GUARD badge, in-game placement and a
  colour/hotkey reference. `mockup_v2.html`, `mockup.html` and `panel_preview.html`
  are earlier concepts kept for history.
- `Eurocaps.ttf` (the real HUD font) is deliberately **not** committed — it is a
  third-party font from the EDMCModernOverlay install; the mockups fall back to a
  system font without it. `mockups/README.md` explains this and the overlay's
  drawing limits (no buttons / rounded corners / animation).

### `README.md` / `AGENTS.md` — docs
- Must explain every file and stay in sync with the code (rule #5).

### `LICENSE` — MIT license
- Standard MIT text, copyright holder **CaptMikeDK** (2026). The README's License
  section links to it; if the holder name ever changes, update both together.

---

## 3. Key contracts & invariants

- **EDMC hook signatures** (from `plug.py`): `journal_entry(cmdr, is_beta, system,
  station, dict(entry), dict(state))`; `dashboard_entry(cmdr, is_beta, dict(entry))`
  (3 args, may return an error string); `prefs_changed(cmdr, is_beta)`; also available:
  `journal_entry_cqc`, `notify_capidata`.
- **EDMC config API**: module-level `config` object with `get`, `get_str`, `get_int`,
  `get_bool`, `get_list`, `set`, `delete`, `save`, `begin_batch`/`end_batch`,
  `default_journal_dir`. **There is no `get_float`.** `set(key, value)` lowercases +
  strips the key, raises `TypeError` for values outside
  `(str, int, float, bool, list, dict, None)`, and **auto-saves when `_batch_depth ==
  0`** (so an explicit `config.save()` after `set` is redundant but harmless). Keys are
  flat.
- **Journal dir**: `config.get_str("journaldir")`, falling back to
  `config.default_journal_dir` (EDMultitool pattern).
- **`cmdr_changed`** resets ALL route state (active/jumps/index/origin/destination/
  totals/`seq += 1`/autoplot flags) and returns early.
- **Boost rules**: JetConeBoost sets boost if `> 1`; Synthesis FSD injection only if
  `boost <= 1.0`; FSDJump/CarrierJump/LoadGame/Died/Shutdown reset boost to 1.0
  (FSDJump also guardian-infers from `JumpDist`); NavRouteClear clears the game route.
- **Bootstrap**: scan newest ~15 journal files (newest first,
  `utf-8-sig`), take the last `FSDJump`/`Location`/`CarrierJump` with `StarSystem` +
  `StarPos`; then read `NavRoute.json` once (no retry at startup).
- **`_route_map_locate`**: index by case-insensitive name match, fallback to `StarPos`
  within 0.1 on each axis.
- **`game_route` summary shape**: `{current, destination:
  route[-1].StarSystem, jumps_remaining: max(0, len(route)-1-index), total_distance:
  round(sum(math.dist over StarPos from index), 2), jump_range}`.
- **Arrival** (`_neutron_arrived`): only advance if the landed system matches
  `jumps[index].system` (case-insensitive); on advance copy the next waypoint to the
  clipboard (if copy flag) and re-arm the autoplot thread (if autoplot flag); done →
  `status="ready"`, `message="ARRIVED AT DESTINATION"`.
- **Overlay shim**: `Overlay(server="127.0.0.1", port=None, args=None)` — plain
  `Overlay()` is valid. `send_message(msgid, text, color, x, y, ttl=4, size)`,
  `send_shape(shapeid, shape, color, fill, x, y, w, h, ttl, *, radius, thickness)`,
  `send_raw(payload)`. `_emit_payload` never raises.

---

## 4. Environment quirks (verified)

- **PowerShell**: no `&&` (use `;`). Write temp `.py` files instead of inline
  `python -c`.
- **ruff**: standalone CLI 0.17.6 only (`python -m ruff` fails). Always pass
  `--config "F:\Projects\pyproject.toml"`.
- **`git diff --no-index`** exits 1 on differences (expected, not an error).
- **`websearch` tool is broken** (HTTP 402). Use
  `python C:\Users\mkrho\.config\opencode\tools\ddg_search.py "query" [n]` or
  `webfetch` on known URLs.
- **Correct Python for verification is 3.13** — the version EDMC bundles. Invoke it
  as `py -3.13` (installed at
  `C:\Users\mkrho\AppData\Local\Python\pythoncore-3.13-64\python.exe`, pytest 9.2.0
  installed there). The bare `python` on PATH is **3.15.2** — do NOT use it for
  pytest / py_compile: 3.15 accepts things 3.13 rejects, which once let a broken
  import slip through to EDMC. Its `marshal`/`dis` also cannot load EDMC's 3.13
  `.pyc` files — read EDMC source from GitHub raw URLs instead. **3.13.17 is the
  last 3.13 release with a Windows binary** (PEP 719: 3.13 is security-fixes-only
  now — source-only releases until Oct 2028), so `py install --update 3.13` will
  always report up-to-date; EDMC itself bundles 3.13.11 (same minor series, so the
  stdlib surface matches).
- **EDMC bundles Python 3.13** (`python313.dll`), which is *older* than the dev
  machine's 3.15.2. Its `ctypes.wintypes` is missing attributes that newer CPython
  added — notably `HCURSOR` (also `HCONV`, `HCONVLIST`, `HDDEDATA`, `HDROP`,
  `HFILE`, `HRESULT`, `HSZ`). Referencing one of these at import time makes the
  **whole plugin fail to load** inside EDMC (seen in `EDMarketConnector.log`:
  `AttributeError: module 'ctypes.wintypes' has no attribute 'HCURSOR'`). Running
  the suite on 3.13 (rule #4) catches such mistakes directly; on top of that
  `neutron_hotkey.py` uses `wt.HANDLE` (layout-identical to every Win32 handle
  typedef) instead of
  `wt.HCURSOR`, and `tests/test_neutron_hotkey.py::TestPy313Compat` reproduces the
  3.13 environment in a subprocess to guard against regressions. **Before using any
  `ctypes.wintypes` attribute, confirm it exists on 3.13.**
- EDMC install: `C:\Program Files (x86)\EDMarketConnector` (`library.zip`, `plugins\`,
  `EDMarketConnector.exe`, `python313.dll`).
- **Overlay HUD font is Eurocaps** (the Elite Dangerous cockpit font), set globally via
  `EDMCModernOverlay\overlay_client\fonts\preferred_fonts.txt`. ModernOverlay resolves
  **one** font family for the whole overlay client (not a per-plugin setting), so this
  affects every plugin drawing through it. `Eurocaps.ttf` ships in that fonts dir; the
  marker file lists it first so it wins over the bundled Source Sans 3.
- Live journal folder: `C:\Users\mkrho\Saved Games\Frontier Developments\Elite
  Dangerous\`. `NavRoute.json` is read from there at startup.
- User CMDR `CaptMIKE`, anaconda. Game install
  `F:\SteamLibrary\steamapps\common\Elite Dangerous`.

---

## 5. Verification checklist (run before finishing)

```powershell
cd F:\Projects\NeutronRoute
ruff check . --config "F:\Projects\pyproject.toml"
py -3.13 -u -m pytest tests/
py -3.13 -m py_compile load.py neutron_config.py spansh_client.py neutron_state.py `
    jump_range.py overlay_panel.py chat_commands.py neutron_autoplot.py neutron_hotkey.py
```

All three must exit `0`. Quote the commands and their passing output in the final
response.