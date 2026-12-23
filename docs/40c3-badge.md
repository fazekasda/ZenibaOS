# Model Citizens • 40C3 badge proposal

A Tufty 2350 foreground app for meeting people in Hamburg. A passerby should be able to read a name, find a reason to say hello and, with permission, press a button. The badge works offline. Opening a destination on a phone may require connectivity.

## Visual design

The [40C3 invitation](https://www.ccc.de/en/updates/2026/40c3-model-citizens) asks participants to imagine new models for society. Here the wearer chooses what the model can reveal. The green triangular citizen on the name card becomes the escapee, the packet and the recipient of power in three games. It disappears when the wearer goes on a break. No tracking, scoring people or official credential graphics.

Follow the [official style guide](https://events.ccc.de/congress/2026/infos/styleguide/). On the 160 × 120 RGB565 canvas use #031202 behind #DFEED5 lettering, #75B54B for the citizen and #FAB93E for topics and stars. Convert to RGB565 once. Use Jersey 10 rasterized for the name and the firmware 5 × 7 font for plain labels. Keep the font license with distributed font assets. Ship horizontal runs for artwork and a reusable glyph atlas with the [drawing API](author-guide.md). Check glyph coverage before installation, including accents. Never silently substitute a different name.

| Logical rows | Name card |
| --- | --- |
| 0–19 | 40C3 at left, MODEL_CITIZENS at right |
| 20–49 | Citizen between two stars. Bob ±2 pixels at 8 updates/s and blink briefly every five seconds |
| 50–83 | Stationary name centered within 152 pixels. Fit by reducing size, then request a shorter handle if unreadable |
| 84–101 | One stationary topic, left aligned |
| 102–119 | A TOPIC, B GAMES, C HIDE aligned with buttons |

Motion off freezes idle artwork. No flashing. The [stock Tufty badge](https://github.com/pimoroni/tufty2350/blob/main/firmware/apps/badge/__init__.py) separates names and social details. Keep that separation and give each destination its own screen.

## Interaction

| Screen | Up / Down | A | B | C |
| --- | --- | --- | --- | --- |
| Name | First / second enabled contact | Next topic, wrapping | Open games | Hide |
| Contact | Previous / next, wrapping | Name | Name | Hide |
| Games | Previous / next game, wrapping | Name | Start selection | Hide |
| Escape the Model | Move up / down | Move left | Move right | Hide |
| Packet Runner | Move up / down one lane | Shield | Boost | Hide |
| Circuit Breaker | Previous / next row | Next column, wrapping | Rotate clockwise | Hide |
| Result | Ignore | Games | Next level or replay | Hide |
| Break | Ignore | Ignore | Ignore | Name |

With all seven enabled, Up opens Email and Down opens GitHub. From GitHub, Down continues through Signal, Discord, Telegram, Matrix, Instagram and Email. With one entry both arrows open it. With none, stay on the name. Never enter an empty carousel. An empty topic list hides the prompt and disables A on the name card.

Use single press events. C wins simultaneous presses. Ignore other ambiguous combinations. HOME belongs to ZenibaOS. Return to the name after 30 seconds of inactivity on contacts, the game picker and results. Allow 90 seconds of inactivity during play so visitors can think through a puzzle. On resume discard any contact or game and return to the name unless already on a break. A fresh launch shows the name. A wake press may be consumed by the OS. Check [display settings](display-settings.md) before wearing.

**Break** shows only the stationary, centered name. No labels, topic, character, timer or contact access. C restores the name card. This is a courtesy control anyone can release. Only enable contacts a visitor may see.

## Games

B opens a three-item picker with Escape the Model selected first. Show the selected game's goal and controls before starting. Keep A BACK, B PLAY and C HIDE visible in the picker. Consume the starting press so it cannot also move, boost or rotate. During play C immediately ends the run and enters name-only mode. Press C again to return to the badge. Never open contacts from a game.

Run one game at a time in the foreground. Share the palette, citizen artwork, input handling and result screen. Release the board and cancel timers on exit. Ignore callbacks left over from a previous round. Keep scores in memory for the current run only. Treat the durations below as playtest targets.

### 1. Escape the Model · 30–120 seconds

Collect the identity fragments and reach the city exit without being spotted. Start with a small teaching map, then generate progressively harder layouts with patrolling drones, visible camera cones, keys, doors and switches. Draw the next drone position and use hatching for watched tiles so visitors can plan a move.

Each legal move costs one turn. Resolve pickups and switches, advance patrols, then check detection before awarding an escape. Walls and locked doors consume no turn. A collected EMP charge automatically cancels the next detection and stuns the sensors for that turn. This leaves C available for privacy. Reward fewer moves and unused charges.

Validate generated levels with a bounded search that accounts for patrol phase, inventory and switches. Fall back to a known solvable map if generation exceeds its budget. Test blocked moves, crossing a drone's path, a detected exit, EMP consumption and a complete winning route.

### 2. Packet Runner · 20–90 seconds

Steer a packet through three horizontal lanes. Dodge firewalls and corrupted packets, collect bandwidth and build a multiplier with consecutive pickups. Spend bandwidth on a one-hit shield or a brief speed boost that increases points earned. An unshielded collision ends the run. Show distance, charge and multiplier on the result screen.

Increase speed gradually. Keep a reachable gap in every obstacle sequence, including during boost. Advance by elapsed time and test the full distance travelled between updates for collisions. When a frame is busy, skip the redraw and keep input responsive. Test lane bounds, empty charge, shield consumption, boost collisions and delayed frames. Measure playability on the badge before tuning maximum speed.

### 3. Circuit Breaker · 30–180 seconds

Restore power to every citizen before running out of moves. Start with a 4 × 4 board and progress to 6 × 6 with junctions, locked tiles and multiple sources. Up and Down wrap between rows. A advances the column and B rotates the selected tile by 90 degrees. Outline the cursor and mark powered wires with a bright continuous line.

Generate a connected solution, lock selected pieces and scramble the remaining tiles. Reject already solved boards. Set the move allowance high enough for a known clockwise solution. After each rotation, trace matching connectors from all sources. A locked tile costs no move. Check victory before declaring the last move spent. Test disconnected loops, multiple sources, locked tiles and a final-move win.

## One editable file

Copy the [example](40c3-badge.example.json) to `apps/citizen/settings.json` in the proposed app package on the [USB drive](usb-disk.md). Edit UTF-8 JSON, save and safely eject. The app reads it on launch. No desktop conversion, profile import, network, worker or hidden contact list. The file is readable over USB. Leave private values out entirely.

The name, topics and ordered contacts come only from this file. For a contact to appear, require a recognized service, literal boolean true for enabled and a valid nonempty payload. Reject duplicates. Skip malformed entries without printing their contents. Missing or invalid settings show a neutral setup prompt and no codes. Never reuse old data after a failed load.

| Service | Exact QR content supplied in payload |
| --- | --- |
| Email | mailto: followed by the address |
| GitHub | HTTPS profile URL on github.com |
| Signal | Share link copied from Signal, including the fragment |
| Discord | Configured HTTPS profile or invite URL |
| Telegram | HTTPS t.me link |
| Matrix | Full matrix.to user permalink including the fragment |
| Instagram | HTTPS profile URL on instagram.com or www.instagram.com |

No URL rewriting, shortening or automatic contact discovery. Display the service, enabled index and A BACK beside the symbol. Offer the badge for scanning away from faces in keeping with the [Congress photo rules](https://events.ccc.de/congress/2026/infos/fundamentals-and-faq/).

## Implementation and acceptance order

1. **Prove on-device QR generation first.** Test a pinned, license-compatible MicroPython encoder against the actual VM and heap. No documented app QR API. Generate one matrix at a time from the exact string, ECC M. Draw solid black runs on white, no animation, with the [four-module margin](https://www.qrcode.com/en/howto/code.html). For N modules use floor(120 / (N + 8)) logical pixels per module. Prefer at least three, validate two on hardware, reject smaller scales with a clear error. Never truncate a payload. Measure latency and Home responsiveness for the longest real link.
2. **Build the foreground package.** Add main.py, the display manifest, settings reader, reusable glyphs and citizen frames. Test empty, malformed and changed settings, unsupported glyphs, long names, zero/one/seven contacts, disabled entries and exact decoded payloads. Keep real settings outside source control.
3. **Build the picker and shared controls.** Test both wrap directions, start, replay, timeout, suspend and C from every screen. Confirm quiet mode suppresses all other input and timers. Check the first wake press.
4. **Implement each game separately.** Start with Escape the Model, then Packet Runner, then Circuit Breaker. Run the acceptance cases above with repeatable maps and input sequences. Cycle through all three games and a QR screen repeatedly, checking for retained memory, stray timers and unintended contact exposure.
5. **Qualify on a retail Tufty 2350.** Verify changes after USB eject without rebuilding. Read the name at two metres. Scan every enabled code with Android and iOS at 20–40 cm under dim and bright light, including off-axis. Check the destination with the wearer. Play each game through a win or loss and replay. Measure Packet Runner frame times and input response under load. Measure runtime at chosen brightness and confirm OS blanking settings. Record image and results separately from browser tests.
