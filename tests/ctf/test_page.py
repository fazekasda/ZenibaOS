# SPDX-License-Identifier: Apache-2.0
"""Tests for the phone page in apps/ctf/www/, in a real browser without a window.

The page is served from memory over plain HTTP on the loopback address and
played at the size of a small phone, by touch where the engine has it. The
facts are read back from the text a player can see (see SEEN) and compared
with apps/ctf/rounds.py. page_mutants.py runs single tests again on pages with
planted defects. Run both through Nix, which brings the browser:

    nix build -L .#checks.x86_64-linux.ctf-page-tests
"""

import http.server
import json
import os
import pathlib
import re
import sys
import threading

import esprima
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "apps" / "ctf"))
import rounds

WWW = ROOT / "apps" / "ctf" / "www"
VECTORS = json.loads((ROOT / "tests" / "ctf" / "vectors.json").read_text())
ENGINE = os.environ.get("CTF_PAGE_ENGINE", "chromium")
LIMIT = 20000  # milliseconds
SAMPLE = 3000
TYPES = {"html": "text/html; charset=utf-8", "css": "text/css", "js": "text/javascript"}
NAMES = {"lease": "Lease Lost", "cache": "Yesterday's Address", "route": "Wrong Platform"}
PRESS = {"U": "UP", "D": "DOWN", "A": "A", "B": "B"}
START = "Find the missing parcel"
SMALL = {"width": 320, "height": 568}


class Site:
    """The files of the page at /play/, as a static host would serve them."""

    def __init__(self):
        self.files = {}
        self.asked = []
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                site.asked.append(self.path)
                name = self.path[len("/play/"):] or "index.html"
                body = site.files.get(name) if self.path.startswith("/play/") else None
                self.send_response(200 if body is not None else 404)
                self.send_header("Content-Type", TYPES.get(name.rsplit(".", 1)[-1], "text/plain"))
                self.send_header("Content-Length", str(len(body or b"")))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body or b"")

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.address = "http://127.0.0.1:%d/play/" % self.server.server_port


class Env:
    """One set of page files, and the pages a test opened with them."""

    def __init__(self, browser, site, files):
        self.browser, self.site, self.files = browser, site, files
        self.contexts = []
        site.files = files

    def open(self, fragment="", **options):
        settings = {"viewport": SMALL, "device_scale_factor": 2, "has_touch": True, "is_mobile": ENGINE != "firefox"}
        settings.update(options)
        context = self.browser.new_context(**settings)
        self.contexts.append(context)
        # Only a failure waits this long. A busy machine needs several seconds.
        context.set_default_timeout(LIMIT)
        # The page may not even try something that its policy then stops.
        context.add_init_script(
            "window.refused = []; document.addEventListener('securitypolicyviolation',"
            " e => window.refused.push(e.violatedDirective + ' ' + e.blockedURI));")
        page = context.new_page()
        page.problems = []
        page.on("pageerror", lambda error: page.problems.append(str(error)))
        page.goto(self.site.address + fragment)
        return page

    def close(self):
        for context in self.contexts:
            context.close()


def files():
    """The static site. The badge's own copy adds files (test_badge_page.py)."""
    return {path.name: path.read_bytes() for path in sorted(WWW.iterdir()) if not path.name.startswith("badge.")}


def link(id, seed):
    return "#%s.%08x" % (id, seed)


def go(page, fragment):
    page.evaluate("fragment => { location.hash = fragment; }", fragment)
    # Both events of the change have run when a later task does.
    page.evaluate("() => new Promise(done => setTimeout(done, 30))")
    wake(page)


def wake(page):
    """A new view ignores taps for half a second, which has a test of its own."""
    page.evaluate("document.getElementById('view').className = ''")


def until(page, done, limit=LIMIT):
    """wait_for_function() needs eval(), which the page's policy refuses."""
    for _ in range(limit // 20):
        if done():
            return
        page.wait_for_timeout(20)
    raise AssertionError("waited too long")


def clean(page):
    assert page.problems == [], page.problems
    assert page.evaluate("window.refused") == []


def heading(page):
    return page.locator("h1").text_content()


def text(page):
    return page.evaluate("document.body.innerText")


# innerText leaves out what CSS does not display. The rest of the ways to hide
# text are refused here: no size, tiny or transparent letters, or a place
# outside the page.
SEEN = """nodes => nodes.map(node => {
  if (!node.getClientRects().length) return "";
  const walk = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const parent = walk.currentNode.parentElement;
    if (!walk.currentNode.data.trim() || !parent.getClientRects().length) continue;
    const style = getComputedStyle(parent);
    if (style.visibility !== "visible") continue;
    const range = document.createRange();
    range.selectNodeContents(walk.currentNode);
    const box = range.getBoundingClientRect();
    let solid = !/, 0\\)$/.test(style.color) || style.color.startsWith("rgb(");
    for (let up = parent; up; up = up.parentElement) {
      const outer = getComputedStyle(up);
      const frame = up.getBoundingClientRect();
      solid = solid && Number(outer.opacity) >= 1 && outer.clipPath === "none" &&
        (outer.overflowY === "visible" || up === document.documentElement || box.bottom <= frame.bottom + 2);
    }
    if (!solid || parseFloat(style.fontSize) < 12 || box.width < 4 || box.left < 0 ||
        box.right > innerWidth + 1 || box.top + scrollY < 0) return "[hidden: " + walk.currentNode.data + "]";
  }
  // WebKit drops the space where a line ends before an address, so the text is
  // read from a page where every line has room.
  const top = scrollY;
  document.body.style.minWidth = "9999px";
  const text = node.innerText.replace(/\\s+/g, " ").trim();
  document.body.style.minWidth = "";
  scrollTo(0, top);
  return text;
})"""


def seen(page, selector):
    """The text of each such element. None of it may be hidden."""
    texts = page.locator(selector).evaluate_all(SEEN)
    assert [line for line in texts if line.startswith("[hidden: ")] == []
    return texts


def status(page):
    if not page.get_by_role("status").text_content():
        return ""
    return seen(page, "[role=status]")[0]


def check(page):
    page.get_by_role("button", name="Check the answer").tap()


# How a player makes each choice, by the text on the screen alone.

def card_button(page, card):
    words = {"DISCOVER": "from", "OFFER": "offers", "REQUEST": "wants", "ACK": "leases"}[card["type"]]
    name = "%s xid %s %s %s" % (card["type"], card["xid"], words, card.get("mac") or card["ip"])
    return page.get_by_role("button", name=name)


def choose(page, id, facts, place, n):
    if id == "lease":
        card_button(page, facts["cards"][n]).tap()
    elif id == "cache":
        parcel = facts["parcels"][place]
        group = page.get_by_role("group", name="%s %s is delivered" % (rounds.clock(parcel["at"]), parcel["name"]))
        group.get_by_text(facts["options"][n], exact=True).tap()
    else:
        page.get_by_role("radio", name=re.compile("^%s " % facts["parcels"][place]["name"])).tap()
        page.get_by_role("radio", name=re.compile("^%s, metric" % facts["routes"][n]["desk"])).tap()


def answer_with(page, id, facts, answer):
    for place, n in enumerate(answer):
        choose(page, id, facts, place, n)
    check(page)


def shown_code(page):
    """The letter and the name of each button, or nothing if there is no code."""
    places = page.evaluate(
        """[...document.querySelectorAll('.code li')].map(node => {
             const box = node.getBoundingClientRect(); return [Math.round(box.top), box.left, box.right]; })""")
    # They stand from left to right, row by row. Each row starts at the left and has no gaps.
    for before, after in zip(places, places[1:]):
        start = before[2] if before[0] == after[0] else places[0][1]
        assert after[0] >= before[0] and abs(after[1] - start) <= 1, places
    return [line.split(" ") for line in seen(page, ".code li")]


def solve(page, id, seed):
    facts = rounds.make(id, seed)
    answer_with(page, id, facts, rounds.solve(id, facts))
    keys = shown_code(page)
    right = rounds.code(id, seed, rounds.solve(id, facts))
    assert keys == [[key, PRESS[key]] for key in right], (keys, right, status(page))
    wake(page)
    return keys


# The generator, solver and codes.

def compare(page, cases):
    """`cases` are (id, seed, facts, answer, code) from Python."""
    results = page.evaluate(
        """cases => cases.map(([id, seed]) => {
             const facts = Rounds.make(id, seed);
             const answer = Rounds.solve(id, facts);
             return [facts, answer, Rounds.code(id, seed, answer), Rounds.check(id, seed, answer)];
           })""", [case[:2] for case in cases])
    for (id, seed, facts, answer, code), result in zip(cases, results, strict=True):
        assert result == [facts, answer, code, True], (id, seed, result)


def test_vectors(env):
    page = env.open()
    assert len(VECTORS) >= 150
    compare(page, [[v[key] for key in ("id", "seed", "facts", "answer", "code")] for v in VECTORS])
    # The solver works from the facts alone, not from the generator.
    solved = page.evaluate("cases => cases.map(([id, facts]) => Rounds.solve(id, facts))",
                           [[v["id"], v["facts"]] for v in VECTORS])
    assert solved == [v["answer"] for v in VECTORS]
    clean(page)


def test_boundary_minutes(env):
    """No made round has a delivery at an expiry or a change, but the timeline does."""
    page = env.open()
    facts = rounds.make("cache", 7)
    start, ttl = facts["cached"]["at"], facts["ttl"]
    cases = []
    for expiry in (start + ttl - 1, start + ttl, start + ttl + 1):
        for change in (expiry - 1, expiry, expiry + 1):
            case = dict(facts, changes=[dict(facts["changes"][0], at=change), dict(facts["changes"][1], at=expiry + ttl)])
            case["parcels"] = [dict(parcel, at=expiry + n * ttl) for n, parcel in enumerate(facts["parcels"])]
            cases.append(case)
    solved = page.evaluate("cases => cases.map(facts => Rounds.solve('cache', facts))", cases)
    assert solved == [rounds.solve("cache", case) for case in cases]


def test_sample_matches_python(env):
    page = env.open()
    seeds = [n * 0x9E3779B1 + 0x1234567 & rounds.M32 for n in range(SAMPLE)]
    for id in rounds.PHONE:
        # page_mutants.py makes SAMPLE smaller.
        for start in range(0, SAMPLE, 500):
            cases = []
            for seed in seeds[start:start + 500]:
                facts = rounds.make(id, seed)
                answer = rounds.solve(id, facts)
                cases.append([id, seed, facts, answer, rounds.code(id, seed, answer)])
            compare(page, cases)


def test_texts_match_python(env):
    page = env.open()
    for id in rounds.PHONE:
        assert page.evaluate("id => [Rounds.HINTS[id], Rounds.LESSONS[id]]", id) == [rounds.hint(id), rounds.lesson(id)]
        go(page, link(id, 3))
        assert not page.get_by_text(rounds.hint(id)).is_visible()
        page.get_by_text("Hint", exact=True).tap()
        assert page.get_by_text(rounds.hint(id)).is_visible()


def test_only_the_right_answer_is_accepted(env):
    page = env.open()
    accepted = page.evaluate(
        """rounds => rounds.map(([id, seed, width, size]) => {
             const found = [];
             for (let n = 0; n < Math.pow(width, size); n++) {
               const answer = [];
               for (let i = 0, rest = n; i < size; i++, rest = Math.floor(rest / width)) answer.push(rest % width);
               if (Rounds.check(id, seed, answer)) found.push(answer);
             }
             return found;
           })""", [[id, seed, width, size] for id, width, size in (("lease", 8, 4), ("cache", 3, 3), ("route", 4, 3))
                   for seed in range(20)])
    expected = [[rounds.solve(id, rounds.make(id, seed))] for id in rounds.PHONE for seed in range(20)]
    assert accepted == expected


def test_a_wrong_answer_with_the_right_code_is_refused(env):
    page = env.open()
    seed = 0
    while True:
        facts = rounds.make("lease", seed)
        right = rounds.solve("lease", facts)
        code = rounds.code("lease", seed, right)
        numbers = [[a, b, c, d] for a in range(8) for b in range(8) for c in range(8) for d in range(8)]
        twins = [t for t in numbers if len(set(t)) == 4 and t != right and rounds.code("lease", seed, t) == code]
        if twins:
            break
        seed += 1
    go(page, link("lease", seed))
    answer_with(page, "lease", facts, twins[0])
    assert shown_code(page) == [] and "is not right" in status(page), status(page)


# The address.

MALFORMED = (
    "#lease", "#lease.", "#lease.1a2b3c4", "#lease.1a2b3c4d5", "#lease.1A2B3C4D", "#Lease.1a2b3c4d", "#lease-1a2b3c4d",
    "#lease.1a2b3c4g", "#lease.1a2b3c4d ", "# lease.1a2b3c4d", "#lease.1a2b3c4d.1", "#lease.1a2b3c4d%0a", "#relay.1a2b3c4d",
    "#.1a2b3c4d", "#constructor.1a2b3c4d", "#__proto__.1a2b3c4d", "#%", "##lease.1a2b3c4d", "#lease.+1a2b3c4",
    "#<img src=x onerror=refused.push(1)>", "#lease.1a2b3c4d<b id=planted>x</b>", "#%3Cb%20id%3Dplanted%3Ex%3C/b%3E",
    "#" + "a" * 5000,
)


def test_malformed_fragments_show_the_start(env):
    page = env.open()
    plain = text(page)
    elements = page.evaluate("document.querySelectorAll('*').length")
    assert heading(page) == START and "does not name a round" not in plain
    for fragment in MALFORMED:
        go(page, "#lease.00000001")
        assert heading(page) == NAMES["lease"]
        go(page, fragment)
        assert heading(page) == START, fragment
        assert "does not name a round" in text(page), fragment
        # One more paragraph with a <strong>, and no word of the fragment.
        assert page.evaluate("document.querySelectorAll('*').length") == elements + 2, fragment
        assert page.locator("img, #planted").count() == 0
        for word in ("1a2b3c4", "onerror", "planted", "%", "aaaa"):
            assert word not in text(page), (fragment, word)
        clean(page)
    page = env.open("#lease.1a2b3c4d<b id=planted>x</b>")
    assert heading(page) == START and page.locator("#planted").count() == 0


def test_a_changed_fragment_loads_the_new_round(env):
    page = env.open(link("lease", 1))
    assert heading(page) == NAMES["lease"] and "lease 00000001" in text(page)
    solve(page, "lease", 1)
    # A little and a lot: the focus on the heading alone corrects only the
    # second, because it needs no scrolling while the heading is in view.
    for seed, scrolled in ((3, 30), (2, 600)):
        page.evaluate("y => scrollTo(0, y)", scrolled)
        assert page.evaluate("scrollY") == scrolled
        go(page, link("lease", seed))
        assert page.evaluate("scrollY") == 0, scrolled
    assert "lease 00000002" in text(page) and shown_code(page) == [] and status(page) == ""
    go(page, link("route", rounds.M32))
    assert heading(page) == NAMES["route"] and "route ffffffff" in text(page)
    assert page.title() == "Wrong Platform - Model Citizens CTF"
    page.go_back()
    until(page, lambda: "lease 00000002" in text(page))
    page.get_by_role("link", name="All rounds").tap()
    until(page, lambda: heading(page) == START)
    assert heading(page) == START and "does not name a round" not in text(page)
    clean(page)


def test_practice_rounds(env):
    page = env.open()
    seen = set()
    for id in rounds.PHONE:
        for _ in range(2):
            entries = page.evaluate("history.length")
            page.get_by_role("button", name="Practice " + NAMES[id]).tap()
            wake(page)
            # The way back leads to the view before.
            assert page.evaluate("history.length") == entries + 1
            fragment = page.evaluate("location.hash")
            assert re.fullmatch(r"#%s\.[0-9a-f]{8}" % id, fragment), fragment
            seen.add(fragment)
            seed = int(fragment[-8:], 16)
            assert heading(page) == NAMES[id] and "Practice round %s %08x" % (id, seed) in text(page)
            solve(page, id, seed)
            assert "practice round, so no badge waits" in text(page)
        page.reload()
        assert "Practice round " + id in text(page)
        page.get_by_role("link", name="All rounds").tap()
        until(page, lambda: heading(page) == START)
        wake(page)
    assert len(seen) == 6
    go(page, link("lease", 5))
    assert "Practice round" not in text(page)
    solve(page, "lease", 5)
    assert "no badge waits" not in text(page)
    clean(page)


# The rounds. Each reads the facts back from the page's text.

def read_lease(page):
    body = seen(page, "main")[0]
    name, mac = re.search(r"(\w+)'s phone carries the missing parcel\. Its MAC: ([0-9a-f:]{17})", body).groups()
    other = re.search(r"(\w+)'s phone joins too", body).group(1)
    assert "Pick the four cards of %s's phone in the order they were sent." % name in body
    cards = []
    for line in seen(page, ".cards button"):
        match = re.fullmatch(r"(\w+) xid ([0-9a-f]{8}) (\w+) (\S+)", line)
        assert match, line
        kind, xid, word, value = match.groups()
        assert word == {"DISCOVER": "from", "OFFER": "offers", "REQUEST": "wants", "ACK": "leases"}[kind]
        cards.append({"type": kind, "xid": xid, "mac" if kind == "DISCOVER" else "ip": value})
    macs = [card["mac"] for card in cards if card.get("mac", mac) != mac]
    return {"phone": {"name": name, "mac": mac}, "other": {"name": other, "mac": macs[0]}, "cards": cards}


def minutes(value):
    return int(value[:2]) * 60 + int(value[3:])


def read_cache(page):
    body = seen(page, "main")[0]
    rows = seen(page, ".events li")
    assert [row[:5] for row in rows] == sorted([row[:5] for row in rows]) and len(rows) == 6
    facts = {"name": re.search(r"Which (\S+) address does the phone use for each delivery\?", body).group(1),
             "changes": [], "parcels": []}
    for row in rows:
        at = minutes(row[:5])
        first = re.match(r".{5} phone asks and gets (\S+) with TTL (\d+) min", row)
        change = re.match(r".{5} record changes to (\d+\.\d+\.\d+\.\d+) (?:in \d+ min|now|\d+ min ago)$", row)
        if first:
            facts["cached"] = {"at": at, "address": first.group(1)}
            facts["ttl"] = int(first.group(2))
        elif change:
            facts["changes"].append({"at": at, "address": change.group(1)})
        else:
            parcel = re.match(r".{5} (\w+) is delivered (?:in \d+ min|now|\d+ min ago) (\S+) (\S+) (\S+)$", row)
            assert parcel, row
            facts["parcels"].append({"name": parcel.group(1), "at": at})
            facts["options"] = list(parcel.groups()[1:])
    return facts


def read_route(page):
    assert "A lower metric is cheaper." in seen(page, "main")[0]
    routes = []
    for line in seen(page, "label.route"):
        match = re.fullmatch(r"(\w+), metric (\d+) (Default route )?(\S+) up to (\S+)(?: [01]{8}){8}", line)
        assert match, line
        desk, metric, default, prefix, last = match.groups()
        value, length = rounds.prefix(prefix)
        assert last == rounds.dotted(value | rounds.M32 >> length)
        assert (default is not None) == (length == 0), line
        routes.append({"prefix": prefix, "desk": desk, "metric": int(metric)})
    parcels = []
    for label in page.locator(".parcels label").all():
        label.tap()
        name, address = seen(page, "legend")[-1].split(" to ")
        assert seen(page, ".parcels label")[len(parcels)] == name + " no desk yet"
        parcels.append({"name": name, "address": address})
    return {"routes": routes, "parcels": parcels}


READ = {"lease": read_lease, "cache": read_cache, "route": read_route}


def bits(value):
    return ["{:032b}".format(value)[at:at + 8] for at in range(0, 32, 8)]


def whole(id, seed, facts):
    """All text of a new round, so nothing is missing, false or too much."""
    if id == "lease":
        name = facts["phone"]["name"]
        words = {"DISCOVER": "from", "OFFER": "offers", "REQUEST": "wants", "ACK": "leases"}
        body = [
            "%s's phone carries the missing parcel. Its MAC: %s" % (name, facts["phone"]["mac"]),
            "%s's phone joins too. Each join keeps one xid, its transaction ID." % facts["other"]["name"],
            "Pick the four cards of %s's phone in the order they were sent. Tap a chosen card to take it back." % name,
        ] + ["%s xid %s %s %s" % (card["type"], card["xid"], words[card["type"]], card.get("mac") or card["ip"])
             for card in facts["cards"]] + ["Take all cards back"]
    elif id == "cache":
        start, first = facts["cached"]["at"], facts["cached"]["address"]
        events = [(start, "phone asks and gets %s with TTL %d min" % (first, facts["ttl"]), "")]
        events += [(change["at"], "record changes to " + change["address"], "") for change in facts["changes"]]
        events += [(parcel["at"], parcel["name"] + " is delivered", " " + " ".join(facts["options"])) for parcel in facts["parcels"]]
        body = [
            "Which %s address does the phone use for each delivery?" % facts["name"],
            "After %s the phone asks only when a parcel is delivered." % rounds.clock(start),
            "It keeps an answer until its age is the TTL, to the minute, and does not ask before.",
            "From that minute the next delivery asks again. The phone keeps the new answer for a full TTL.",
            "The answer is what the record says at the minute of asking. A change counts from its minute.",
            "%s The record says %s Move the time Previous event Next event" % (rounds.clock(start), first),
            "Upper bar: the record, split where it changes. Marks below it: the deliveries.",
        ] + ["%s %s %s%s" % (rounds.clock(at), what, "in %d min" % (at - start) if at > start else "now", options)
             for at, what, options in sorted(events)]
    else:
        address = rounds.prefix(facts["parcels"][0]["address"] + "/32")[0]
        body = [
            "A router sends each parcel to one desk. Which one? A lower metric is cheaper.",
            "The ruler of a route shows the bits of the parcel's address above those of the route. The marked bits are "
            "the prefix. A route fits if they are the same in both rows.",
            "Choose a parcel",
        ] + [parcel["name"] + " no desk yet" for parcel in facts["parcels"]] + ["%(name)s to %(address)s" % facts["parcels"][0]]
        for route in facts["routes"]:
            value, length = rounds.prefix(route["prefix"])
            body += ["%s, metric %d" % (route["desk"], route["metric"])] + ["Default route"] * (length == 0)
            body += [route["prefix"], "up to", rounds.dotted(value | rounds.M32 >> length)]
            body += [row for part in zip(bits(address), bits(value)) for row in part]
        body.append("Next parcel")
    return " ".join([NAMES[id], "Round %s %08x" % (id, seed)] + body + ["Check the answer Hint All rounds"])


def play(env, id):
    page = env.open()
    for seed in (0, 7, 0x1A2B3C4D, rounds.M32):
        go(page, link(id, seed))
        body = seen(page, "main")[0]
        assert body == whole(id, seed, rounds.make(id, seed)), body
        facts = READ[id](page)
        assert facts == rounds.make(id, seed), (id, seed, facts)
        solve(page, id, seed)
    clean(page)


def test_lease_by_touch(env):
    play(env, "lease")


def test_cache_by_touch(env):
    play(env, "cache")


def test_route_by_touch(env):
    play(env, "route")


def test_lease_cards_can_be_taken_back(env):
    page = env.open(link("lease", 7))
    facts = rounds.make("lease", 7)

    def places():
        lines = [line.split(" ") for line in seen(page, ".cards button")]
        return [line[5] if len(line) > 5 else "" for line in lines]

    for n in (4, 1, 6, 2):
        choose(page, "lease", facts, 0, n)
    assert places() == ["", "2nd", "4th", "", "1st", "", "3rd", ""]
    choose(page, "lease", facts, 0, 0)
    assert "Four cards are chosen" in status(page) and places()[0] == ""
    choose(page, "lease", facts, 0, 1)
    assert places() == ["", "", "3rd", "", "1st", "", "2nd", ""] and status(page) == ""
    pressed = page.evaluate("[...document.querySelectorAll('.cards button')].map(b => b.getAttribute('aria-pressed'))")
    assert pressed == ["false", "false", "true", "false", "true", "false", "true", "false"]
    page.get_by_role("button", name="Take all cards back").tap()
    assert places() == [""] * 8
    solve(page, "lease", 7)


LANES = """() => {
  const box = node => node.getBoundingClientRect();
  const all = name => [...document.querySelectorAll('.lanes .' + name)].filter(node => {
    for (let up = node; up; up = up.parentElement) if (Number(getComputedStyle(up).opacity) < 1) return false;
    const style = getComputedStyle(node);
    return style.visibility === 'visible' && !/, 0\\)$/.test(style.backgroundColor.replace(/^rgb\\(.*/, ''));
  }).map(node => ({ left: box(node).left, right: box(node).right, height: box(node).height, bottom: box(node).bottom,
                    color: getComputedStyle(node).backgroundColor }));
  const slider = document.getElementById('time');
  return { lanes: [box(document.querySelector('.lanes')).left, box(document.querySelector('.lanes')).width],
           part: all('part'), stop: all('stop'), hand: all('hand'), label: box(slider.labels[0]).top,
           thumb: box(slider).left + 14 + (box(slider).width - 28) * (slider.value - slider.min) / (slider.max - slider.min) };
}"""


def test_timeline(env):
    page = env.open()
    slider = page.get_by_role("slider", name="Move the time")
    for seed in (7, 12):
        go(page, link("cache", seed))
        facts = rounds.make("cache", seed)
        start = facts["cached"]["at"]
        times = sorted([start] + [item["at"] for item in facts["changes"] + facts["parcels"]])

        def shows(minute):
            says = rounds.record(facts, minute)
            assert seen(page, ".timeline p")[0] == "%s The record says %s" % (rounds.clock(minute), says)
            assert slider.get_attribute("aria-valuetext") == "%s, the record says %s" % (rounds.clock(minute), says)
            ages = seen(page, ".events li .small")
            assert ages == ["in %d min" % (at - minute) if at > minute else "%d min ago" % (minute - at) if at < minute
                            else "now" for at in times], (minute, ages)
            lanes(minute)

        def lanes(minute):
            """The bar, the marks and the hand, measured on the screen."""
            drawn = page.evaluate(LANES)
            left, width = drawn["lanes"]
            end = times[-1] + 5

            def x(at):
                return left + width * (at - start) / (end - start)

            edges = [start] + [change["at"] for change in facts["changes"]] + [end]
            assert len(drawn["part"]) == 3 and len({part["color"] for part in drawn["part"]}) == 3
            for part, one, two in zip(drawn["part"], edges, edges[1:]):
                assert abs(part["left"] - x(one)) < 1 and abs(part["right"] - x(two)) < 1 and part["height"] >= 12, part
            assert len(drawn["stop"]) == 3 and len(drawn["hand"]) == 1
            for mark, at in zip(drawn["stop"] + drawn["hand"], [parcel["at"] for parcel in facts["parcels"]] + [minute]):
                assert abs((mark["left"] + mark["right"]) / 2 - x(at)) <= 1.5 and mark["height"] >= 12, (mark, at)
            # The hand stands above the thumb of the slider and off its label.
            assert abs((drawn["hand"][0]["left"] + drawn["hand"][0]["right"]) / 2 - drawn["thumb"]) <= 1.5, drawn
            assert drawn["hand"][0]["bottom"] <= drawn["label"], drawn

        shows(start)
        forward, backward = [page.get_by_role("button", name=name) for name in ("Next event", "Previous event")]
        for at in times[1:] + times[-1:]:
            forward.tap()
            shows(at)
        for at in times[-2::-1] + times[:1]:
            backward.tap()
            shows(at)
        # Every minute, as a finger on the slider would set it.
        change = facts["changes"][0]["at"]
        for minute in (change - 1, change, change + 1, times[-1] + 5):
            slider.evaluate("(node, value) => { node.value = value; node.dispatchEvent(new Event('input', {bubbles: true})); }", minute)
            shows(minute)
        slider.focus()
        page.keyboard.press("ArrowLeft")
        shows(times[-1] + 4)
        # A finger that touches the middle of the track moves the time there.
        slider.tap()
        middle = int(slider.input_value())
        assert abs(middle - (start + times[-1] + 5) / 2) <= 3, middle
        shows(middle)


def test_ruler(env):
    page = env.open()
    for seed in (7, 21):
        go(page, link("route", seed))
        facts = rounds.make("route", seed)
        for parcel in facts["parcels"]:
            page.get_by_role("radio", name=re.compile("^%s " % parcel["name"])).tap()
            rulers = page.evaluate(
                """[...document.querySelectorAll('.bits')].map(ruler => [...ruler.children].map(
                     part => [...part.children].map(row => [row.querySelector('b').textContent, row.textContent])))""")
            assert len(rulers) == 4 and [part for ruler in rulers for part in ruler if len(part) != 2] == []
            lines = seen(page, ".bits")
            for route, ruler, line in zip(facts["routes"], rulers, lines):
                value, length = rounds.prefix(route["prefix"])
                address = rounds.prefix(parcel["address"] + "/32")[0]
                assert line == " ".join([row for part in ruler for _, row in part]), line
                for number, rows in zip((address, value), zip(*ruler)):
                    digits = "{:032b}".format(number)
                    assert [len(row) for _, row in rows] == [8] * 4 and "".join([row for _, row in rows]) == digits
                    assert "".join([marked for marked, _ in rows]) == digits[:length], (route, rows)
        # At the usual text size the four parts stand in one line, and the two
        # rows of a part have the same width, so the bits stand in columns.
        tops = page.evaluate("[...document.querySelectorAll('.bits')].map(ruler => new Set([...ruler.children].map(part => part.offsetTop)).size)")
        assert tops == [1] * 4, tops
        widths = page.evaluate(
            """[...document.querySelectorAll('.bits span span')].map(row => {
                 const range = document.createRange(); range.selectNodeContents(row);
                 return Math.round(range.getBoundingClientRect().width); })""")
        assert max(widths) - min(widths) <= 1 and 55 <= widths[0] <= 75, widths
        # The marks have to show, not only be there.
        assert page.evaluate("getComputedStyle(document.querySelector('.bits b')).backgroundColor") == "rgb(255, 217, 138)"


def test_parcels_keep_their_desks(env):
    page = env.open()
    for seed in (7, 9):
        go(page, link("route", seed))
        facts = rounds.make("route", seed)
        desks = [n % 4 for n in range(seed, seed + 3)]
        for place, n in enumerate(desks):
            choose(page, "route", facts, place, n)
        names = [parcel["name"] for parcel in facts["parcels"]]
        chosen = ["%s %s" % (name, facts["routes"][n]["desk"]) for name, n in zip(names, desks)]
        assert seen(page, ".parcels label") == chosen
        for turn in (0, 1, 2, 0):
            page.get_by_role("button", name="Next parcel").tap()
            assert picture(page) == [turn, desks[turn]] and seen(page, ".parcels label") == chosen
            assert seen(page, "legend")[-1] == "%s to %s" % (names[turn], facts["parcels"][turn]["address"])


def picture(page):
    """Which radio button of each group looks chosen."""
    return page.evaluate("""() => {
      const groups = {};
      document.querySelectorAll('input[type=radio]').forEach(node => (groups[node.name] = groups[node.name] || []).push(node.checked));
      return Object.values(groups).map(group => group.indexOf(true));
    }""")


def test_going_back_shows_the_state_of_the_round(env):
    """A browser may fill in old inputs without telling the page. The screen
    and the page then have to agree, so the round can still be solved."""
    for id in rounds.PHONE:
        page = env.open(link(id, 7))
        facts = rounds.make(id, 7)
        right = rounds.solve(id, facts)
        for place, n in enumerate(right):
            choose(page, id, facts, place, n)
        if id == "cache":
            for _ in range(3):
                page.get_by_role("button", name="Next event").tap()
        page.goto("about:blank")
        page.go_back()
        until(page, lambda: heading(page) == NAMES[id])
        # What a browser fills in arrives at the latest with this event.
        page.wait_for_timeout(100)
        if id == "lease":
            marks = page.locator(".cards [aria-pressed=true]").count()
        else:
            marks = len([n for n in picture(page)[-3 if id == "cache" else 1:] if n >= 0])
        if id == "cache":
            minute = int(page.get_by_role("slider").input_value())
            assert seen(page, ".clock") == [rounds.clock(minute)], minute
        if id == "route":
            names = [parcel["name"] for parcel in facts["parcels"]]
            assert names[picture(page)[0]] == seen(page, "legend")[-1].split(" ")[0]
            assert (marks == 1) == ("no desk yet" not in seen(page, ".parcels label")[picture(page)[0]])
        # All choices are there, as in a page that was kept, or none is.
        check(page)
        full = {"lease": 4, "cache": 3, "route": 1}[id]
        assert marks in (0, full), (id, marks)
        if marks:
            assert len(shown_code(page)) == 6, (id, status(page))
        else:
            assert " first." in status(page), (id, status(page))
            solve(page, id, 7)


def test_choices_that_a_browser_fills_in(env):
    """Firefox restores a session after the page has loaded. It sets `checked`
    of each chosen radio button in turn and sends "input" without "change"."""
    page = env.open()

    def fill_in(selector, n):
        page.locator(selector).nth(n).evaluate(
            "node => { node.checked = true; node.dispatchEvent(new Event('input', {bubbles: true})); }")

    go(page, link("cache", 7))
    facts = rounds.make("cache", 7)
    right = rounds.solve("cache", facts)
    for row, n in enumerate([n for _, n in sorted(zip([parcel["at"] for parcel in facts["parcels"]], right))]):
        fill_in("fieldset >> nth=%d >> input" % row, n)
    check(page)
    assert "".join([key for key, _ in shown_code(page)]) == rounds.code("cache", 7, right), status(page)

    go(page, link("route", 7))
    facts = rounds.make("route", 7)
    right = rounds.solve("route", facts)
    fill_in(".parcels input", 2)
    fill_in(".route input", right[2])
    names, desk = [parcel["name"] for parcel in facts["parcels"]], facts["routes"][right[2]]["desk"]
    assert seen(page, "legend")[-1] == "%s to %s" % (names[2], facts["parcels"][2]["address"])
    assert picture(page) == [2, right[2]]
    assert seen(page, ".parcels label") == [names[0] + " no desk yet", names[1] + " no desk yet", "%s %s" % (names[2], desk)]
    for place in (0, 1):
        choose(page, "route", facts, place, right[place])
    check(page)
    assert "".join([key for key, _ in shown_code(page)]) == rounds.code("route", 7, right), status(page)
    clean(page)


def test_a_double_tap_stays_out_of_the_new_view(env):
    page = env.open(viewport={"width": 320, "height": 1000})
    page.evaluate("document.body.style.paddingBottom = '1000px'")
    # The test decides when the rest ends, so a slow machine changes nothing,
    # and every practice round is the same, so its controls keep their places.
    page.evaluate("""() => {
      const real = window.setTimeout;
      window.held = [];
      window.setTimeout = (act, delay) => delay < 100 ? real(act, delay) : held.push([act, delay]);
      Math.random = () => 0.3;
    }""")

    def end_rest():
        delays = page.evaluate("held.splice(0).map(([act, delay]) => { act(); return delay; })")
        assert delays and all([300 <= delay <= 600 for delay in delays]), delays

    def control(x, y):
        return page.evaluate(
            """([x, y]) => { const node = document.elementFromPoint(x, y);
                 return Boolean(node && node.closest('main button, main label, main input')); }""", [x, y])

    for id in rounds.PHONE:
        button = page.get_by_role("button", name="Practice " + NAMES[id])
        button.tap()
        end_rest()
        # The first controls of the round. The button is put in their place.
        places = page.evaluate(
            """() => [...document.querySelectorAll('main button, main label.choice, main input[type=range]')].map(node => {
                 const box = node.getBoundingClientRect(); return [box.left + 25, box.top + box.height / 2];
               }).filter(([, y]) => y < 960).slice(0, 2)""")
        assert len(places) == 2, id
        for x, y in places:
            go(page, "#")
            end_rest()
            page.locator("h1").evaluate("node => { node.style.marginTop = '1000px'; }")
            button.evaluate("(node, y) => scrollTo(0, node.getBoundingClientRect().top + 20 + scrollY - y)", y)
            page.touchscreen.tap(x, y)
            page.touchscreen.tap(x, y)
            assert heading(page) == NAMES[id]
            chosen = page.locator("[aria-pressed=true], .route :checked, .events :checked").count()
            assert chosen == 0 and (id != "route" or picture(page)[0] == 0), (id, y)
            if id == "cache":
                slider = page.get_by_role("slider")
                assert slider.input_value() == slider.get_attribute("min"), y
            # After the rest the control in that place answers.
            assert not control(x, y)
            end_rest()
            assert control(x, y), (id, y)
        go(page, "#")
        end_rest()

    # The result opens below the button that checks the answer.
    go(page, link("cache", 7))
    end_rest()
    facts = rounds.make("cache", 7)
    for place, n in enumerate(rounds.solve("cache", facts)):
        choose(page, "cache", facts, place, n)
    assert page.evaluate("held") == []
    check(page)
    x, y = page.get_by_role("button", name="Practice").evaluate(
        "node => { node.scrollIntoView(); const box = node.getBoundingClientRect(); return [box.left + 25, box.top + 20]; }")
    assert not control(x, y)
    end_rest()
    assert control(x, y)


# Answers and results.

# The elements and attributes of each choice, without its text and without the
# marks of what the player has chosen.
SHAPES = """() => {
  const own = a => a.name === 'aria-pressed' || a.name === 'class' && (a.value === '' || a.value === 'chosen');
  // Addresses have places to break, and a MAC has more of them.
  const shape = node => node.tagName === 'WBR' ? '' : node.tagName + [...node.attributes].filter(a => !own(a)).map(a => a.name + '=' + a.value).join(' ') +
    '(' + [...node.children].map(shape).join('') + ')';
  return ['.cards button', '.events .choice', '.route', '.parcels .choice', '.events li fieldset'].map(name =>
    [...new Set([...document.querySelectorAll(name)].map(node => shape(node).replace(/delivery\\d/g, 'delivery')))]).filter(list => list.length);
}"""


def test_wrong_answers_give_nothing_away(env):
    page = env.open()
    for id in rounds.PHONE:
        seed = 9
        go(page, link(id, seed))
        facts = rounds.make(id, seed)
        right = rounds.solve(id, facts)
        code = rounds.code(id, seed, right)
        def alike():
            shapes = page.evaluate(SHAPES)
            assert shapes and [kind for kind in shapes if len(kind) > 1] == [], shapes

        alike()
        assert page.locator("[aria-pressed=true], .route .chosen, .events :checked").count() == 0
        check(page)
        assert " first." in status(page), status(page)
        size = {"lease": 8, "cache": 3, "route": 4}[id]
        # One wrong number, two, and all of them, at different places.
        wrong = [right[:]]
        wrong[0][0] = [n for n in range(size) if n not in right or id != "lease" and n != right[0]][0]
        wrong.append([right[1], right[0]] + right[2:] if right[0] != right[1] else [(n + 1) % size for n in right])
        wrong.append([(n + 1) % size for n in right])
        said = set()
        for turn, answer in enumerate(wrong):
            assert answer != right
            if id == "lease":
                page.get_by_role("button", name="Take all cards back").tap()
            answer_with(page, id, facts, answer)
            assert "Try %d is not right." % (turn + 1) in status(page), status(page)
            said.add(status(page).replace("Try %d" % (turn + 1), ""))
            assert shown_code(page) == [] and rounds.lesson(id) not in page.locator("main").text_content()
            assert code not in page.content()
            alike()
            # A changed answer is not wrong yet.
            if id == "lease":
                page.get_by_role("button", name="Take all cards back").tap()
            else:
                choose(page, id, facts, 2, (answer[2] + 1) % size)
            assert status(page) == "", status(page)
        # The same words whatever was wrong, and no mark on any choice.
        assert len(said) == 1, said
        assert page.locator("[aria-invalid], .wrong, .right").count() == 0
        if id == "lease":
            page.get_by_role("button", name="Take all cards back").tap()
        solve(page, id, seed)
    clean(page)


def test_result(env):
    page = env.open()
    for id in rounds.PHONE:
        go(page, link(id, 4))
        assert "Your code" not in page.locator("main").text_content()
        solve(page, id, 4)
        shown = seen(page, "main")[0]
        assert rounds.lesson(id) in shown
        for words in ("person who wears the badge", "answer view of this round", "from left to right, row by row.", "Right."):
            assert words in shown, words
        assert page.evaluate("parseFloat(getComputedStyle(document.querySelector('.code b')).fontSize)") >= 32
        assert page.evaluate("[document.activeElement.tagName, document.activeElement.textContent]") == ["H2", "Your code"]
        # The answer that belongs to the code stays on the screen.
        facts = rounds.make(id, 4)
        right = rounds.solve(id, facts)
        look = {"lease": [], "cache": ["Previous event", "Next event"], "route": ["Next parcel"]}[id]
        assert page.locator("main button:enabled:visible").all_text_contents() == look + ["Practice " + NAMES[id]]
        locked = page.locator({"lease": ".cards button", "cache": ".events input", "route": ".route input"}[id])
        assert locked.count() == {"lease": 8, "cache": 9, "route": 4}[id]
        assert locked.evaluate_all("nodes => nodes.every(node => node.disabled)")
        if id == "lease":
            clear = page.get_by_role("button", name="Take all cards back")
            assert clear.is_disabled() and clear.evaluate("node => getComputedStyle(node).borderTopStyle") == "dashed"
            assert [line.split(" ")[5] for line in [seen(page, ".cards button")[n] for n in right]] == ["1st", "2nd", "3rd", "4th"]
        # A mark behind the text shows a locked choice, because browsers draw
        # a locked radio button pale.
        marked = """[...document.querySelectorAll('.choice input + span')].filter(
                      node => getComputedStyle(node).backgroundColor === 'rgb(255, 217, 138)').map(node => node.innerText.trim())"""
        if id == "cache":
            assert page.evaluate(marked) == [facts["options"][n] for _, n in sorted(zip([p["at"] for p in facts["parcels"]], right))]
            slider = page.get_by_role("slider")
            minute = int(slider.input_value())
            page.get_by_role("button", name="Next event").tap()
            assert seen(page, ".clock") != [rounds.clock(minute)] and slider.is_enabled()
        if id == "route":
            for parcel, n in zip(facts["parcels"], right):
                page.get_by_role("radio", name=re.compile("^%s " % parcel["name"])).tap()
                assert seen(page, "legend")[-1] == "%s to %s" % (parcel["name"], parcel["address"])
                assert page.evaluate(marked) == [parcel["name"], "%(desk)s, metric %(metric)d" % facts["routes"][n]]
            page.get_by_role("button", name="Next parcel").tap()
            assert seen(page, "legend")[-1].startswith(facts["parcels"][0]["name"] + " to ")
        assert len(shown_code(page)) == 6 and "Right." in status(page)
    # The widest code still stands in one row.
    go(page, link("lease", 612))
    assert [name for _, name in solve(page, "lease", 612)] == ["DOWN"] * 6
    assert page.evaluate("new Set([...document.querySelectorAll('.code li')].map(node => node.offsetTop)).size") == 1
    clean(page)


# Access.

def tab_to(page, wanted):
    for _ in range(60):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement === document.body"):
            continue
        assert page.evaluate("getComputedStyle(document.activeElement).outlineStyle") != "none", "the focus is invisible"
        if wanted in page.evaluate("(document.activeElement.labels && document.activeElement.labels[0] || document.activeElement).textContent"):
            return
    raise AssertionError("the Tab key does not reach " + wanted)


def test_keyboard(env):
    page = env.open()
    for id in rounds.PHONE:
        go(page, link(id, 6))
        facts = rounds.make(id, 6)
        answer = rounds.solve(id, facts)
        for place, n in enumerate(answer):
            if id == "lease":
                card = facts["cards"][n]
                page.locator("h1").focus()
                tab_to(page, "%s xid %s" % (card["type"], card["xid"]))
                page.keyboard.press("Enter" if place % 2 else "Space")
            else:
                if id == "cache":
                    tab_to(page, facts["options"][0])
                else:
                    if place:
                        tab_to(page, "Next parcel")
                        page.keyboard.press("Enter")
                    else:
                        tab_to(page, facts["parcels"][0]["name"])
                    tab_to(page, facts["routes"][0]["desk"])
                page.keyboard.press("Space")
                for _ in range(n):
                    page.keyboard.press("ArrowDown")
        tab_to(page, "Check the answer")
        page.keyboard.press("Enter")
        assert "".join([key for key, _ in shown_code(page)]) == rounds.code(id, 6, answer), (id, status(page))


def test_names_and_roles(env):
    page = env.open()
    assert page.evaluate("document.documentElement.lang") == "en"
    for id in rounds.PHONE:
        go(page, link(id, 6))
        assert page.evaluate("document.activeElement.tagName") == "H1"
        # A live region has to be there before its text.
        region = page.get_by_role("status")
        assert region.count() == 1 and status(page) == ""
        assert page.get_by_role("heading", level=1).count() == 1
        unnamed = page.evaluate(
            """[...document.querySelectorAll('input')].filter(node => !node.labels.length || !node.labels[0].textContent.trim()).length
               + [...document.querySelectorAll('button, a, summary, legend')].filter(node => !node.textContent.trim()).length
               + document.querySelectorAll('[onclick], [title], [tabindex]:not(h1):not(h2)').length""")
        assert unnamed == 0
        if id == "cache":
            assert page.get_by_role("radio").count() == 9 and page.get_by_role("slider").count() == 1
        if id == "route":
            assert page.get_by_role("radio").count() == 7
            # The bits are for the eye. The same facts are there as text.
            assert page.locator(".bits:not([aria-hidden=true])").count() == 0


CONTRAST = """() => {
  const rgb = color => color.match(/[\\d.]+/g).map(Number);
  const light = color => {
    const [r, g, b] = rgb(color).slice(0, 3).map(v => v / 255).map(v => v <= .04045 ? v / 12.92 : Math.pow((v + .055) / 1.055, 2.4));
    return .2126 * r + .7152 * g + .0722 * b;
  };
  const low = [];
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    let node = walk.currentNode.parentElement;
    if (!walk.currentNode.data.trim() || !node.getClientRects().length) continue;
    const front = light(getComputedStyle(node).color);
    while (rgb(getComputedStyle(node).backgroundColor)[3] === 0) node = node.parentElement;
    const back = light(getComputedStyle(node).backgroundColor);
    const ratio = (Math.max(front, back) + .05) / (Math.min(front, back) + .05);
    if (ratio < 7) low.push([walk.currentNode.data, Math.round(ratio * 10) / 10]);
  }
  return low;
}"""
SMALL_TARGETS = """[...document.querySelectorAll('button, a, summary, label.choice, input[type=range]')].filter(node => {
  const box = node.getBoundingClientRect();
  return box.width && (box.height < 44 || box.width < 44);
}).map(node => node.textContent)"""


def fits(page, where):
    wide = page.evaluate("document.scrollingElement.scrollWidth")
    assert wide <= page.viewport_size["width"], "%s is %d wide" % (where, wide)
    cut = page.evaluate(
        """[...document.querySelectorAll('main *')].filter(node => node.scrollWidth > node.clientWidth + 1
             && node.clientWidth && getComputedStyle(node).display !== 'inline').map(node => node.textContent)""")
    assert cut == [], (where, cut)


def looks_right(page, where):
    fits(page, where)
    assert page.evaluate(SMALL_TARGETS) == [], where
    assert page.evaluate(CONTRAST) == [], where


def test_layout(env):
    for scheme in ("light", "dark"):
        page = env.open(color_scheme=scheme)
        looks_right(page, "start")
        # Seeds with the longest names and addresses would be rare, so the
        # widest text comes from many seeds.
        for id in rounds.PHONE:
            for seed in range(12):
                go(page, link(id, seed))
                assert page.evaluate("document.scrollingElement.scrollWidth") <= 320, (id, seed)
            check(page)
            page.get_by_text("Hint", exact=True).tap()
            looks_right(page, id + " open")
            solve(page, id, seed)
            looks_right(page, id + " solved")
        colors = page.evaluate("getComputedStyle(document.body).backgroundColor")
        assert (colors == "rgb(255, 255, 255)") == (scheme == "light"), colors
        for size in ({"width": 568, "height": 320}, {"width": 1024, "height": 768}):
            page.set_viewport_size(size)
            looks_right(page, "%(width)d wide" % size)


def test_names_stay_in_one_piece(env):
    """At the usual text size no address, number or prefix is broken."""
    page = env.open()
    for id in rounds.PHONE:
        for seed in range(12):
            go(page, link(id, seed))
            broken = page.evaluate(
                """[...document.querySelectorAll('.data')].map(node => {
                     const range = document.createRange(); range.selectNodeContents(node);
                     return [node.textContent, new Set([...range.getClientRects()].filter(box => box.width).map(box => Math.round(box.top))).size];
                   }).filter(([, lines]) => lines !== 1)""")
            assert broken == [], (id, seed, broken)


# A browser's text size changes the rem. A phone's own setting may change
# nothing but the letters.
LARGER = {
    "page": "percent => { document.documentElement.style.fontSize = percent + '%'; }",
    "letters": """percent => {
      const nodes = [...document.querySelectorAll('body, body *')];
      nodes.forEach(node => { node.style.fontSize = ''; });
      const sizes = nodes.map(node => parseFloat(getComputedStyle(node).fontSize));
      nodes.forEach((node, n) => { node.style.fontSize = sizes[n] * percent / 100 + 'px'; });
    }""",
}


# Each number of an address, each word and each xid stays in one line.
BROKEN = """() => {
  const broken = [];
  document.querySelectorAll('.data').forEach(node => {
    const walk = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) {
      const words = /\\S+/g;
      let word;
      while ((word = words.exec(walk.currentNode.data))) {
        const range = document.createRange();
        range.setStart(walk.currentNode, word.index);
        range.setEnd(walk.currentNode, word.index + word[0].length);
        if (new Set([...range.getClientRects()].map(box => Math.round(box.top))).size > 1) broken.push(node.textContent);
      }
    }
  });
  return broken;
}"""


def test_large_text(env):
    for way, script in LARGER.items():
        page = env.open()
        for percent in (130, 200):
            for id in ("start",) + rounds.PHONE:
                where = (way, percent, id)
                go(page, "#" if id == "start" else link(id, 7))
                if id != "start":
                    page.get_by_text("Hint", exact=True).tap()
                    solve(page, id, 7)
                page.evaluate(script, percent)
                if id != "start":
                    # Reads every text, and that none is outside the page.
                    assert seen(page, "body")[0], where
                    assert len(shown_code(page)) == 6
                fits(page, where)
                broken = page.evaluate(BROKEN)
                assert broken == [], (where, broken)
                if id == "route":
                    # Large bits wrap by eights, which stay in columns.
                    assert page.evaluate(
                        """[...document.querySelectorAll('.bits > span')].every(part =>
                             part.children[0].offsetLeft === part.children[1].offsetLeft &&
                             part.children[0].offsetTop < part.children[1].offsetTop && part.scrollWidth <= part.clientWidth + 1)"""), where


# Nothing leaves the page.

def test_no_request_after_loading(env):
    env.site.asked.clear()
    page = env.open(link("lease", 1))
    page.wait_for_load_state("networkidle")
    loaded = env.site.asked[:]
    assert sorted(loaded) == sorted(["/play/"] + ["/play/" + name for name in env.files if name != "index.html"]), loaded
    later = []
    page.context.on("request", lambda request: later.append(request.url))
    for id in rounds.PHONE:
        go(page, link(id, 1))
        answer_with(page, id, rounds.make(id, 1), [0, 1, 2, 3][:len(rounds.solve(id, rounds.make(id, 1)))])
        page.get_by_text("Hint", exact=True).tap()
        if id == "lease":
            page.get_by_role("button", name="Take all cards back").tap()
        solve(page, id, 1)
        page.get_by_role("button", name="Practice " + NAMES[id]).tap()
        wake(page)
        page.get_by_role("link", name="All rounds").tap()
        until(page, lambda: heading(page) == START)
    page.wait_for_timeout(100)
    assert env.site.asked == loaded and later == [], (env.site.asked, later)
    assert page.evaluate("[document.cookie, localStorage.length, sessionStorage.length]") == ["", 0, 0]
    assert page.context.cookies() == []
    clean(page)


def test_head(env):
    """The phone may zoom, and no browser has a reason to look for an icon."""
    source = env.files["index.html"].decode()
    assert re.findall(r'<meta name="viewport" content="([^"]*)">', source) == ["width=device-width, initial-scale=1"]
    assert re.findall(r"<link rel=\"icon\" ([^>]*)>", source) == ['href="data:,"']


def test_policy(env):
    meta = re.search(rb'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', env.files["index.html"])
    assert meta and env.files["index.html"].index(meta.group(0)) < env.files["index.html"].index(b"<link")
    policy = dict([part.strip().split(" ", 1) for part in meta.group(1).decode().split(";")])
    assert policy == {
        "default-src": "'none'", "script-src": "'self'", "style-src": "'self'", "img-src": "data:",
        "base-uri": "'none'", "form-action": "'none'", "require-trusted-types-for": "'script'",
    }
    page = env.open()
    env.site.asked.clear()
    page.evaluate(
        """() => { fetch('ping').catch(() => 0); new Image().src = 'ping.png';
                   const s = document.createElement('style'); s.textContent = 'body { color: red }'; document.head.append(s); }""")
    page.wait_for_timeout(100)
    assert env.site.asked == [] and len(page.evaluate("window.refused")) >= 3


FORBIDDEN = (
    # Requests.
    "fetch", "XMLHttpRequest", "sendBeacon", "WebSocket", "EventSource", "Worker", "import", "Image", "submit", "open",
    # Storage, and what a page without HTTPS does not have.
    "localStorage", "sessionStorage", "indexedDB", "cookie", "caches", "navigator", "crypto", "Notification",
    # HTML and code from text, and dialogs.
    "innerHTML", "outerHTML", "insertAdjacentHTML", "write", "eval", "Function", "DOMParser", "srcdoc", "alert", "confirm", "prompt",
)


def tokens(source):
    return [token for token in esprima.tokenize(source.decode(), {"range": True}) if token.type != "Punctuator"]


def test_no_external_reference(env):
    for name, body in env.files.items():
        source = body.decode()
        assert not re.search(r"https?:|wss?:|[\"'(=]\s*//", source), name
        if name.endswith(".html"):
            for target in re.findall(r"(?:src|href|action|content)\s*=\s*\"([^\"]*)\"", source):
                assert target in env.files or not re.search(r"[/:]", target) or target == "data:," or "default-src" in target, target
            assert "<style" not in source and " style=" not in source and not re.search(r"\son\w+=", source)
            assert re.findall(r"<script([^>]*)>", source) == [' src="rounds.js" defer', ' src="page.js" defer']
        if name.endswith(".css"):
            assert "url(" not in source and "@import" not in source and "@font-face" not in source
        if name.endswith(".js"):
            # "open" is a plain field of a round here, never window.open().
            names = [token.value for token in tokens(body) if token.type == "Identifier"]
            used = [word for word in FORBIDDEN if word in names and not (word == "open" and "window.open" not in source)]
            assert used == [], (name, used)


def test_old_browsers(env):
    """Nothing newer than Safari 13, Chrome 76 and Firefox 68."""
    for name, body in env.files.items():
        source = body.decode()
        if name.endswith(".js"):
            # The parser knows ES2017 and refuses what came later.
            try:
                esprima.parseScript(source)
            except esprima.Error as error:
                raise AssertionError("%s: %s" % (name, error))
            for word in ("replaceChildren", "replaceAll", "matchAll", "structuredClone", "hasOwn", "at", "flat", "flatMap",
                         "allSettled", "BigInt", "globalThis", "randomUUID", "findLast", "toSorted", "ResizeObserver"):
                assert not re.search(r"(\.|\b(?=[A-Z]))%s\s*\(" % word, source), (name, word)
        if name.endswith(".css"):
            source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
            # max() follows a plain value for the same property, which stays
            # in force where max() is not known.
            source = re.sub(r"(font-size: calc[^;]*; )font-size: max[^;]*;", r"\1", source)
            newer = re.findall(r"clamp\(|\bmin\(|\bmax\(|:is\(|:where\(|:has\(|\binset:|aspect-ratio|(?<!grid-)\bgap:|[ds]vh"
                               r"|@layer|@container|color-mix|&|content-visibility|overflow-wrap: anywhere", source)
            assert newer == [], newer
            # An older browser drops the whole rule of a selector it does not know.
            assert re.findall(r"[^{}]*:focus-visible[^{]*", source) == ["\n:focus-visible "]


def test_no_hover_and_no_motion(env):
    for name, body in env.files.items():
        found = re.findall(r":hover|@keyframes|animation|transition|scroll-behavior|smooth|mouse\w+|pointer(?:enter|over)|<marquee|\btitle=",
                           re.sub(r"/\*.*?\*/", "", body.decode(), flags=re.S))
        assert found == [], (name, found)


def test_sizes_and_names(env):
    assert set(env.files) >= {"index.html"} and len(env.files) <= 5, list(env.files)
    for name, body in env.files.items():
        assert re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", name), name
        assert 0 < len(body) < 64 * 1024 and body.count(b"SPDX-License-Identifier: Apache-2.0") == 1, name
        assert max(body) < 128 and b"\t" not in body, name
    total = sum([len(body) for body in env.files.values()])
    assert total < 40 * 1024, total
    print("  %d files, %d bytes: %s" % (len(env.files), total, ", ".join(
        ["%s %d" % (name, len(body)) for name, body in env.files.items()])))


def test_the_page_says_what_it_is(env):
    page = env.open()
    for fragment in ("", "#nothing", link("lease", 1), link("cache", 1), link("route", 1)):
        go(page, fragment)
        shown = seen(page, "footer")[0]
        assert "This page is a game with invented data." in shown and "Nothing you do here leaves your phone." in shown


TESTS = {name: test for name, test in list(globals().items()) if name.startswith("test_")}


def run(browser, site, source, names=TESTS):
    """Runs the named tests on these files. Returns the error of each."""
    errors = {}
    for name in names:
        env = Env(browser, site, source)
        try:
            TESTS[name](env)
            errors[name] = None
        except Exception as error:
            errors[name] = error
        env.close()
    return errors


def main():
    # No times in the output, so that two builds of the check are the same.
    failed = 0
    with sync_playwright() as playwright:
        browser = getattr(playwright, ENGINE).launch()
        print("%s %s" % (ENGINE, browser.version))
        site = Site()
        for name in TESTS:
            error = run(browser, site, files(), [name])[name]
            print("%s %s%s" % ("FAIL" if error else "ok", name, " " + repr(error)[:1500] if error else ""), flush=True)
            failed += error is not None
        browser.close()
    print("page: %d of %d tests failed, %d seeds a round" % (failed, len(TESTS), SAMPLE))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
