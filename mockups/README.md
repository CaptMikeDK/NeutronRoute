# Design mockups

Static HTML mockups of the NeutronRoute overlay panel. Open them in any browser —
no build step, no server. They are also published live via GitHub Pages:
<https://captmikedk.github.io/NeutronRoute/mockups/mockup_v3.html>.
`preview_ingame.png` is a rendered capture of the in-game placement (right edge,
vertically centred) used on the repo front page.

| File | What it is |
| --- | --- |
| `mockup_v3.html` | **Current.** Faithful to the shipping code: every geometry value and colour copied from `overlay_panel.py` (PANEL_W 400, PAD 8, HEADER_H 20, LINE_H 22, NEXT_BOX_H 52, STRIP_H 16, AUTO_BOX_H 22, DOT_R 4), all panel states, in-game placement, colour/hotkey reference. |
| `mockup_v2.html` | Earlier concept (300 px, web fonts). The shipped panel widened it to 400 px for Eurocaps metrics. |
| `mockup.html` | First concept. |
| `panel_preview.html` | Early single-panel preview. |

## Note on the font

The live overlay renders in **Eurocaps** (the Elite Dangerous cockpit font), which
ships with the EDMCModernOverlay plugin. That font file is third-party and is
deliberately **not** committed here, so the mockups fall back to a system font
when opened. To see them in the real HUD font, place `Eurocaps.ttf` next to the
HTML files (the `@font-face` rule in `mockup_v3.html` picks it up automatically).

## Not the live panel

The overlay can only draw text, rectangles, circles and polylines — no buttons,
no rounded corners, no animation. The mockups show presentation flourishes
(glows, shadows, an animated spinner) that the real panel does not have;
interaction happens through chat commands (`!nr …`) and global hotkeys only.