# Profile page (SET08)

SET08 adds the Profile page to Settings: the wearer's name, organization, a contact line and a name for the badge. It also adds an opt-in switch that lets running apps read these fields. Everything stays on the badge. Sharing with apps is off until the wearer turns it on.

The page is [`zeniba_profile.py`](../experiment/setup/zeniba_profile.py), frozen into the U03 image and the candidate. `zeniba_prefs` attaches it on an ordinary boot as page 50, between Date & time and Boot apps (after Set clock in an image without the Date & time page). Recovery and USB disk mode never run it.

No badge has shown it. Everything below comes from the host fixture, the preview and the image audits.

## The page

| Row | Value | A | B |
| --- | --- | --- | --- |
| Name | up to 24 characters | Edit | Clear |
| Org | up to 24 characters | Edit | Clear |
| Contact | up to 40 characters, for example an e-mail address or a handle | Edit | Clear |
| Device | up to 16 characters | Edit | Clear |
| Share with apps | Off (default) or On | Switch | |

UP and DOWN move and wrap, C goes back to Settings and HOME to the launcher. A long value is cut with `..` on its row. The detail line under the list shows the selected field whole, on up to two lines. An empty field shows `-`.

- **Edit** opens the [SET02 keyboard](keyboard.md) with the saved text. Held UP, DOWN, A and C repeat while it is in front. Done saves the text with spaces at both ends removed. Done on an empty field clears it. HOME leaves at once if nothing was typed. After typing it asks first, and only B discards. Either way the saved text stays and the page says "Kept.".
- **Clear** needs two presses of B. The first one says "B again clears Name." in coral. Any other key cancels it.
- **Share with apps** On opens a question first. It says that apps you run can then read your name, org, contact and device name, that an app may keep a copy after you turn this off, and to share only with apps you trust. Only a fresh A shares. A held A, B, C and every other key leave it off. Off needs no question and takes effect at once.

Fields take printable ASCII only, which is what the keyboard can type. The device name is a label for the wearer. It is not a Wi-Fi hostname, and no field reaches the network service, `zeniba_wifi` or any other network code. An app the wearer allows to read the profile can send it wherever it likes, which is why sharing is off by default and the question says so.

## The settings

The fields are the `profile` section of the shared preference file `/zeniba/device.json` ([display settings](display-settings.md#the-preference-file)). They are written through `zeniba_device.Section`. The version stays 1, and a save keeps every other section and every field it does not know.

| Field | Values | Default |
| --- | --- | --- |
| `profile.n` | name, a str of 0-24 printable ASCII characters | `""` |
| `profile.o` | organization, 0-24 | `""` |
| `profile.c` | contact, 0-40 | `""` |
| `profile.d` | device name, 0-16 | `""` |
| `profile.s` | share with apps: `true`, `false` | `false` |

The keys are one letter to keep the file small. A saved profile takes about 45 bytes plus the text. The worst case is about 250 bytes, with every field full of characters JSON must escape. The file stays within its 2,048 bytes beside the other pages. A save that would pass that limit is refused with "Not saved", and nothing changes in the file or in use. A field that is too long, not a str or not printable ASCII reads as empty. Other fields keep their values.

A failed save changes nothing, and the page shows "Not saved:" with the error. The error names the field and never its text. A failed Off is the exception. Sharing stops for the rest of the boot and every snapshot is revoked, but the file still says On. The page then adds "Off until restart.".

## Privacy

- No log line, event, exception or error message holds the text of a field. A save is logged by the field names and lengths only, for example `profile saved: n (14 chars)`. The fixture checks every log line and shell event against synthetic values.
- The keyboard's text lives in its own buffer, zeroed on Done and on discard ([keyboard](keyboard.md#secrets)). The fields are not secret, so they are drawn in clear on the page.
- The Settings menu and the launcher show only how many fields are set and whether sharing is on.

## For app authors: `zeniba_wearer`

With sharing on, each running app gets a read-only snapshot of the profile as `zeniba_wearer` in its own module cache. The foreground and the worker each get their own copy, followed by `EV_WEARER` (`0x4220`). With sharing off, nothing is handed over and `import zeniba_wearer` raises `ImportError`, unless the package has a file of that name.

```python
EV_WEARER = 0x4220


def on_event(ctx, kind, arg):
    if kind == EV_WEARER:
        import zeniba_wearer as w

        if w.shared():
            draw_name(w.get("name"), w.get("org"))
        else:
            draw_name("", "")  # the wearer stopped sharing: forget what you showed
```

| Call | Result |
| --- | --- |
| `shared()` | `True` while the wearer shares the profile with apps |
| `get(field)` | The field's text: `"name"`, `"org"`, `"contact"` or `"device"`. `""` when it is not set, the field is unknown or sharing is off. |
| `profile()` | A new dict of the four fields, or `{}` while sharing is off. Changing it changes nothing else. |
| `EV_WEARER` | `0x4220`, the event's kind |

| `EV_WEARER` argument | When |
| --- | --- |
| `1` | The app got the snapshot (sharing was already on when it started, or the wearer turned it on), or the wearer changed a field |
| `0` | The wearer turned sharing off, or a reset cleared the profile. `shared()` is now `False` and every field reads `""`. |

Read the fields again on each `EV_WEARER`. The object stays the same for the whole run, and the system replaces the snapshot inside it. If the event queue is full when the system posts, the event is posted again on a later pass of the shell's loop. An app that keeps an object it imported sees each change and the revocation. An app that copied the text into its own variables keeps that copy. The question screen tells the wearer this.

The rules for the snapshot:

- **Per generation.** A new instance gets a new object. This covers a new foreground, a new worker, the wake from Sleep and a reboot. An instance that started while sharing was off gets nothing until the wearer turns it on.
- **Isolated.** Each object and its class are compiled per hand-over into a globals dict of their own, which holds only that app's snapshot. Nothing in it refers to the settings, the writer or the shell. If an app changes its object, its class, the dict `profile()` returns or the globals it can reach from a method, nothing changes in the other slot, in the settings or in the file.
- **Revocable.** Off and `reset()` empty every snapshot handed out, before the next loop pass. Then `EV_WEARER` with 0 follows.
- **Read-only.** Apps cannot write the profile. Only the Profile page and `reset()` can.

How it is delivered: the shell's `step` hook stores one entry in a slot's module cache, once per generation, when that slot's phase is running or held. It does what U04's `zeniba_net` hand-over does for the worker ([author guide](author-guide.md#the-network-workers)). Later changes replace one list item inside the object, so a worker running on core 1 never sees the cache dict resized.

`zeniba_wearer` and `EV_WEARER` are separate from SET09B's local-time copy (`zeniba_time`, `EV_LOCALTIME` `0x4210`). The fixture checks that `0x4220` is not used by the shell's events, the network events or `EV_LOCALTIME`.

## For later tasks (SET10)

| Call | Effect |
| --- | --- |
| `zeniba_profile.reset(sh)` | Removes the `profile` section, so every field is empty and sharing is off. It empties every snapshot handed to apps, and each app gets `EV_WEARER` with 0. |

It raises `OSError` or `ValueError` like `zeniba_device.Section.reset()`, with the file unchanged. Even then it revokes the snapshots and turns sharing off until the next boot. Reset preferences on the [System page](system-page.md#reset-preferences) calls it first, before `zeniba_display.reset()`, `zeniba_power_page.reset()` and `zeniba_time_page.reset()`.

`zeniba_profile.stop_sharing(sh)` is the page's Off. It saves `s=False`, then turns sharing off in use and revokes, even if the save failed. It returns `(good, message)`.

## Tests

`nix build .#checks.x86_64-linux.setup-host-tests` runs [`profile.py`](../experiment/setup/test/profile.py) and its mutants after the Power page's fixture, on the U03 image's modules. The apps are real packages that the loader runs in both slots. A foreground and a worker record each `EV_WEARER` and what they read, and a third app tries to tamper with its copy.

- page: order 50 after Set clock; no file means empty fields, sharing off, no write and no `zeniba_wearer` in either slot; the wrap; C and HOME
- long values: a 24-character name and a 40-character contact are cut on their rows and shown whole in the detail. Every frame passes the console rules: inside the panel, at most 26 columns, no overlap, contrast 4.5:1.
- bad sections: too long, not a str, a control character, non-ASCII, not a section
- edits with real key presses: save beside the `display`, `time` and an unknown section; all four fields; a reboot; discard after typing; HOME with nothing typed; the same text writes nothing; spaces trimmed; the 25th character refused; an empty Done clears
- clear: one B does not clear, a move disarms, B twice clears, B on an empty field does nothing
- failures: a refused write, a file that would pass 2,048 bytes (the other section stays whole), a malformed file read as empty and replaced on save
- sharing: the question; B and a held A keep it off; a fresh A shares. Both slots get their own facade and class, and the globals hold only the cell. `EV_WEARER` is a code of its own. A change reaches both apps with one event each. Off revokes before the next step and posts 0. A new app while off gets nothing. On again gives a new facade. A reboot gives both apps a snapshot again.
- isolation: an app that rewrites the dict from `profile()`, its globals, its class and its object changes nothing for the worker, the settings or the file
- a full event queue: the event is posted again later
- `reset()`: the section goes, other sections stay, revocation is immediate. A failed Off and a failed `reset()` both leave sharing off.
- no log line or shell event holds a field's text

[`candidate.py`](../experiment/candidate/test/candidate.py) adds a case with U02 and U04 attached. Both apps of a boot get `zeniba_wearer`, beside the worker's `zeniba_net`. The new instances after Sleep get new objects. Off empties both, and the network service is untouched. [`console.py`](../experiment/candidate/test/console.py) checks the page and the question, and `nix build .#ui-preview` and `nix build .#keyboard-preview` draw them.

| Mutant | Must fail |
| --- | --- |
| the page moves in the menu | Profile is page 50, after Set clock |
| a name over its limit is accepted from the file | a name over its limit reads as empty |
| a control character is accepted from the file | a field with a control character reads as empty |
| the keyboard ignores the field's limit | the 25th character of a name is refused |
| spaces around a name are kept | spaces around a name are dropped |
| one B clears | one B does not clear |
| a long value is drawn whole on its row | a long value is cut on its row |
| the log holds a field's text | the log names the field and its length |
| sharing defaults on | no file: sharing off and apps get nothing |
| sharing turns on without the question | A on Share asks first |
| a held A answers the question | a held A does not turn sharing on |
| with sharing off a new app gets an empty facade | with sharing off no app gets zeniba_wearer |
| the worker gets nothing | the worker gets the snapshot too |
| no EV_WEARER is posted | the foreground gets EV_WEARER and reads the snapshot |
| a change does not reach a facade already handed | a change reaches running apps |
| a full queue loses the event | a full queue gets the event on a later step |
| the facade runs in the module's globals | the facade's globals hold its cell and nothing else |
| profile() hands out the snapshot itself | a dict from profile() is a copy |
| both slots share one snapshot | the meddling reaches no other app |
| Off waits for the next step | Off is revoked at once, before the next step |
| a failed Off keeps sharing | a failed Off still stops sharing |
| reset() keeps the section | reset() removes the profile section |
| reset() does not revoke | reset() revokes the snapshots at once |
| a failed reset() keeps sharing | and a failed reset() leaves sharing off |

The candidate fixture adds "a new generation keeps the old facade", which must fail "after Sleep the new apps get zeniba_wearer".

## What still needs a badge

Not run on a retail badge, and nothing was flashed. With the [V1 bench procedure](v1-bench.md):

1. Type a 24-character name and a 40-character contact on the keyboard. Time them, and read the page and the detail line at arm's length.
2. Turn sharing on with the clock and a worker running. Check that both get `EV_WEARER`, then edit a field and turn sharing off. Watch for a stall of the worker's HTTPS transfer during the hand-over, which compiles the small facade on core 0.
3. Turn sharing on, Sleep, wake, and check that the new instances get the profile.
4. Pull power during a save and check that the file keeps either the old or the new profile and every other section.
5. Check that `exec()` and function `__globals__` behave on the badge's MicroPython build as on the unix port. The isolation relies on them.
