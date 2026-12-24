# Model Citizens CTF for Tufty 2350

Design proposal, 22 December 2026. The parts it proposes have since been built: [install and play](ctf-install.md) and the [rehearsal guide](ctf-rehearsal.md) describe them as they are. The section below on what is available is the state at the research baseline. The research baseline is [3023c7a](https://github.com/fazekasda/ZenibaOS/tree/3023c7a). This page claims no retail results. The [interfaces and task table](ctf-interfaces.md) turn this design into separately reviewed changes.

## Can we run it at Congress?

The target is one or two nearby individuals. The badge hosts the game and remembers scores by public nickname. Every expert round interacts with a live badge service. All data is invented for the game. Only the displayed game endpoints are in scope. No other attendees, networks, credentials or traffic are part of play.

**Decide radio feasibility first.** The [40C3 NOC](https://events.ccc.de/congress/2026/infos/network/) asks participants to avoid private access points wherever possible. Resolve with the NOC whether the experiment warrants one before deployment. The page, read again on 22 December 2026, asks for the following from anyone who has no other choice:

| Rule on the page | For the [Tufty](https://shop.pimoroni.com/en-eu/products/tufty-2350) 2.4 GHz radio |
| --- | --- |
| Channels 1, 5, 9 or 13 at 20 MHz | One of the four, 20 MHz only |
| 802.11b disabled | No 802.11b rates offered or used |
| Data and beacon rates of at least 12 Mbit/s | Both checked with independent equipment |
| Beacon interval of 100 ms or more | At least 100 ms |
| One or two SSIDs per radio, no `40C3` prefix, no other well-known SSID | One distinctive SSID such as `ParcelDesk-7` |
| No high-gain antenna | The stock antenna |
| As little transmit power as possible, for example 6 dBm | The lowest practical setting |

Recheck the rules before use. Verify the actual behavior on an isolated bench with independent equipment. A selectable channel alone is insufficient. Leave the access point off if any requirement is unresolved.

**Stop on a violation.** If the hotspot violates a local regulation or venue rule, the wearer selects **Stop CTF** in Controls. Immediately close admissions and listeners, disable the hotspot, end both sessions and stop the worker. Clear the invitation and preserve confirmed scores. Verify that the access point is down and report any failure. Citizen remains usable. Do not switch modes or restart the game on reboot. Require an explicit restart after the issue is resolved.

## What is available

- [Hardware](hardware.md) includes an RP2350, RM2, 8 MB PSRAM and 16 MiB flash. The guest heap is far smaller. Keep pages small and stream static content. Measure alongside the largest Citizen game.
- [V1](author-guide.md) supports outbound worker HTTPS GET and [IPC](ipc.md). It cannot host this service through its supported API. The [native image evidence](network-native-reference.md) shows that the full experiment links an HTTP server but omits the radio binding, has a 92,240-byte GC heap and misses its flash reserve by 142,588 bytes. Build a measured feature subset with access point, DHCP and HTTP first. Omit portal detection, WebSockets and discovery. Add UDP only when needed. Station and hotspot modes are exclusive.
- [Citizen](citizen-app.md) already has name, contact, game and break screens. Select it as the boot foreground and an independent CTF worker as the boot worker. This occupies the only worker slot. Keep display and button code out of the worker. Use bounded asynchronous requests to the service `ctf`, one outstanding per view, with a visible unavailable state on timeout. No continuous status polling.

## Wearer workflow and configuration

1. Copy `apps/ctf/settings.json` over USB mass storage. Eject and reboot. The worker validates the whole document before starting a game. Boot into radio-off mode. Invalid settings show the field and reason in Controls and leave Citizen usable.
2. Open **CTF Controls** from the launcher. Inspect readiness, select mode and challenges, adjust points for a new season, preview the invitation, start or pause admissions, end either player's session, stop the entire CTF, and view scores. Require physical confirmation for season reset and access point start. Never expose administration over the player network.
3. Save through the worker and return to Citizen. An optional invitation in Citizen's Games menu uses the existing QR renderer, with a short readable alternative. Keep all existing games and contacts. Hide conceals the invitation and leaves the worker running. Only Controls or the OS stops it.
4. USB mode quiesces sessions and releases the radio before mounting. The computer can then edit the same file. On eject, reload the new file without merging stale in-memory edits.

Illustrative defaults, with a placeholder site address to replace before deployment. The complete examples are listed in [the settings file](ctf-settings.md):

```json
{
  "version": 1,
  "season": "hamburg-1",
  "mode": "offline",
  "site": "https://game.example/",
  "ssid": "ParcelDesk-7",
  "channel": 9,
  "maxPlayers": 2,
  "inbox": {"acceptMessages": true, "capacity": 50},
  "challenges": [
    {"id":"lease","points":10},
    {"id":"cache","points":10},
    {"id":"route","points":10},
    {"id":"relay","points":30},
    {"id":"ranges","points":30},
    {"id":"zones","points":30}
  ]
}
```

Use a bounded, versioned schema. Reject duplicate IDs, unsupported settings, invalid ranges, oversized input and unsafe links. Show unavailable challenges explicitly. Freeze scoring rules per season once points have been awarded. No executable expressions, answers or passwords in USB JSON.

**Required firmware work.** Add a narrow OS-mediated save operation scoped to the worker's settings file. Validate and serialize a complete replacement, preserve a recoverable prior copy, flush, replace and verify before reporting success. Recover interrupted FAT updates on boot and test power cuts at each step. Do not assume a FAT rename is power-safe. Serialize saves with USB entry, and refuse stale edits. Exercise flash pauses during live play. Use a separate bounded [private littlefs](volumes.md) service for scores, with no arbitrary guest file access.

## Six rounds to prototype

A fictional parcel has disappeared between citizen service desks. Each solution restores one part of its journey. Give a short hint and explain the networking principle after each solve. Generate per-session variants with exactly one answer and a reference solver.

| Phone round | What the player does in a normal browser | Lesson |
| --- | --- | --- |
| Lease Lost | Two fictional phones request leases together. Tap the four cards belonging to the missing parcel's phone in order, matching transaction IDs. | DHCP discovery, offer, request and acknowledgement |
| Yesterday's Address | Move a timeline past a DNS change. Choose which address a phone uses at delivery time from the cached answer, TTL and replacement record. State that the cache honors TTL exactly. | Why a correct DNS change can appear late |
| Wrong Platform | Pick the next desk for a destination address from three overlapping routes. Provide a visual prefix ruler and a default route. | Longest prefix wins, even when the default looks cheaper |

| Expert round | Live exchange with the badge | Completion |
| --- | --- | --- |
| Relay Desk | The badge sends a small numbered UDP parcel stream with deliberate duplicates, reordering and one omission. The player requests the missing sequence within the session. | Return the assembled dispatch. Allow replay for genuine packet loss. |
| Partial Delivery | A live HTTP resource changes edition mid-delivery. Fetch bounded ranges, track the edition with ETags and restart on a version change. | Return the coherent manifest from one edition. Implement only documented game routes and test standard client behavior. |
| Split Jurisdiction | A dedicated game endpoint on a displayed high UDP port serves a synthetic DNS hierarchy under `.example`. Follow referrals and aliases, then use a service record to reach the final badge endpoint. | Submit the session-specific receipt. All destinations stay on the badge. No forwarding or changes to the phone's resolver. |

Start with the HTTP round. The UDP rounds depend on a supported datagram API and a measured socket budget. Bound requests, replies and retries per player. Serve no third-party content. Stop cleanly on worker exit, sleep, USB and network failure. No live round is replaced by a downloadable trace.

## Play modes

**Hotspot.** Prefer the self-contained protected access point when it is verified and appropriate. Show a temporary join credential, then a short direct local HTTP URL and QR code. Tell players that the network has no internet. Test both phone platforms with cellular still enabled. Keep traffic local, use no upstream bridge, and demonstrate isolation between players before admitting unrelated devices.

**Phone.** When the wearer selects it, this mode uses a static HTTPS copy of the phone puzzles. Citizen shows the round's URL, with a public round seed in the fragment, as a QR code. The site needs no account, analytics or backend. Bundle all assets for play after loading. The phone displays the answer as a short sequence of badge buttons. The wearer opens the round's answer view, then the player enters the sequence. The worker checks it against the current player and seed, awards points once and reveals a flag. Keep nicknames off the website. This is casual scoring because anyone can inspect client-side puzzle logic. A static site alone cannot deliver the live expert rounds.

**Offline.** If the site is unreachable, use a compact Citizen view with the same puzzle facts on paged cards and button input. Keep this optional view separate from Controls. A single physical screen serializes submissions even when two players are thinking at once.

## Leave a message for the wearer

Anyone connected to the active badge hotspot can open **Leave a message** from the landing page, even when both game slots are occupied or new games are paused. No nickname, score or active game is required. The wearer can pause submissions in Controls independently of play. Stopping the CTF closes submissions. The external puzzle site never collects messages.

### Visitor experience

Offer a note and an optional contact field for an email address, handle, phone number or URL. Accept either field alone or both. Show the proposed limits of 280 UTF-8 bytes for the note and 120 for contact details. Explain before sending that the wearer keeps submissions on the badge until deletion, that they stay off the leaderboard and that local HTTP provides no end-to-end confidentiality. Suggest a public handle and discourage sensitive information. Require an explicit Send action.

Use a bounded POST body. Keep fields out of URLs, logs and analytics. Treat content as plain text, reject control characters except note line breaks and never open links automatically. Limit bursts per connection and globally. Deduplicate retries with a short-lived submission ID. Confirm delivery only after durable storage. If the mailbox is full, refuse new entries visibly and preserve existing messages. Never expose a web route to read, list or delete messages.

### Citizen notification and inbox

Show an envelope and unread count on the name card after delivery. No sender, contact or preview appears there. Do not interrupt a game or reveal notifications on the break screen. Refresh on return to the name card and on resume. While the card is visible, use one outstanding change request for the unread count, renewed on completion. Cancel it when leaving the card. Coalesce arrivals and never queue one event per message.

Open **Inbox** from Citizen's existing B menu alongside the games and the CTF invitation. Require a wearer PIN before revealing entries, because visitors can press the badge buttons. Use a separate OS-backed unlock check with bounded attempts and keep the PIN out of USB JSON. Up and Down browse newest first or scroll an open note. B opens an entry and marks it read only after display. A returns. Offer confirmed deletion from the entry. C immediately hides and locks. Also lock and clear displayed content on HOME, timeout or app switch.

### Storage and acceptance

Extend the OS storage work with a bounded private mailbox. Give the worker append access and Citizen authenticated, paged access to read, mark and delete. Keep message bodies out of the public CTF IPC service, USB drive, score records and player profiles. Preserve messages and read state across reboot, season reset and worker stop. Citizen must be able to read saved mail with the radio off. Capacity reductions must never discard entries.

Test a non-player submission with two games active, contact-only and anonymous notes, retries after a lost response, full storage, burst arrivals, reboot and deletion. Verify the count after each transition. Check that visitors cannot retrieve other submissions, that Hide and HOME conceal open mail and that returning from a game reveals only the updated count. Measure memory and responsiveness with two active players, one visitor submission and Citizen running.

## Individual scores and session ownership

Each player chooses a public nickname. Look up that nickname on return and show the existing progress. Anyone can claim a nickname under the honor system. Explain this before play and suggest a pseudonym. Trim whitespace, compare case-insensitively and prevent two simultaneous sessions for the same nickname. No accounts, PINs or device tracking.

There is no countdown, idle expiry or speed bonus. The wearer ends a selected session in Controls, which frees that slot. A dropped connection closes the socket and leaves the session available for reconnection. Network request deadlines still apply. Stopping the app, USB mode or power loss ends live play.

Persist one award per season, normalized nickname and challenge. Commit before acknowledging a solve and derive totals from the records. Retrying after a lost response returns the existing award. If storage fills, pause scoring and show the reason. Test reboot after an acknowledged solve and resumption under the same nickname.

## Public leaderboard

Tell players before they choose a nickname that their nickname and points will be public. Show the current season's leaderboard in Citizen's CTF view and on the badge-hosted game page without requiring a session. Keep the external static puzzle site independent of player records.

Rank players by total points, highest first. Equal scores share a rank, with nicknames listed alphabetically within each tie. Verify that a new award updates both views, a repeated submission adds no points and a reboot restores the same standings.

## Implementation order and exit criteria

1. **Feasibility in parallel with puzzle design.** Check venue constraints, verify radio controls, and measure a minimal server build against the project's flash reserve. Prove that a worker can handle two requests while Citizen runs. Record the board, firmware revision, heap low point, latency and shutdown behavior. If blocked, ship the phone and badge paths first.
2. **Shared game engine.** Build deterministic generators, answer checking, hint text and test vectors. Test one and two sessions, repeated submissions, stale sessions and cross-player mix-ups. Require identical outcomes from the browser and the badge for the same phone seed.
3. **Storage and lifecycle.** Implement settings saves, score storage, the private mailbox, wearer unlock, worker IPC and Controls. Test malformed USB edits, interruption during saves, storage full, reboot, worker restart and USB remount. Confirm no score reset from unrelated settings edits.
4. **Citizen and phone release.** Exercise the locked inbox and notification flow with fixture messages. Test foreground swaps, hidden mode, QR readability, existing games, an unavailable worker, no connectivity and a fresh phone browser. Have first-time players solve all three phone puzzles without developer tools.
5. **Live release.** Integrate radio ownership and teardown, DHCP, bounded HTTP, the visitor form and then UDP. Run the mailbox acceptance cases above. Run the relevant [network gates](network-implementation-plan.md) H01 to H03 before promoting the networking image. Test client loss, reconnect, slow requests, two active players, a third arrival, battery drain and repeated stop and start. Verify that the access point disappears after stop. Record separate evidence for the event radio profile.
6. **Rehearsal.** Run a complete session on a retail Tufty with iOS, Android and a laptop. Test ending one session while the other continues. Simulate a compliance stop and verify that no access point, listener, invitation or automatic restart remains. Separately rehearse offline play and score recovery by nickname. Keep a tested fallback image and preserve user files. Flash only on explicit maintainer request.
