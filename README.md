# NeutronRoute

A lightweight [EDMC](https://github.com/EDMC/EDMarketConnector) plugin that brings
**Neutron Route** plotting to your screen — no OBS, no browser source, no local HTTP
server. It renders a compact route panel through the
[EDMCModernOverlay](https://github.com/EDMC/EDMCModernOverlay) overlay API, tracks a
**live jump range** from the journal + status feed, and can hand you a Spansh-plotted
neutron highway to ride.

It is a slim, standalone plugin with its own config namespace, no shared
ports and no shared state — it runs happily alongside other EDMC plugins.

![NeutronRoute panel design mockup v3 — every panel state in the Eurocaps HUD font](mockups/preview.png)

*The design mockup (v3): every panel state — OFF, IDLE, PLOTTING, NO ROUTE, ASK,
ACTIVE, GUARD, SENT — rendered in the real Eurocaps HUD font. The mockup lives in
[`mockups/`](mockups/) — open [`mockup_v3.html`](mockups/mockup_v3.html) in a
browser, or view it live at
<https://captmikedk.github.io/NeutronRoute/mockups/mockup_v3.html>.*

---

## Features

- **Neutron route panel** in the mockup-v2 visual language: a 400 px dark-glass box
  with an orange border, an orange title, a per-state status badge (IDLE / PLOTTING /
  ACTIVE / GUARD / NO ROUTE), a "next jump" box and an orange/cyan dot strip
  (six display states: off / idle / plotting / failed / ask / active, plus a
  guard-skipped variant of active). Long lines are word-wrapped to fit the box —
  the overlay draws text as-is (no wrap, no clip) at up to 12 pt Eurocaps, so the
  panel is wider than the original 300 px mockup and wraps its own text.
- **Left-centre placement** — the panel hugs the left margin and is **vertically
  centred** on your screen automatically. The centring is recomputed from the live
  box height every frame, so it stays centred across all six display states and on
  any monitor resolution (no fixed coordinate to maintain).
- **Live jump range** computed from your loadout plus the real-time fuel / cargo /
  vehicle feed (Status.json), including jet-cone and FSD-injection supercharges and
  Guardian FSD-booster inference.
- **Spansh plotting** — POST a route request, poll for the result, load the legs.
- **Auto-plot on long routes** (default: **on**) — when you plot a game route ≥
  `min_ly` (default 1000 ly), the plugin automatically starts the Spansh neutron
  route plot without the ask-first confirmation. Respects all plot guards (minimum
  distance, jump range, dismissed destinations) and prevents re-triggering on the
  same destination. Disable with `neutronroute_autoask = 0` if you prefer the
  ask-first prompt.
- **Ask-first prompt** — when the game already has a route plotted (but auto-plot
  is off or the route is below `min_ly`), the panel offers to plot a neutron route
  to the same destination; you confirm or dismiss in chat. It only appears when the
  route is actually plotable (at least the minimum distance and a live jump range),
  so it never offers a plot that would be rejected.
- **Guarded auto-plot** (optional, **off by default**) — synthesizes the keystroke /
  mouse sequence that plots the next leg in the galaxy map. Only fires when the game
  window is in the foreground and the journal says you are not docked / in a station.
  When a guard blocks the sequence the panel shows a yellow **GUARD** badge and an
  *AUTO-PLOT SKIPPED* line instead of a failure.
- **In-game chat commands** (`!nr …`) so you never have to alt-tab to the overlay.
- **Global hotkeys** — five system-wide bindings that work even while Elite
  Dangerous (or any other app) holds the keyboard focus:

  | Hotkey        | Action                                              |
  |---------------|-----------------------------------------------------|
  | `Ctrl+Alt+J`  | Show / hide the overlay panel                        |
  | `Ctrl+Alt+Y`  | Confirm the plot-route prompt (same as `!nr yes`)    |
  | `Ctrl+Alt+N`  | Dismiss the plot-route prompt (same as `!nr no`)     |
  | `Ctrl+Alt+U`  | Auto-plot **on** and arm the next leg                |
  | `Ctrl+Alt+I`  | Auto-plot **off** and disarm the next leg            |

  Registered system-wide through the Win32 `RegisterHotKey` API via `ctypes`: no
  third-party dependency, no visible window, no polling, no listening port. Every
  combo is **configurable** — edit `hotkey.cfg` next to `load.py` and restart
  EDMC; each line falls back to its default if the file is missing or the value is
  invalid. If a combination is already taken by another program the plugin simply
  runs without that hotkey (the others keep working).
- **Clipboard hand-off** — on arrival, the next waypoint is copied so you can paste it
  manually if auto-plot is off.

## Requirements

- **EDMarketConnector** (the plugin is loaded by EDMC; it uses EDMC's journal and
  dashboard feeds and its persistent config).
- **EDMCModernOverlay** installed alongside it. NeutronRoute imports the
  `EDMCOverlay.edmcoverlay.Overlay` shim from that plugin to draw on screen, so the
  panel only appears when ModernOverlay is running. (Without ModernOverlay on
  `sys.path` the plugin cannot render; journal tracking and chat parsing still work,
  but there is no on-screen panel.)
  - *Font:* the overlay HUD font is set to **Eurocaps** (the Elite Dangerous cockpit
    font) via ModernOverlay's `overlay_client/fonts/preferred_fonts.txt`. ModernOverlay
    resolves **one** font family for the whole overlay client, so this applies to every
    plugin that draws through it — it is not a per-plugin setting.
- **Windows** — the auto-plot feature uses Win32 `SendInput` and the clipboard. The
  rest of the plugin is cross-platform.
- **Elite Dangerous: Horizons** (neutron routes / FSD injections).

## Installation

NeutronRoute is developed at `F:\Projects\NeutronRoute` and deployed into EDMC's
plugin folder with a directory junction, so edits in the project are picked up on the
next EDMC restart without copying files:

```powershell
# one-time: create the junction (run in a normal PowerShell)
New-Item -ItemType Junction `
  -Path "$env:LOCALAPPDATA\EDMarketConnector\plugins\NeutronRoute" `
  -Target "F:\Projects\NeutronRoute"
```

Then restart EDMC. You should see **NeutronRoute** in EDMC's plugin list and, once
ModernOverlay is running, the panel appear at the left-centre of the screen.

> After changing `load.py` (or any module EDMC imports at startup), **restart EDMC** —
> Python does not hot-reload plugin code.

## Usage

Everything is driven from in-game chat. Send these as a **local** message (the plugin
reads the journal `SendText` event, which only the *local* commander's outgoing
messages produce):

| Command        | Effect                                                              |
|----------------|---------------------------------------------------------------------|
| `!nr plot`     | Plot a neutron route to the **current game-route destination**.      |
| `!nr yes`      | Confirm the ask-first prompt (same as `plot`).                       |
| `!nr no`       | Dismiss the ask-first prompt for this destination.                   |
| `!nr cancel`   | Cancel the active neutron route.                                     |
| `!nr status`   | Report the current route status.                                     |
| `!nr help`     | List the commands.                                                   |

> **Tip:** press **Ctrl+Alt+J** anywhere to hide or re-show the panel — handy for a
> clean screenshot or to get the overlay out of the way mid-jump. **Ctrl+Alt+Y** /
> **Ctrl+Alt+N** answer the plot prompt without alt-tabbing to chat, and
> **Ctrl+Alt+U** / **Ctrl+Alt+I** flip auto-plot on/off. These are system-wide
> hotkeys, so they work even while the game holds the keyboard focus. Prefer
> different combos? Edit `hotkey.cfg` (next to `load.py`) and restart EDMC.

Typical flow:

1. Plot a route in the game's galaxy map (as you normally would).
2. If the route is ≥ `min_ly` and **auto-plot long routes** is on (the default), the
   plugin automatically starts plotting the neutron route. Otherwise the panel asks:
   *"Plot a neutron route to `<dest>`?"*
3. Send `!nr yes` (or `!nr plot`) if prompted. Spansh is asked for a neutron highway
   and the legs load into the panel.
4. Fly the jumps. On each arrival the panel advances; with **auto-plot** on it also
   drives the galaxy map for you, or with **copy** on it puts the next waypoint on your
   clipboard.
5. `!nr cancel` to abandon, or just fly to the destination.

> **Chat visibility:** `!nr` commands are ordinary in-game chat messages, so other
> players in your current chat channel can see them. This is inherent to using the
> journal `SendText` feed and is the trade-off for not needing any overlay UI focus.

## Configuration

Open **EDMC → File → Settings → NeutronRoute**. Settings are stored in EDMC's config
under the `neutronroute_*` namespace (the prefix keeps them isolated from other
plugins' keys).

| Setting              | Key                        | Default | Meaning                                                        |
|----------------------|----------------------------|---------|----------------------------------------------------------------|
| Enabled              | `neutronroute_enabled`     | on      | Master switch. Off hides the panel and stops plotting.          |
| Minimum route (ly)   | `neutronroute_min_ly`      | 1000    | Refuse to plot routes shorter than this (Spansh needs distance).|
| Supercharge          | `neutronroute_supercharge` | 4       | Spansh supercharge multiplier: `4` or `6`.                      |
| Copy next waypoint   | `neutronroute_copy`        | on      | On arrival, copy the next system name to the clipboard.         |
| Auto-plot            | `neutronroute_autoplot`    | **off** | Drive the galaxy map with synthesized input (see caveats).      |
| Auto-plot long routes| `neutronroute_autoask`     | on      | Automatically plot a neutron route when the game route is ≥ min_ly. |
| Auto-plot delay (ms) | `neutronroute_autoplot_delay` | 400 | Pause between synthesized keystrokes.                          |
| Panel X / Y          | `neutronroute_panel_x/y`   | 24 / 24 | Panel anchor in **screen pixels**. X = left margin; Y = fallback anchor — the panel is **vertically centred** automatically whenever the screen height is known. |
| Show idle hint       | `neutronroute_show_idle`   | off     | Show a hint line when there is no route.                        |
| Route button X / Y   | `neutronroute_route_btn_x/y` | 62 / 93 | Galaxy-map **Route** button position, in **screen percent**.   |

Press **OK** in the settings dialog to save; EDMC calls `prefs_changed`, the plugin
re-reads its settings and repositions the panel.

The **global hotkeys** are configured separately, in a plain-text `hotkey.cfg` file
next to `load.py` (editable in any editor — it is not part of the EDMC dialog):

```ini
# Modifiers: ctrl, alt, shift, win — plus exactly ONE key:
# a letter, a digit, F1-F24, or a named key (space, enter, up, down, left, right, ...).

hotkey = Ctrl+Alt+J              # show / hide the panel
hotkey_yes = Ctrl+Alt+Y          # confirm the plot prompt (!nr yes)
hotkey_no = Ctrl+Alt+N           # dismiss the plot prompt (!nr no)
hotkey_autoplot_on = Ctrl+Alt+U  # auto-plot on + arm next leg
hotkey_autoplot_off = Ctrl+Alt+I # auto-plot off + disarm
```

Restart EDMC after changing it. If `hotkey.cfg` is missing, or a line is missing or
can't be parsed, that hotkey falls back to its default (shown above). Each hotkey
must be a distinct combination, or Windows will only honour the first one registered.

## How it works

```
 journal / Status.json          EDMC                     NeutronRoute
 ---------------------          ----                     ------------
  FSDJump/Location/...  ──▶  journal_entry()  ──▶  track current system,
  NavRoute / NavRouteClear       (per event)        game route, jump range,
                                                    route state, arrivals
  Loadout                  ──▶  journal_entry()  ──▶  live jump-range inputs
  Status.json              ──▶  dashboard_entry() ─▶  fuel / cargo / vehicle
  SendText (!nr …)         ──▶  journal_entry()  ──▶  chat command dispatch
                                                          │
                                                          ▼
                                          Spansh  ──▶  route legs loaded
                                                          │
                                                          ▼
                                     EDMCModernOverlay  ◀──  panel render
                                     (Overlay shim)          (text + jump strip)
```

- **No HTTP server, no port.** Everything goes through EDMC callbacks and the
  ModernOverlay `Overlay` shim; NeutronRoute binds nothing.
- The panel republishes on a ~3 s heartbeat because ModernOverlay payloads expire
  after their TTL. Tearing the plugin down clears every id it owns.
- Route state persists to `neutron_route.json` in the plugin folder so an in-progress
  highway survives an EDMC restart.
- The panel's visual design is documented in [`mockups/`](mockups/) — self-contained
  HTML pages showing every panel state; open `mockups/mockup_v3.html` for a faithful
  preview of the shipped panel.

## Caveats

- **Auto-plot on long routes fires automatically.** When you plot a game route ≥
  `min_ly`, the plugin immediately queries Spansh without asking. This is the
  default behaviour; disable it with `neutronroute_autoask = 0` if you prefer the
  ask-first prompt. The feature respects all plot guards (minimum distance, jump
  range, dismissed destinations) and will not re-trigger on the same destination.
- **Auto-plot uses synthesized input.** It moves your real keyboard/mouse focus into
  the game. It is guarded (foreground check + journal "not docked / not in station"
  check) and **off by default**, but while it runs do not touch input. Test it in a
  low-stakes session first.
- **The game has no keybind for "plot route"**, so auto-plot must click the galaxy-map
  Route button at a screen position. If your UI layout differs, adjust
  `neutronroute_route_btn_x/y`.
- **Jump range is only as good as the feed.** Fuel is trusted only while you are in
  your ship; cargo and fuel come from Status.json. A stale feed can make the range
  optimistic — the panel shows the live number so you can sanity-check it.

## Development

```powershell
# from F:\Projects\NeutronRoute
ruff check . --config "F:\Projects\pyproject.toml"   # lint
python -u -m pytest tests/                            # unit tests
python -m py_compile load.py neutron_config.py spansh_client.py `
    neutron_state.py jump_range.py overlay_panel.py `
    chat_commands.py neutron_autoplot.py neutron_hotkey.py  # syntax check
```

See **AGENTS.md** for the file-by-file map, the module contracts, and the rules to
follow when changing this code.

## License

Released under the [MIT License](LICENSE).

Neutron routing data comes from [Spansh](https://spansh.co.uk).

Made by **CaptMike** ([github.com/CaptMikeDK](https://github.com/CaptMikeDK)).