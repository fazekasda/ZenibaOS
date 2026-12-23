# CTF phone page

[`apps/ctf/www/`](../apps/ctf/www/) is the page that plays the three phone rounds of the [Model Citizens CTF](ctf.md). A phone browser loads it once and then needs no connection. The [phone rounds](ctf-rounds.md) describe the facts and the rules. All data is invented, and the page says so on every view.

Browser engines have run the page in tests. No phone and no badge has.

There are two copies. `index.html` is the static site of the phone mode. `badge.html` is the page that a badge serves in its own network. It adds [`badge.js`](../apps/ctf/www/badge.js): the nickname, the player's own rounds, sending answers, the leaderboard and a [message to the wearer](ctf-web.md#messages). [The badge's web server](ctf-web.md#the-page) describes that part. Everything below is about the static site, and the rounds are the same in both.

## Addresses

The part after `#` names the round. A browser does not send that part to the server.

| Address ends in | What the page shows |
| --- | --- |
| `#lease.1a2b3c4d` | The round `lease` with the seed `1a2b3c4d`. The ID is `lease`, `cache` or `route`, and the seed has exactly 8 lowercase hex digits. |
| nothing or `#` | The start view, which explains the game and offers a practice round of each kind with a random seed |
| anything else | The start view with a note that the address names no round. The note does not repeat the address. |

If the part after `#` changes, the page shows the new round. A practice round has an ordinary address, and the browser's history remembers that it is one. It shows its code with a note that no badge waits for it. Opened from a copied address, the same round counts as a normal one.

## Rounds

| Round | How to answer |
| --- | --- |
| Lease Lost | Tap the four cards of the parcel's phone in order. A chosen card shows its place, and another tap takes it back. |
| Yesterday's Address | Choose the address used at each of the three deliveries. The slider and the two event buttons move the time, and the page shows what the record says at that minute and how far away each event is. |
| Wrong Platform | Pick a parcel, then its desk. For each route a ruler shows the 32 bits of the parcel's address above those of the route, with the prefix marked. |

The timeline never shows what the phone has stored, because that is the puzzle. The ruler marks the same number of bits in both rows and leaves the comparison to the player.

The page compares the answer and never the code, because [codes collide](ctf-rounds.md#python-interface). A wrong answer gets the same sentence whatever is wrong with it, and the player can try again as often as they like. The right answer shows the six button presses, what to do with them on the badge, and the lesson. Its choices are then locked, so the code always belongs to the answer on the screen. The timeline still moves, and the player can still look at each parcel.

A new view ignores taps for half a second. Otherwise the second tap of a double tap on a practice button chooses a card or a desk in the new round. The keyboard works at once.

Browsers may fill in the inputs of a page that was left, and the page then has to know what the screen shows. Chrome does it after going back or after a restart and sends no event, so the page turns it off with `autocomplete="off"`. Firefox ignores that for radio buttons when it restores a session, and sends the event `input` without `change`. The page therefore listens to `input`, which every browser also sends once for a tap or a key. So a round that is loaded again starts empty in Chrome, while Firefox can bring back the choices that were on the screen. In Wrong Platform those are the parcel and its desk, and the other two parcels have no desk yet.

Anyone can read the rules in the page's source. The design accepts that for these rounds.

## Files

| File | Bytes | Contents |
| --- | --- | --- |
| `index.html` | 1,217 | The frame, the policy and the notice |
| `rounds.js` | 10,377 | Generator, solver, codes and texts, the same as `apps/ctf/rounds.py` |
| `page.js` | 18,188 | The views |
| `style.css` | 8,364 | Layout, light and dark |
| Together | 38,146 | About 13 KB if a server compresses them |

There is no build step and no dependency. The files are ASCII, and their names and sizes fit the store's `page(name)` in the [interfaces](ctf-interfaces.md).

## Hosting

Serve these four files and not `badge.html` and `badge.js`, from one directory, at any path that ends in `/`, with `index.html` as its index. The first load makes four requests.

- Send the types `text/html`, `text/css` and `text/javascript`. With the header `X-Content-Type-Options: nosniff`, a wrong type stops the page.
- Plain HTTP works. The page uses nothing that needs a secure context.
- Replace all four files together. A cache that mixes an old `rounds.js` with a new `page.js` can break the page, and an old generator gives codes that the badge refuses.
- The page has its Content-Security-Policy in a meta tag. It allows only the page's own scripts and styles, and `data:` images for the empty tab icon. A browser ignores `frame-ancestors` in a meta tag, so a public host should send `Content-Security-Policy: frame-ancestors 'none'` as a header.
- Plan for more connections than files. In a review, desktop Chrome and Firefox each held up to three connections at once for the four requests, and Chrome opened three more that it never used. The badge's stock lwIP configuration has five TCP connections in all, so two phones that load together can need more than there are. The server has to close connections after each reply and survive a refused one. The icon is an empty `data:` address, and Chrome asked for none.
- A host sees the requests for the four files like any web server. It does not see the round or anything the player does.

To try the page on this machine, run `python3 -m http.server --bind 127.0.0.1 --directory apps/ctf/www` and open `http://127.0.0.1:8000/`.

## Browsers

The oldest targets are Safari 13, Chrome 76 and Firefox 68, all from 2019. Chrome 76 and Safari 13 on iOS are the first of their kind that report a dark color scheme. Every phone browser from the last five years is newer. The scripts use no syntax after ES2017, and the tests refuse newer syntax and a list of newer methods and style features. Nobody has run the page in these old versions.

## Tests

`nix flake check` runs the check `ctf-page-tests`. It builds on its own:

```sh
nix build -L .#checks.x86_64-linux.ctf-page-tests
```

[`test_page.py`](../tests/ctf/test_page.py) plays the page in headless Chromium through Playwright, both from nixpkgs, at 320 by 568 pixels and with touch. It reads the text as a player sees it: text that is not displayed, transparent, tiny or outside the page makes a test fail. It covers:

- facts, answers and codes against the [test vectors](ctf-rounds.md#test-vectors) and against `rounds.py` for 3,000 more seeds of each round, and the hints and lessons
- all three rounds played by touch and by keyboard, with the whole visible text of a round compared, so no rule is missing and nothing is added
- the timeline and the bit ruler, measured on the screen
- going back to a page that was left, choices that a browser fills in, double taps, and what stays usable after a right answer
- broken addresses, wrong answers, and a wrong answer that has the right code
- requests: the server sees four while the page loads and none afterwards, and the browser reports no attempt that the policy stopped
- contrast of at least 7 to 1 in light and dark, controls of at least 44 by 44 pixels, labels and roles
- no sideways scrolling, also with text at 130% and 200%, no broken address at 100%, and larger addresses that break only after a dot or a colon
- external references, old browsers, file names and sizes

[`page_mutants.py`](../tests/ctf/page_mutants.py) then plants 120 defects, one at a time, and requires the named test to fail. Every test has at least one.

The same tests run on the other two engines, which are too large for CI to download each time:

```sh
nix build -L .#checks.x86_64-linux.ctf-page-tests.webkit
nix build -L .#checks.x86_64-linux.ctf-page-tests.firefox
```

They leave out two of the defects, because only Chromium fills in the inputs when a test goes back. No engine here restores a session. A test sets the choices and sends `input` alone, as Firefox does.

## What needs a real phone

- Safari on an iPhone and Chrome and Firefox on Android, over `http://192.168.4.1/` on a network without internet. The WebKit build in the tests is not Safari on iOS.
- The slider under a finger, and the bit ruler in the phone's own font
- The text size settings of iOS and Android. The tests enlarge the text through the page's styles, which may differ from what a phone does.
- VoiceOver and TalkBack: the order of reading, the time on the slider, the announcement of results, and whether an address is read as one piece in spite of the places where it may break
- A session that Firefox for Android restores
- Sunlight
- The load time from the badge, and a load that breaks off halfway
- First-time players who solve all three rounds without help
