# The CTF settings file

`apps/ctf/settings.json` holds the settings of the Model Citizens CTF, an educational networking game for the badge. This page is for the person who edits the file. `apps/ctf/settings.py` checks it.

The [worker](ctf-worker.md) reads it, and [CTF Controls](ctf-controls.md) changes some of its fields. All of this has host tests. No badge has run the present code.

Three complete examples have all six rounds: [offline](ctf-settings.example.json), [hotspot](ctf-hotspot.example.json), which `ctf-drive` installs, and [phone](ctf-phone.example.json). Their `site` is a placeholder.

## Edit the file

1. Copy an example into the app folder, here the offline one:

   ```sh
   cp docs/ctf-settings.example.json apps/ctf/settings.json
   ```

   Git ignores that file. Keep your real settings out of commits.
2. Change the values as described below. Replace the example `site` before you use phone mode.
3. Save the file as UTF-8 with at most 2,048 bytes.

Anyone with a cable can read the badge's USB drive. The file has no field for a password or an answer, and a field that is not in the tables below is an error.

## Fields

Every field is required.

| Field | Value |
| --- | --- |
| `version` | `1` |
| `season` | A name for this run of the game, 1 to 24 characters of `a`-`z`, `0`-`9` and `-`. It does not start with `-`. |
| `mode` | `offline`, `phone` or `hotspot` |
| `site` | The address of the phone puzzles, see [below](#site) |
| `ssid` | The network name for hotspot mode, see [below](#ssid) |
| `channel` | The Wi-Fi channel: `1`, `5`, `9` or `13`, see [below](#channel) |
| `maxPlayers` | `1` or `2` |
| `inbox` | An object with `acceptMessages`, which is `true` or `false`, and `capacity`, from 1 to 50 messages |
| `challenges` | A list of 1 to 6 objects with an `id` and its `points`, from 1 to 100 |

The challenge IDs are `lease`, `cache`, `route`, `relay`, `ranges` and `zones`. List each at most once. A challenge you leave out is off. The order of the list has no meaning.

The numbers are plain integers. `10.0`, `1e1`, `010`, `-0` and `"10"` are errors.

### Site

An address such as `https://ctf.example.org/` or `https://example.org:8443/parcels/`, at most 80 characters.

- It starts with `https://` in lower case and ends with `/`.
- The host is a domain name in lower case with at least two parts, such as `example.org`. Each part is 1 to 63 of `a`-`z`, `0`-`9` and `-`, without a `-` at either end. Write an international name in its `xn--` form.
- The last part of the host starts with a letter. This refuses an IP address in every form that browsers accept, including `2130706433` and `0x7f.1`.
- A port is a number from 1 to 65535 without a leading zero.
- The path holds letters, digits, `-`, `.`, `_`, `~` and `/`. Two slashes in a row are refused, and so is `.` or `..` between two slashes.
- User names, `?`, `#`, `%` and backslashes are refused.

A name that ends in `.example`, `.invalid`, `.test` or `.localhost` is a placeholder. The file is valid with one, but phone mode is unavailable until you replace it.

### Channel

The example has channel 9, and it is the one to take without a reason for another. Of the four, only its 20 MHz do not cover a frequency on which Bluetooth LE devices advertise (2402, 2426 and 2480 MHz). Phones of every region can use it, which is not so for channel 13. This follows from the frequency plan. Nobody has measured it at an event.

### SSID

1 to 32 printable ASCII characters without a space at either end. A name that could be mistaken for a well-known network is refused, in capitals or not:

- names that start with two digits and `c3`, such as `40C3`
- names that contain `eduroam`, `freifunk` or `spacenet`

## When the file is refused

The whole file is refused at the first problem. The reader names the field and gives a reason, for example `challenges[2].points` and `must be 1 to 100`. Entries of a list count from 0, so this is the third challenge. The messages never repeat a value or an unknown name from the file.

A reason without a field is about the whole file:

| Reason | What to do |
| --- | --- |
| `larger than 2048 bytes` | Remove spaces or line breaks |
| `not valid UTF-8` | Save the file as UTF-8. A byte-order mark at the start is allowed. |
| `not valid JSON, line 8` | Look at that line and the one before it. A missing or extra comma is the usual cause. Comments are not JSON. |
| `nested too deep` | Remove the extra brackets |
| `must be an object` | Put `{` first and `}` last |
| `unknown field` | Remove the field that is not in the table |

A misspelled name is reported as the field that `is missing`. A field that appears twice is `given twice`, even if both values are the same.

The reader checks the size, the encoding and the JSON first, then `version`, then whether fields are missing, unknown or given twice. After that it checks the values in the order of the table. Missing, unknown and repeated fields inside `inbox` and `challenges` are found when that field's turn comes.

## For the code

`parse()`, `dump()` and `Settings` are the interface. The attributes of `Settings` have the names and shapes of the fields, with `challenges` in the order of the IDs above. Read them and make changes with `replace()`, which takes the same names, replaces a list or object whole and checks everything again. `dump()` writes one fixed layout, so saving the settings loses the layout you typed and keeps every value. `points(id)` gives a challenge's points or `None` if it is off, `rules()` lists the selected challenges with their points, and `placeholder` is true while the site is an example.

Run the tests with `nix build -L .#checks.x86_64-linux.ctf-settings-tests`.
