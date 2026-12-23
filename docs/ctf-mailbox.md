# CTF mailbox (CTF06)

Visitors of the [Model Citizens CTF](ctf.md) can leave the wearer a note and a contact. The worker of the package `ctf` stores them through [`zeniba_ctfstore`](../experiment/ctf/zeniba_ctfstore.py). The wearer reads them in Citizen through [`zeniba_mailbox`](../experiment/ctf/zeniba_mailbox.py), after entering a PIN. Both modules are shell extensions, frozen only into the image `tufty2350-ctf`. The [CTF store](ctf-store.md) page describes that image, the hand-over of the objects and the queue between the cores.

The [CTF interfaces](ctf-interfaces.md#frozen-services) are the contract. This page describes how the modules meet it.

Everything here was tested on the host. Nothing has run on a badge.

## The worker's side

Two calls of `zeniba_ctfstore` make numbered requests like the others, and `result(n)` returns their value or raises their error.

| Call | Value |
| --- | --- |
| `mail_limit(accept, capacity)` | `None`. `accept` is a boolean, `capacity` 1 to 50. |
| `mail_append(note, contact, sub)` | `True` when the message is on flash, `False` if this submission is stored already or was |

A new worker accepts nothing until its first `mail_limit()`. The limits belong to one instance and are not saved. A worker that forgets the call loses no message silently, because each `mail_append` is refused.

| Error of `mail_append` | Raised by | Meaning |
| --- | --- | --- |
| `EINVAL` | The call | The note has more than 280 bytes in UTF-8 or the contact more than 120, one of them has a control character, both are blank, the text is no valid UTF-8, or `sub` is not 16 hex digits |
| `EACCES` | `result(n)` | Messages are paused, or no `mail_limit()` was made |
| `ENOSPC` | `result(n)` | The mailbox is full, or the volume has fewer than 8 free blocks (32 KiB) |
| `EIO` | `result(n)` | The mailbox is damaged or a write failed. After a write the message may be stored. Send it again with the same `sub`. |

The store looks for `sub` before it looks at the limits. A visitor who repeats a stored message therefore gets `False` also while messages are paused or the mailbox is full. The last 16 submissions of deleted messages are remembered as well. Capital hex digits are the same ID as small ones.

The only control character allowed is the line feed in a note. Browsers send a line break in a form as CR LF, so the [form handler](ctf-web.md#messages) turns that into LF first, or every note of two lines would be `EINVAL`.

The object has no call that reads, lists or deletes a message.

## Citizen's side

The foreground of the package folder `citizen` gets one object as `zeniba_mailbox` after its `start()`, and then `EV_STORE` (`0x4230`) with 0. No other package and no worker gets it. Its calls run at once, on core 0. The [contract](ctf-interfaces.md#zeniba_mailbox-for-the-foreground-of-the-package-citizen) lists them.

| Error | Meaning |
| --- | --- |
| `EINVAL` | An argument is malformed. A PIN that has fewer than 4 or more than 8 letters or another letter than `U`, `D`, `A` and `B` is no attempt. |
| `EACCES` | The inbox is locked. `list`, `read`, `mark` and `delete` raise it. |
| `EPERM` | `unlock()` without a PIN set |
| `ENOENT` | There is no message with this number |
| `ENODEV` | The private volume is not mounted, or memory ran out while V1 looked for it |
| `EIO` | A record is damaged or a write failed. Read again. |
| `MemoryError` | Memory ran out before anything was written. Call again. |

The store accepts every character except control characters, so a note can contain U+2028 or marks that change the writing direction. Citizen cannot import `zeniba_ui`, because an app sees no frozen module. So Citizen's [inbox](ctf-citizen.md#the-inbox) splits a note at its line feeds and replaces every character outside 0x20 to 0x7E before it draws one.

`EV_MAIL` (`0x4231`) carries 0 and not the count. It is posted only while Citizen runs. If it was held or its queue was full, the notice comes later. If the count cannot be read the notice comes too, once, and `unread()` then raises the reason. Citizen should call `watch()` again only with a count that it has read.

Citizen can work with the CTF worker stopped and the network off.

### The unlock

`unlock()` opens the inbox for its own instance. The 60 seconds start again with each `list`, `read`, `mark` and `delete`. `unread()`, `has_pin()` and `watch()` do not count, because the envelope calls them while nobody reads. A failed `unlock()` also ends an open one.

HOME locks the inbox where the shell handles it, before the launcher opens. If HOME and A arrive together and the launcher has Citizen's row selected, it resumes Citizen in the same pass of the shell loop, and the inbox is locked by then. The resumed app gets `EACCES` on its first event. After every pass a hook looks at the foreground too. It locks the inbox when the instance is held, stopping or gone, or when the time is up. HOME is the only way in which the shell holds an app, so no other press holds and resumes Citizen between two passes. A second hook locks the object at every end of an instance, also inside a launch. Sleep and USB disk mode stop the instance first.

This stops visitors who press buttons. It is no barrier against a hostile app, like the rest of V1.

## The PIN

The Settings page **Citizen inbox** (row 70, only in this image) sets, changes and resets the PIN. The wearer enters it with UP, DOWN, A and B, and C ends the entry. The screen shows a star for each press.

- A new PIN is entered twice.
- A change asks for the old PIN first. That attempt counts like one in Citizen, and both share the lockout.
- A reset is for a forgotten PIN. It deletes the PIN and every message after a confirmation, in one commit. It also repairs a damaged index.
- After an error the page cannot tell whether the change is on flash. When a changed PIN was being saved it says `Failed. Try the old and the new PIN.`, and for a first PIN `Failed. Try the new PIN.`
- The page forgets what was entered when it closes and after 60 seconds without a press.

The badge writes the count of attempts to flash before it tells the result, for the right PIN too, and clears it in a second commit after the right one. The fifth wrong PIN in a row starts 5 minutes in which every attempt returns the milliseconds left. After them the count starts again.

The count stays 5 on flash until the next attempt. A restart starts the 5 minutes again as long as it is there, also if the first 5 minutes were over.

### What the PIN protects

The PIN keeps a visitor who holds the badge from reading mail with the buttons. It does not protect the flash:

- Messages are stored as plain text. Whoever reads the flash chip, or runs code over the USB console, reads them without a PIN.
- The badge stores a random salt and a SHA-256 hash of salt and PIN. There are only 87,296 possible PINs, so whoever has the hash finds the PIN at once. Do not use a PIN that matters elsewhere.
- Deleted text can stay on the flash chip until littlefs uses its block again.
- Until a PIN is set, anyone who holds the badge can set one. The wearer should set it before accepting messages.
- Anyone who holds the badge can reset the PIN and delete the mail, but not read it. Whoever sets a PIN after a reset can read the messages that arrive later.

No log line, event, IPC message, score record or file on the USB volume contains text, contact, PIN or hash. A failed request is logged with its name and error number only.

## On flash

The mailbox is in `/zeniba/mail/` on the private littlefs volume:

| File | Content |
| --- | --- |
| `index` | A CRC-32 and a JSON list: the next message number, for each message its number, whether it is unread, its parts, the CRC-32 of its file and its submission ID, then the last 16 submission IDs of deleted messages, then the PIN's salt, hash and count |
| `m-<number>` | One message: the contact, a line feed and the note, at most 401 bytes |

A message exists when the index names it. Every change is one commit of the index, which is written to `index.new` and renamed. An append writes the message's file first. A deletion and a reset remove the files afterwards. Message numbers are never used again, except after a reset of a damaged index.

One file for all messages would have 20 KB and would need that much of the heap for every change. The index of 50 messages had 2,618 bytes in the test.

A cut or failure can leave a file that the index does not name. It is no message. The next deletion or reset removes it, and so does the first append after a boot. Until then the text is still on the volume. This also holds for a reset that is cut after its commit: the mailbox is empty, but up to 50 files wait to be removed.

An index that is damaged or cannot be read is `EIO` for every call, and so are message files without an index. Neither is taken for an empty mailbox. A message whose own file is damaged is `EIO` for `read()` and can be deleted, and the others are not affected.

Every file is opened twice and every listing is compared with a second one, for the reason given in the [CTF store](ctf-store.md#scores).

### How much is written

Counted on the fake flash.

| Operation | Sector erases | Program calls |
| --- | --- | --- |
| Append, average of 50 messages of 400 bytes | 1.86 | 7.8 |
| Mark as read, with 50 messages | 1 | 6 |
| Delete, with 50 messages | 1 | 7 |
| Wrong PIN, with 50 messages | 1 | 6 |
| Right PIN, with 50 messages | 4 | 12 |
| A repeated submission, a refused message, a read | 0 | 0 |

## Tests

They are part of `nix build .#checks.x86_64-linux.ctf-store-tests`, each with its planted defects.

| Fixture | Shows |
| --- | --- |
| [`mail.py`](../experiment/ctf/test/mail.py) | Limits, repeats, a burst, a full mailbox, malformed text, the count after every change, reboots, a season reset and a stopped worker, the PIN, the lockout with a restart and a clock that goes round, the unlock, the notice, damaged records, and where the text is found on the simulated flash and in the log |
| [`mailcuts.py`](../experiment/ctf/test/mailcuts.py) | A power cut before and half way into every erase and program of an append, a mark, a deletion, a PIN change, a counted attempt and a full reset, and the flash service refusing it. The next boot has the old or the new state, or the counted attempt, and the same call again ends in the new one. Also one failed read at every read, and 1 to 12 free blocks. |
| [`mailshell.py`](../experiment/ctf/test/mailshell.py) | The real shell with real packages: who gets the object, every end of an unlock, HOME with a full event queue, a visitor's names for pages and seasons, and the Settings page worked with the buttons |
| [`mailmem.py`](../experiment/ctf/test/mailmem.py) | Every single allocation of an append, a mark, a deletion, an unlock, a PIN change and a reset fails, alone or with all later ones |

## Open on a badge

- How long core 0 stands still for an append and an unlock with 50 messages stored
- The heap that is left with 50 messages, Citizen in front and the CTF worker running
- A real power cut during an append and during an attempt
- Whether the page and the PIN are easy to use with the badge on a lanyard
