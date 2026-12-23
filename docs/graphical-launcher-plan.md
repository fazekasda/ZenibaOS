# Graphical Home for Tufty 2350

Design and implementation plan against upstream main at a005083. Scope covers Home and launcher icons. Keep the existing boot, recovery, USB, app and settings screens and their behavior. No retail observations yet.

## Design decisions

Use a 3 × 2 grid with a single selected name. Keep the stepped ZenibaOS Z, fixed title and key rails, and ZenibaOS controls. Give Home a 40C3 dark green background. Fill pages continuously in existing package order, followed by system actions in registration order. With four packages installed and seven tools, page one ends with Processes and Settings. Page two has five tools. Never reserve a slot for a missing package.

## Evidence and tradeoffs

- Pimoroni's [Tufty 2350 v3.1.1 menu](https://github.com/pimoroni/tufty2350/blob/v3.1.1/firmware/apps/menu/__init__.py) moves horizontally with A/C, vertically with Up/Down and launches with B. Its [app renderer](https://github.com/pimoroni/tufty2350/blob/v3.1.1/firmware/apps/menu/app.py) pages six at a time, labels the selected item, shows page marks and falls back to a [24 × 24 PNG](https://github.com/pimoroni/tufty2350/blob/v3.1.1/firmware/apps/menu/default_icon.png). Keep that visual hierarchy. The stock 48-pixel row pitch would crowd out ZenibaOS status and actions.
- The [console layout](console-design.md) currently leaves 70 pixels between status and details. Moving status into a panel recovers ten pixels for artwork. With six pixels per character, a 52-pixel tile fits only eight characters before padding. A shared label keeps “Storage and recovery” readable without scrolling. Keep the 5 × 7 firmware font for live text.
- [Carbon icon guidance](https://carbondesignsystem.com/elements/icons/usage/) supports consistent artwork sizes including 24 px. Draw directly on the logical pixel grid. Use distinct silhouettes, align strokes to whole pixels and inspect at native size. [W3C guidance on color](https://www.w3.org/WAI/WCAG22/Understanding/use-of-color.html) motivates a shaped focus marker and explicit state words. These are design principles to test on the badge.
- Use the [40C3 style guide](https://events.ccc.de/congress/2026/infos/styleguide/) dark #031202, cream #DFEED5, green #75B54B and amber #FAB93E. Use a deeper green rail, cream labels, green art and amber key caps. Keep the stepped Z and inverse selection geometry. Check final RGB565 colors, especially adjacent greens.

## Frame proposal

| Logical y | Content |
| --- | --- |
| 0–11 | Stepped Z, ZenibaOS, HOME INFO, page count (1/2) |
| 12–91 | Two 40 px rows. Centers at x 28, 80, 132 and y 32, 72. Center 24 × 24 art in each cell. |
| 92–108 | Selected name and capability on line one, short action, warning or panel hint on line two |
| 109–119 | Contextual A/B/C hints, including RESUME and BUSY |

Up moves back one item and Down advances one, wrapping across the whole catalog. Derive the page from the selected index. Skip empty cells. Keep A for open, resume or system action, B for worker and C for rescan. Preserve selection by package folder or registration on rescan and return. Keep held-instance checks, busy refusals, confirmations and invalid package reasons. Derive actions from discovered capabilities. At the baseline CTF Controls has a worker but no main.py despite the planned foreground in the design docs.

## Icon brief

| Entry | Recognizable shape |
| --- | --- |
| Model Citizens | Triangular Citizen with two eyes and a star |
| Clock | Round dial with two heavy hands |
| CTF Controls | Flag on a stepped hill |
| Minutely | Download arrow wrapped in a partial timer ring |
| Processes | Three offset task bars with a play marker |
| Settings | Two sliders with offset square knobs |
| Files | Tabbed open folder |
| Screen off | Blank monitor with a small standby light |
| Sleep | Crescent moon and star |
| USB disk mode | USB plug with two contact holes |
| Storage and recovery | Drive with a raised repair wrench |

Also draw generic foreground, worker and combined icons. Use a separate warning mark for unusable entries. A broken image alone must never mark an app unusable. Keep action text independent of artwork.

## Focus and status

Hand-draw pixel objects with occasional stars. Reserve the Citizen character for Model Citizens. Keep a stepped cream frame with an amber pointer stationary. Bounce the selected artwork once on movement. Proposed offsets are 0, −2, −1, 0 pixels over 120 ms. Use nonblocking deadlines, cancel on new input and never replay on status updates. Motion off snaps directly to rest. Citizen currently has an app-local preference. Propose a separate persisted Home motion toggle in Display settings, independent of installed apps.

Move worker, network, full selected-item details and notices into a separate panel. Proposed shortcut is a fresh HOME press on the grid, with HOME again to close and Up/Down to scroll. Handle it before the shell strips HOME from launcher input. Preserve the app-to-Home transition, wake consumption and extension handling. Keep selection and page on return. Show brief action feedback inline. Open the panel automatically for launch failures so the explanation cannot be missed. Consume dismissal without triggering another action.

## Icon delivery

Allow optional package art at assets/icon.bin. Propose a versioned header and fixed 24 × 24 four-bit indexed pixels (288 bytes of pixel data, transparent index zero, firmware palette). Provide a host PNG converter with pinned inputs. Bound the read, reject unsupported headers and wrong lengths, and fall back on any read error. Never import an app to draw it. Load only visible icons on page change, invalidate on rescan and keep redraws free of filesystem access. Freeze system and fallback art with the shell. Preserve the existing single-file Clock install with generic art when its optional asset is absent.

## Delivery order and acceptance

1. **Prove the layout.** Extend the existing candidate preview fixtures with both pages, the status panel, motion frames, selected and unselected art, worker-only, held, busy, incompatible and long-error examples. Inspect logical 160 × 120 and doubled 320 × 240 output. Confirm the pointer, page, selected name and actions survive grayscale and clipping checks.
2. **Build the icon set and loader.** Draw all eleven icons and fallbacks. Test deterministic conversion, pixel bounds, corrupt, missing, oversized and unreadable files, and removal during rescan. Verify distribution copies package icons. Document the optional file in the package and author guides.
3. **Integrate Home.** Keep drawing primitives in experiment/launcher/zeniba_ui.py free of I/O. Put pagination, icon lifetime and notice handling in zeniba_shell.py or a frozen helper. Map tools by registration identity. Retain the existing action dispatch. Keep recovery and exclusive disk mode independent of package art.
4. **Verify behavior.** Exercise 0, 1, 5, 6, 7 and many installed packages plus tools, both wrap directions, rapid taps, motion disabled across reboot, panel entry and return, a partial last page, removal, duplicate labels, rescan, Home/resume, worker busy and failed starts. Verify every tool remains reachable and a failure can be read and dismissed safely. Update launcher and console docs, host tests and preview assertions. Run nix build .#ui-preview, nix build and nix flake check in the locked environment.
5. **Qualify on retail Tufty 2350 after explicit flash authorization.** Record image and board, inspect glare and low brightness, distinguish Clock from Minutely and Screen off from Sleep, and try navigation without coaching. Compare page-turn latency, peak memory and worker progress with the list launcher while a foreground is held. Record findings separately from host previews.
