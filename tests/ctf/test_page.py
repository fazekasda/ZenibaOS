# SPDX-License-Identifier: Apache-2.0
"""Tests for the phone page in apps/ctf/www/, in a real browser without a window.

The page is served from memory over plain HTTP on the loopback address and
played at the size of a small phone, by touch where the engine has it. The
facts are read back from what the page shows and compared with
apps/ctf/rounds.py. page_mutants.py runs single tests again on pages with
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
import time

import esprima
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "apps" / "ctf"))
import rounds

WWW = ROOT / "apps" / "ctf" / "www"
VECTORS = json.loads((ROOT / "tests" / "ctf" / "vectors.json").read_text())
ENGINE = os.environ.get("CTF_PAGE_ENGINE", "chromium")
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
        settings = {"viewport": SMALL, "has_touch": True, "is_mobile": ENGINE != "firefox"}
        settings.update(options)
        context = self.browser.new_context(**settings)
        self.contexts.append(context)
        context.set_default_timeout(5000)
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
    return {path.name: path.read_bytes() for path in sorted(WWW.iterdir())}


def link(id, seed):
    return "#%s.%08x" % (id, seed)


def go(page, fragment):
    page.evaluate("fragment => { location.hash = fragment; }", fragment)
    # Both events of the change have run when a later task does.
    page.evaluate("() => new Promise(done => setTimeout(done, 30))")


def clean(page):
    assert page.problems == [], page.problems
    assert page.evaluate("window.refused") == []


def heading(page):
    return page.locator("h1").text_content()


def text(page):
    return page.evaluate("document.body.innerText")


def status(page):
    return page.get_by_role("status").text_content()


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
    return page.evaluate("[...document.querySelectorAll('.code li')].map(li => [li.firstChild.textContent, li.lastChild.textContent])")


def solve(page, id, seed):
    facts = rounds.make(id, seed)
    answer_with(page, id, facts, rounds.solve(id, facts))
    keys = shown_code(page)
    right = rounds.code(id, seed, rounds.solve(id, facts))
    assert "".join([key for key, _ in keys]) == right, (keys, right, status(page))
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
    go(page, link("lease", 2))
    assert "lease 00000002" in text(page) and shown_code(page) == [] and status(page) == ""
    go(page, link("route", rounds.M32))
    assert heading(page) == NAMES["route"] and "route ffffffff" in text(page)
    assert page.title() == "Wrong Platform - Model Citizens CTF"
    page.go_back()
    page.wait_for_function("document.body.innerText.includes('lease 00000002')")
    page.get_by_role("link", name="All rounds").tap()
    page.wait_for_function("!document.body.innerText.includes('00000002')")
    assert heading(page) == START and "does not name a round" not in text(page)
    clean(page)


def test_practice_rounds(env):
    page = env.open()
    seen = set()
    for id in rounds.PHONE:
        for _ in range(2):
            page.get_by_role("button", name="Practice " + NAMES[id]).tap()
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
        page.wait_for_function("name => document.querySelector('h1').textContent === name", arg=START)
    assert len(seen) == 6
    go(page, link("lease", 5))
    assert "Practice round" not in text(page)
    solve(page, "lease", 5)
    assert "no badge waits" not in text(page)
    clean(page)


# The rounds. Each reads the facts back from the page's text.

def read_lease(page):
    body = page.locator("main").inner_text()
    name, mac = re.search(r"(\w+)'s phone carries the missing parcel\. Its MAC: ([0-9a-f:]{17})", body).groups()
    other = re.search(r"(\w+)'s phone joins too", body).group(1)
    assert "Pick the four cards of %s's phone in the order they were sent." % name in body
    cards = []
    for line in page.locator(".cards button").all_text_contents():
        kind, xid, word, value = re.fullmatch(r"(\w+) xid ([0-9a-f]{8}) (\w+) (\S+) (?:1st|2nd|3rd|4th)?", line).groups()
        assert word == {"DISCOVER": "from", "OFFER": "offers", "REQUEST": "wants", "ACK": "leases"}[kind]
        cards.append({"type": kind, "xid": xid, "mac" if kind == "DISCOVER" else "ip": value})
    macs = [card["mac"] for card in cards if card.get("mac", mac) != mac]
    return {"phone": {"name": name, "mac": mac}, "other": {"name": other, "mac": macs[0]}, "cards": cards}


def minutes(value):
    return int(value[:2]) * 60 + int(value[3:])


def read_cache(page):
    body = page.locator("main").text_content()
    rows = page.locator(".events li").all_text_contents()
    assert [row[:5] for row in rows] == sorted([row[:5] for row in rows]) and len(rows) == 6
    facts = {"name": re.search(r"Which (\S+) address does the phone use for each delivery\?", body).group(1),
             "changes": [], "parcels": []}
    for row in rows:
        at = minutes(row[:5])
        first = re.match(r".{5} phone asks and gets (\S+), TTL (\d+) min", row)
        change = re.match(r".{5} record changes to (\d+\.\d+\.\d+\.\d+?)(?:in \d+ min|now|\d+ min ago)$", row)
        if first:
            facts["cached"] = {"at": at, "address": first.group(1)}
            facts["ttl"] = int(first.group(2))
        elif change:
            facts["changes"].append({"at": at, "address": change.group(1)})
        else:
            facts["parcels"].append({"name": re.match(r".{5} (\w+) is delivered", row).group(1), "at": at})
    for group in page.get_by_role("group").filter(has_text="is delivered").all():
        facts["options"] = [line.strip() for line in group.locator("label").all_text_contents()]
    return facts


def read_route(page):
    assert "A lower metric is cheaper." in text(page)
    routes = []
    for label in page.locator("label.route").all():
        line = label.evaluate("node => { const copy = node.cloneNode(true); copy.querySelector('.bits').remove(); return copy.textContent; }")
        desk, metric, default, prefix, last = re.fullmatch(
            r"(\w+), metric (\d+) (Default route )?(\S+) up to (\S+) ", line).groups()
        value, length = rounds.prefix(prefix)
        assert last == rounds.dotted(value | rounds.M32 >> length)
        assert (default is not None) == (length == 0), line
        routes.append({"prefix": prefix, "desk": desk, "metric": int(metric)})
    parcels = []
    for label in page.locator(".parcels label").all():
        label.tap()
        name, address = page.locator("legend").last.text_content().split(" to ")
        assert label.text_content().startswith(name + " ")
        parcels.append({"name": name, "address": address})
    return {"routes": routes, "parcels": parcels}


READ = {"lease": read_lease, "cache": read_cache, "route": read_route}


def play(env, id):
    page = env.open()
    for seed in (0, 7, 0x1A2B3C4D, rounds.M32):
        go(page, link(id, seed))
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
        return [line.rsplit(" ", 1)[1] for line in page.locator(".cards button").all_text_contents()]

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
            assert page.locator(".clock").text_content() == rounds.clock(minute)
            assert "The record says " + says in page.locator(".timeline").text_content(), minute
            assert slider.get_attribute("aria-valuetext") == "%s, the record says %s" % (rounds.clock(minute), says)
            ages = page.locator(".events li .small").all_text_contents()
            assert ages == ["in %d min" % (at - minute) if at > minute else "%d min ago" % (minute - at) if at < minute
                            else "now" for at in times], (minute, ages)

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
                     row => [row.firstChild.textContent, row.textContent]))""")
            assert len(rulers) == 4
            for route, rows in zip(facts["routes"], rulers):
                value, length = rounds.prefix(route["prefix"])
                address = rounds.prefix(parcel["address"] + "/32")[0]
                assert len(rows) == 2
                for number, (marked, row) in zip((address, value), rows):
                    digits = "{:032b}".format(number)
                    assert row.replace(" ", "") == digits and len(row) == 35
                    assert marked.replace(" ", "") == digits[:length], (route, marked)
    # Both rows of a ruler have the same width, so the bits stand in columns.
    widths = page.evaluate(
        """[...document.querySelectorAll('.bits > span')].map(row => {
             const range = document.createRange(); range.selectNodeContents(row);
             return Math.round(range.getBoundingClientRect().width); })""")
    assert len(set(widths)) == 1 and 240 <= widths[0] <= 290, widths


# Answers and results.

def test_wrong_answers_give_nothing_away(env):
    page = env.open()
    for id in rounds.PHONE:
        seed = 9
        go(page, link(id, seed))
        facts = rounds.make(id, seed)
        right = rounds.solve(id, facts)
        code = rounds.code(id, seed, right)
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
        keys = solve(page, id, 4)
        assert len(keys) == 6 and all([name == PRESS[key] for key, name in keys]), keys
        shown = text(page)
        assert rounds.lesson(id) in shown
        for words in ("person who wears the badge", "answer view of this round", "from left to right", "Right."):
            assert words in shown, words
        assert page.evaluate("parseFloat(getComputedStyle(document.querySelector('.code b')).fontSize)") >= 32
        assert page.evaluate("[document.activeElement.tagName, document.activeElement.textContent]") == ["H2", "Your code"]
        # The answer that belongs to the code stays on the screen.
        assert page.locator("main button:enabled:visible").all_text_contents() == ["Practice " + NAMES[id]]
        assert page.locator("main input:enabled").count() == 0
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


def looks_right(page, where):
    wide = page.evaluate("document.scrollingElement.scrollWidth")
    assert wide <= page.viewport_size["width"], "%s is %d wide" % (where, wide)
    cut = page.evaluate(
        """[...document.querySelectorAll('main *')].filter(node => node.scrollWidth > node.clientWidth + 1
             && node.clientWidth && getComputedStyle(node).display !== 'inline').map(node => node.textContent)""")
    assert cut == [], (where, cut)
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
        page.get_by_role("link", name="All rounds").tap()
        page.wait_for_function("name => document.querySelector('h1').textContent === name", arg=START)
    page.wait_for_timeout(100)
    assert env.site.asked == loaded and later == [], (env.site.asked, later)
    assert page.evaluate("[document.cookie, localStorage.length, sessionStorage.length]") == ["", 0, 0]
    assert page.context.cookies() == []
    clean(page)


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
        shown = page.get_by_role("contentinfo").text_content()
        assert "This page is a game with invented data." in shown and "Nothing you do here leaves your phone." in shown
        assert page.get_by_role("contentinfo").is_visible()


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
    started = time.monotonic()
    failed = 0
    with sync_playwright() as playwright:
        browser = getattr(playwright, ENGINE).launch()
        print("%s %s" % (ENGINE, browser.version))
        site = Site()
        for name in TESTS:
            began = time.monotonic()
            error = run(browser, site, files(), [name])[name]
            print("%s %s %.1f s%s" % ("FAIL" if error else "ok", name, time.monotonic() - began,
                                       " " + repr(error)[:1500] if error else ""), flush=True)
            failed += error is not None
        browser.close()
    print("page: %d of %d tests failed, %d seeds a round, %.0f s" % (failed, len(TESTS), SAMPLE, time.monotonic() - started))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
