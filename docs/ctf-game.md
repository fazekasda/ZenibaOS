# CTF game rules

[`apps/ctf/game.py`](../apps/ctf/game.py) holds the sessions, awards and ranking of the Model Citizens CTF. The [interface](ctf-interfaces.md#gamepy) defines its calls. This page adds what the worker that calls it needs to know. Nothing here has run on a badge.

## Errors

Input from a player never raises, whatever its type. The first rule that applies gives the code:

| Code | When |
| --- | --- |
| `sid` | The session ID is not that of a running session |
| `off` | The challenge is unknown or not selected, or it is a live round and the mode is not `hotspot` |
| `args` | `kind` does not fit the challenge, or `value` has the wrong type: `code` takes a string, `pick` a list or tuple of plain integers and `solved` a plain integer. For `board`: a negative number or no plain integer. |
| `nick`, `taken`, `full` | From `join`, checked in this order. `full` means that all session slots are in use, not that the store is full. |

`busy` means that an award for this nickname and challenge waits for the store. A code or pick of the right type and the wrong length is `wrong` and counts as an attempt. Malformed input does not count.

`seed()` returns an integer, and an error as a string. The game does not know which live rounds an image contains. The worker refuses the missing ones itself.

## The clock

`now_ms` is `time.ticks_ms()`, and the game does not check it. The game assumes that it counts up in milliseconds and wraps at 2^30 or a larger power of two. The badge wraps at 2^30, after about 12.4 days. The wait starts with the third wrong submission.

If nobody submits for a whole number of these periods after a third wrong submission, the next submission can meet the old wait again. It then waits 30 seconds at most.

## The worker's part

- Call `committed`, `failed` and `reload` also when the session of the award has ended. The award belongs to the nickname.
- The `points` of a reply are the sum of the points in `progress(sid)` that are done. If it returns `"sid"`, the session ended while the award was saved. The award still counts.
- A full store gives `failed` every time. The player can go on with all rounds and submit again, but gets no points.
- For a live round, pass the seed that the player's round was served with. A result for the seed of another or an earlier session is `wrong`.
- A call that raises `MemoryError` can be made again. `join` and `submit` have then given out nothing. `reload` may have added some of the saved awards. Repeat `committed`, `failed` and `reload` until they succeed, or the award stays `busy`.
- The saved season is trusted. The store checks a record before it returns it, and the game does not check it again.
- Make one `Game` for each start. Session IDs begin at 1 in every `Game`, so do not replace one while a client can still hold an ID of the old one.
- The game works out the answer of a phone round once for each session and challenge, at the first submission. `rounds.cards()` and `rounds.picks()` make the round again on every call. A worker that calls them for each page should keep their result.

## Ranking

Only players with an award are listed, so a restart shows the same board. Players with equal points share a rank and the next rank counts all of them: 1, 1, 3. Within a tie the order is alphabetical without regard to case. The board is sorted again only after a new award.

## Memory

A full season of 64 players with 6 awards each and two sessions keep 31,800 bytes on the 64-bit test port. The badge's words are half as wide, so about half of that is expected there. This has not been measured.

The game remembers the spelling and the wrong submissions of nicknames without an award. Once 16 or more of them have no session, the next new nickname makes it forget them. Nicknames with a waiting award are always kept, without a limit while the season cannot be read. A visitor cannot use either alone, because every new nickname needs a free slot, only the wearer ends a session, and a `join` that is refused with an error code forgets nobody. One that runs out of memory may have forgotten the idle ones already.

## Tests

```sh
nix build -L .#checks.x86_64-linux.ctf-game-tests
```

[`test_game.py`](../tests/ctf/test_game.py) runs on CPython and on the pinned MicroPython. It compares the game with a second, simpler description of the rules, over every order of five calls around one award (four on MicroPython) and over random games whose store fails in each way of the contract. [`game_mutants.py`](../tests/ctf/game_mutants.py) then plants one defect at a time and requires the named test to fail.
