# SPDX-License-Identifier: Apache-2.0
"""Tests for the badge's own copy of the page (badge.html, badge.js) in a real
browser, against the worker's own route code (badge_site.py). The rounds
themselves are tested in test_page.py, whose helpers play them here. The check
ctf-page-tests runs this file."""

import json
import re
import sys

import esprima
from playwright.sync_api import sync_playwright

import badge_site
import ranges
import relay
import test_page as t
import zones
from test_page import ENGINE, LIMIT, NAMES, SMALL, fits, heading, looks_right, rounds, seen, text, until, wake


def files():
    return {path.name: path.read_bytes() for path in sorted(t.WWW.iterdir())}


class Env:
    def __init__(self, browser, source):
        self.browser, self.source = browser, source
        self.contexts, self.badges = [], []

    def badge(self, **changes):
        badge = badge_site.Badge(self.source, **changes)
        self.badges.append(badge)
        return badge

    def phone(self, badge, fragment="", **options):
        """A phone of its own, with its own cookies."""
        settings = {"viewport": SMALL, "device_scale_factor": 2, "has_touch": True, "is_mobile": ENGINE != "firefox",
                    "proxy": {"server": badge.proxy}}
        settings.update(options)
        context = self.browser.new_context(**settings)
        self.contexts.append(context)
        context.set_default_timeout(LIMIT)
        context.add_init_script(
            "window.refused = []; document.addEventListener('securitypolicyviolation',"
            " e => window.refused.push(e.violatedDirective + ' ' + e.blockedURI));")
        page = context.new_page()
        page.problems = []
        page.on("pageerror", lambda error: page.problems.append(str(error)))
        page.goto(badge_site.ADDRESS + fragment)
        return page

    def close(self):
        for context in self.contexts:
            context.close()
        for badge in self.badges:
            badge.close()


def clean(page):
    assert page.problems == [] and page.evaluate("window.refused") == [], page.problems


def shows(page, words, limit=LIMIT):
    try:
        until(page, lambda: words in text(page), limit)
    except AssertionError:
        raise AssertionError("%r is not in %r" % (words, text(page)))


def join(page, nick):
    page.get_by_label("Nickname").fill(nick)
    wake(page)
    page.get_by_role("button", name="Join the game").tap()


def joined(page, nick):
    join(page, nick)
    shows(page, "You play as " + nick)
    wake(page)


def play(page, id):
    """Opens a round from the start view and gives the right answer."""
    page.get_by_role("button", name="Play " + NAMES[id]).tap()
    until(page, lambda: heading(page) == NAMES[id])
    wake(page)
    seed = int(page.evaluate("location.hash")[-8:], 16)
    facts = rounds.make(id, seed)
    t.answer_with(page, id, facts, rounds.solve(id, facts))
    return seed


def home(page):
    wake(page)
    page.get_by_role("link", name="All rounds").tap()
    until(page, lambda: heading(page) == t.START)
    wake(page)


def table(page):
    return seen(page, "tbody tr")


CONTACT = "Contact, if you want (email, handle, phone or link)"


def fields(page):
    return page.get_by_label("Your message"), page.get_by_label(CONTACT)


def leave_message(page, note="", contact=""):
    wake(page)
    for field, words in zip(fields(page), (note, contact)):
        field.fill(words)
    page.get_by_role("button", name="Send the message").tap()


def delivered(page, note="", contact=""):
    leave_message(page, note, contact)
    shows(page, "Delivered. The badge has saved your message.")
    assert [field.input_value() for field in fields(page)] == ["", ""], "the form is empty again"


def test_a_game(env):
    badge = env.badge()
    page = env.phone(badge)
    shows(page, "Nobody has points yet.")
    body = text(page)
    for words in ("This network has no internet.", "Your nickname and your points are public.", "Take a pseudonym and not your real name.",
                  "Season hamburg-1", "invented data"):
        assert words in body, words
    join(page, "  Ada ")
    shows(page, "You play as Ada")
    wake(page)
    assert "You have 0 points." in text(page) and page.get_by_label("Nickname").count() == 0
    points = 0
    for id, more in (("lease", 10), ("cache", 15), ("route", 20)):
        play(page, id)
        points += more
        shows(page, "The badge has saved your answer. You have %d points." % points)
        body = text(page)
        assert "Your flag: CTF{" in body and rounds.lesson(id) in body and page.locator(".code").count() == 0, body
        home(page)
        shows(page, "You have %d points." % points)
        assert table(page) == ["1 Ada %d" % points]
    assert badge.store.players == {"Ada": ["lease", "cache", "route"]}
    clean(page)
    # A second phone, a third one without a place, and what a visitor sees.
    other, third = env.phone(badge), env.phone(badge)
    join(other, "ADA")
    shows(other, "Somebody plays with this nickname now.")
    joined(other, "Bob")
    join(third, "Cyd")
    shows(third, "All places are taken.")
    assert table(third) == ["1 Ada 45"]
    play(other, "lease")
    shows(other, "You have 10 points.")
    third.get_by_role("button", name="Refresh the leaderboard").tap()
    until(third, lambda: table(third) == ["1 Ada 45", "2 Bob 10"])
    badge.admin("open", False)
    third.reload()
    shows(third, "No new players at the moment.")
    assert table(third) == ["1 Ada 45", "2 Bob 10"]
    clean(other)
    clean(third)


def test_a_reload_goes_on(env):
    badge = env.badge()
    page = env.phone(badge)
    joined(page, "Ada")
    play(page, "lease")
    shows(page, "You have 10 points.")
    fragment = page.evaluate("location.hash")
    page.reload()
    assert heading(page) == NAMES["lease"] and page.evaluate("location.hash") == fragment
    home(page)
    shows(page, "You play as Ada")
    assert "You have 10 points." in text(page)
    page.reload()
    shows(page, "You play as Ada")
    cookie, = page.context.cookies()
    assert (cookie["name"], cookie["sameSite"], cookie["domain"], len(cookie["value"])) == ("ctf", "Strict", "192.168.4.1", 32), cookie
    assert page.evaluate("[localStorage.length, sessionStorage.length]") == [0, 0]
    # The wearer ends the session. The same nickname brings the points back.
    badge.admin("end", 1)
    page.reload()
    second = page.context.new_page()
    second.goto(badge_site.ADDRESS)
    shows(second, "Take a pseudonym")
    joined(page, "Ada")
    assert "You have 10 points." in text(page)
    # A second tab that asks to join gets the session that the browser has.
    joined(second, "Ada")
    assert page.context.cookies()[0]["value"] == cookie["value"]
    clean(page)


def test_lost_replies(env):
    badge = env.badge()
    page = env.phone(badge)
    shows(page, "Nobody has points yet.")
    badge.lose.append("/api/join")
    join(page, "Ada")
    shows(page, "No answer from the badge.")
    assert "Trying again in 2 seconds." in text(page)
    shows(page, "You play as Ada")
    assert badge.admin("end", 2) == {"err": "sid"}, "one session"
    wake(page)
    badge.lose.append("/api/answer")
    play(page, "lease")
    shows(page, "No answer from the badge.")
    shows(page, "The badge had this answer already. You have 10 points.")
    assert badge.store.players == {"Ada": ["lease"]}


def test_tries_come_to_an_end(env):
    badge = env.badge()
    page = env.phone(badge)
    page.clock.install()
    page.reload()
    shows(page, "Nobody has points yet.")
    wake(page)

    def until_it_stops():
        def stopped():
            page.clock.fast_forward(8000)
            return page.get_by_role("button", name="Try again").count() == 1
        until(page, stopped)

    def quiet():
        page.wait_for_timeout(200)
        count = len(badge.asked)
        page.clock.fast_forward(600000)
        page.wait_for_timeout(300)
        assert len(badge.asked) == count, badge.asked[count:]

    # Many taps are still one chain of requests, and it ends.
    badge.away = True
    refresh = page.get_by_role("button", name="Refresh the leaderboard")
    count = len(badge.asked)
    for _ in range(4):
        refresh.tap()
    shows(page, "Trying again in 2 seconds.")
    until_it_stops()
    quiet()
    # One request for each tap and the 5 retries of one chain. The text above
    # can be that of the tap before, so the last tap's request may still be
    # under way here and a count cannot start after the taps. Four chains would
    # ask 24 times.
    assert len(badge.asked) - count <= 4 + 5, badge.asked[count:]
    badge.away = False
    page.get_by_role("button", name="Try again").tap()
    until(page, lambda: page.get_by_role("button", name="Try again").count() == 0)
    # The badge knows the player, but every reply was lost.
    badge.lose += ["/api/join"] * 6
    join(page, "Ada")
    until_it_stops()
    assert badge.lose == [] and page.get_by_label("Nickname").is_enabled()
    page.get_by_role("button", name="Try again").tap()
    shows(page, "You play as Ada")
    assert badge.admin("end", 2) == {"err": "sid"}, "one session"
    # A view that was left asks no more.
    badge.away = True
    refresh.tap()
    shows(page, "Trying again in 2 seconds.")
    t.go(page, "#lease.0000000b")
    quiet()
    clean(page)


def test_a_phone_that_is_away(env):
    badge = env.badge()
    page = env.phone(badge)
    joined(page, "Ada")
    badge.away = True
    play(page, "route")
    shows(page, "Is your phone still in its network? Trying again in 4 seconds.")
    assert "saved" not in text(page) and badge.store.players == {}
    badge.away = False
    shows(page, "The badge has saved your answer. You have 20 points.")
    home(page)
    shows(page, "You have 20 points.")


def test_a_store_that_fails(env):
    badge = env.badge()
    page = env.phone(badge)
    joined(page, "Ada")
    badge.store.refuse = [19, 28]
    play(page, "lease")
    shows(page, "The badge could not save this. Trying again in 2 seconds.")
    shows(page, "The badge has no room for more points.")
    assert "saved your answer" not in text(page)
    wake(page)
    page.get_by_role("button", name="Send it again").tap()
    shows(page, "The badge has saved your answer. You have 10 points.")


def test_names_are_text(env):
    badge = env.badge()
    page = env.phone(badge)
    joined(page, "<img src=x>")
    play(page, "lease")
    shows(page, "You have 10 points.")
    home(page)
    until(page, lambda: table(page) == ["1 <img src=x> 10"])
    shows(page, "You play as <img src=x>")
    assert page.locator("img").count() == 0
    clean(page)
    # Not every nickname is allowed.
    other = env.phone(badge)
    for nick in ("", "   ", "émile"):
        join(other, nick)
        shows(other, "Use 1 to 16 letters")


def test_a_round_from_the_badges_screen(env):
    """Its address opens the round without a session. It gets no points, and no
    code, as the badge takes none in hotspot mode."""
    badge = env.badge()
    page = env.phone(badge, "#lease.0000000b")
    facts = rounds.make("lease", 11)
    answer = rounds.solve("lease", facts)
    t.answer_with(page, "lease", facts, answer)
    shows(page, "This phone does not play this round, so it gets no points here. Join the game here, "
          "then open the round from your list.")
    assert page.locator("ol.code").count() == 0
    assert rounds.lesson("lease") not in page.locator("main").inner_text()
    # Another player's round costs no try.
    home(page)
    joined(page, "Ada")
    for _ in range(4):
        t.go(page, "#lease.0000000b")
        t.answer_with(page, "lease", facts, answer)
        shows(page, "This phone does not play this round")
        home(page)
    play(page, "lease")
    shows(page, "You have 10 points.")
    t.go(page, "#nothing")
    shows(page, "This address does not name a round.")
    clean(page)


def test_a_message(env):
    badge = env.badge()
    badge.worker.QUIET_MS = 0  # test_messages_one_after_another has the pause
    for phone, nick in ((env.phone(badge), "Ada"), (env.phone(badge), "Bob")):
        joined(phone, nick)
    # A visitor, while both places are taken and nobody else may start.
    badge.admin("open", False)
    page = env.phone(badge)
    posts = []
    page.on("request", lambda r: r.url.endswith("/api/message") and posts.append(r.post_data_json))
    shows(page, "No new players at the moment.")
    body = text(page)
    for words in ("Leave a message", "until they delete it", "stored there as plain text", "This hotspot is shared",
                  "does not appear on the leaderboard", "A contact is optional, and a public handle will do.",
                  "No reply comes through this page.", "0 of 280 bytes", "0 of 120 bytes"):
        assert words in body, words
    looks_right(page, "message")
    note, contact = fields(page)
    leave_message(page, "   ", "")
    shows(page, "Write a message or a contact first.")
    leave_message(page, "\u00e9" * 141)
    shows(page, "282 of 280 bytes. Too long.")
    shows(page, "This is too long.")
    leave_message(page, "", "\u20ac" * 41)
    shows(page, "123 of 120 bytes. Too long.")
    assert posts == [] and contact.input_value() == "\u20ac" * 41, "nothing was sent or cut"
    delivered(page, contact="synthetic handle")
    note.fill("x")
    assert "Delivered." not in text(page), "the news is about the last message"
    delivered(page, note="<img src=x onerror=alert(1)>\n\tsecond line\x0b")
    delivered(page, '"' * 280, "\\" * 120)
    assert [(m[0], m[1]) for m in badge.store.mail] == [
        ("", "synthetic handle"), ("<img src=x onerror=alert(1)>\n second line ", ""), ('"' * 280, "\\" * 120)], badge.store.mail
    subs = [m[2] for m in badge.store.mail]
    assert len(set(subs)) == 3 and all([re.fullmatch("[0-9a-f]{16}", s) for s in subs]), subs
    assert subs == [p["sub"] for p in posts] and page.locator("img").count() == 0
    # A lost reply, then a store that fails: one message each, with one ID.
    del posts[:]
    badge.lose.append("/api/message")
    leave_message(page, "lost reply")
    shows(page, "No answer from the badge.")
    assert note.input_value() == "lost reply" and note.is_disabled()
    shows(page, "Delivered.")
    badge.store.refuse_mail = [5]
    leave_message(page, "failing store")
    shows(page, "The badge could not save this.")
    shows(page, "Delivered.")
    assert [m[0] for m in badge.store.mail[3:]] == ["lost reply", "failing store"]
    assert len(posts) == 4 and posts[0] == posts[1] and posts[2] == posts[3] and posts[0]["sub"] != posts[2]["sub"], posts
    clean(page)


def test_messages_paused_and_full(env):
    badge = env.badge(inbox={"acceptMessages": False, "capacity": 1})
    page = env.phone(badge)
    shows(page, "Messages are paused at the moment.")
    assert page.get_by_label("Your message").is_hidden()
    refresh = page.get_by_role("button", name="Refresh the leaderboard")
    badge.admin("accept", True)
    refresh.tap()
    until(page, lambda: page.get_by_label("Your message").is_visible())
    delivered(page, "first")
    leave_message(page, "second")
    shows(page, "The badge has no room for another message.")
    badge.admin("accept", False)
    wake(page)
    page.get_by_role("button", name="Send the message").tap()
    shows(page, "Messages are paused at the moment. Your text is still here.")
    assert fields(page)[0].input_value() == "second"
    refresh.tap()
    until(page, lambda: page.get_by_label("Your message").is_hidden())
    badge.admin("accept", True)
    refresh.tap()
    until(page, lambda: page.get_by_label("Your message").is_visible())
    assert fields(page)[0].input_value() == "second" and [m[0] for m in badge.store.mail] == ["first"]
    clean(page)


def test_a_message_and_another_view(env):
    """What is typed stays, and so does the ID of a message on its way."""
    badge = env.badge()
    badge.worker.QUIET_MS = 0  # test_messages_one_after_another has the pause
    page = env.phone(badge)
    posts = []
    page.on("request", lambda r: r.url.endswith("/api/message") and posts.append(r.post_data_json))
    shows(page, "Nobody has points yet.")
    badge.lose.append("/api/message")
    leave_message(page, "on the way")
    shows(page, "No answer from the badge.")
    t.go(page, "#lease.0000000b")
    home(page)
    shows(page, "Not known to be delivered. Send it again.")
    note = fields(page)[0]
    assert note.input_value() == "on the way" and note.is_enabled() and len(posts) == 1
    page.get_by_role("button", name="Send the message").tap()
    shows(page, "Delivered.")
    assert len(posts) == 2 and posts[0] == posts[1] and [m[0] for m in badge.store.mail] == ["on the way"]
    # Changed text is another message.
    badge.away = True
    leave_message(page, "first words")
    shows(page, "Trying again in 2 seconds.")
    t.go(page, "#lease.0000000b")
    home(page)
    badge.away = False
    delivered(page, "other words")
    assert posts[-1]["sub"] != posts[2]["sub"]
    clean(page)


def test_messages_one_after_another(env):
    """The badge takes one new message in 5 seconds. The page waits by itself."""
    badge = env.badge()
    first, second = env.phone(badge), env.phone(badge)
    for page in (first, second):
        shows(page, "Nobody has points yet.")
    delivered(first, "first")
    leave_message(second, "second")
    shows(second, "The badge is busy. Trying again in 2 seconds.")
    shows(second, "Delivered. The badge has saved your message.")
    assert [m[0] for m in badge.store.mail] == ["first", "second"]
    # After all tries without an answer the page says what is safe to do.
    first.clock.install()
    first.reload()
    shows(first, "Nobody has points yet.")
    badge.away = True
    leave_message(first, "no answer")
    shows(first, "Trying again in 2 seconds.")
    assert "may have arrived" not in text(first)

    def stopped():
        first.clock.fast_forward(8000)
        return first.get_by_role("button", name="Try again").count() == 1

    until(first, stopped)
    shows(first, "The message may have arrived already. Sending the same text again is safe.")
    badge.away = False
    first.get_by_role("button", name="Try again").tap()
    shows(first, "Delivered.")
    assert [m[0] for m in badge.store.mail] == ["first", "second", "no answer"]
    clean(second)


LIVE = (("relay", "Relay Desk", relay), ("ranges", "Partial Delivery", ranges), ("zones", "Split Jurisdiction", zones))


def test_live_rounds(env):
    six = [{"id": id, "points": 10} for id in ("lease", "cache", "route", "relay", "ranges", "zones")]
    badge = env.badge(challenges=six)
    page = env.phone(badge)
    joined(page, "Ada")
    points = 0
    for id, name, module in LIVE:
        page.get_by_role("button", name="Play %s for 10 points" % name).tap()
        until(page, lambda: heading(page) == name)
        wake(page)
        seed = page.evaluate("location.hash").split(".")[1]
        body = text(page)
        assert module.HINT in page.evaluate("document.querySelector('details p').textContent"), "the module's hint"
        assert module.LESSON not in body and "macOS" in body and "Linux" in body and "Windows" in body, body
        assert seed in body and "192.168.4.1" in body and "Play it on a laptop" in body, body
        page.locator("summary").tap()
        fits(page, id)
        send = page.get_by_role("button", name="Send the answer")
        send.tap()
        shows(page, "Type the answer first.")
        page.get_by_label("Your answer").fill("nonsense")
        send.tap()
        shows(page, "That is not right.")
        assert module.LESSON not in text(page)
        # A request over the badge's limit is not sent: it would be closed.
        count = len(badge.asked)
        for long in ('"' * 150, "\u00e4" * 120):
            page.get_by_label("Your answer").fill(long)
            send.tap()
            shows(page, "That answer is too long for the badge.")
        # The edge: BODY_MAX bytes of the encoded request are sent, one more
        # is not. The field takes 200 characters, so some take two bytes.
        empty = len(json.dumps({"id": id, "seed": seed, "answer": ""}, separators=(",", ":")))
        page.get_by_label("Your answer").fill("\u00e4" * 20 + "a" * (217 - empty))
        send.tap()
        shows(page, "That answer is too long for the badge.")
        assert len(badge.asked) == count, badge.asked[count:]
        page.get_by_label("Your answer").fill("\u00e4" * 20 + "a" * (216 - empty))
        send.tap()
        shows(page, "That is not right.")
        assert len(badge.asked) == count + 1, badge.asked[count:]
        with badge.lock:
            round_ = badge.worker.W.web.live.round(1, id, int(seed, 16))
            answer = {"relay": lambda: round_._text, "ranges": lambda: round_._marks[1],
                      "zones": lambda: round_._receipt}[id]()
        page.get_by_label("Your answer").fill(answer.lower())
        send.tap()
        points += 10
        shows(page, "The badge has saved your answer. You have %d points." % points)
        body = text(page)
        assert "Your flag: CTF{" in body and module.LESSON in body, "the module's lesson"
        fits(page, id + " solved")
        home(page)
        shows(page, "Play %s again" % name)
    # A phone page without a badge knows no such round.
    clean(page)


def test_layout(env):
    badge = env.badge()
    for nick, scheme in (("W" * 16, "light"), ("Bob", "dark")):
        page = env.phone(badge, color_scheme=scheme)
        shows(page, "Season")
        looks_right(page, "start")
        assert page.get_by_label("Nickname").bounding_box()["height"] >= 44
        joined(page, nick)
        play(page, "lease")
        shows(page, "You have 10 points.")
        looks_right(page, "solved")
        home(page)
        until(page, lambda: nick in " ".join(table(page)))
        looks_right(page, "joined")
        for way, script in t.LARGER.items():
            page.evaluate(script, 200)
            fits(page, way)
            assert seen(page, "body")[0]
            page.reload()
            shows(page, "You play as")


def test_files(env):
    """What the static site must not get, and what no copy may have."""
    source = {name: env.source[name].decode() for name in ("badge.html", "badge.js", "index.html", "page.js")}
    assert "badge.js" not in source["index.html"] and "Nothing you do here leaves" not in source["badge.html"]
    assert "connect-src 'self'; img-src" in source["badge.html"] and source["badge.html"].count("'self'") == 3
    assert source["badge.html"].count("<script src=") == 3 and "//" not in source["badge.html"]
    esprima.parseScript(source["badge.js"])
    names = [token.value for token in t.tokens(env.source["badge.js"]) if token.type == "Identifier"]
    allowed = ("fetch", "cookie", "crypto")
    assert [word for word in t.FORBIDDEN if word in names and word not in allowed and word != "open"] == []
    sizes = [len(env.source[name]) for name in ("badge.html", "badge.js", "page.js", "rounds.js", "style.css")]
    assert sum(sizes) < 64 * 1024 and max([max(env.source[name]) for name in ("badge.html", "badge.js")]) < 128
    print("  the badge serves %d bytes" % sum(sizes))
    badge = env.badge()
    page = env.phone(badge)
    shows(page, "Season")
    asked = {path for method, path in badge.asked}
    assert asked == {"/", "/style.css", "/rounds.js", "/badge.js", "/page.js", "/api/me", "/api/board"}, asked


TESTS = {name: test for name, test in list(globals().items()) if name.startswith("test_")}

def run(browser, source, name):
    env = Env(browser, source)
    try:
        TESTS[name](env)
    except Exception as error:
        return error
    finally:
        env.close()


def main():
    failed = 0
    only = sys.argv[1:]
    with sync_playwright() as playwright:
        browser = getattr(playwright, ENGINE).launch()
        for name in TESTS:
            if only and name not in only:
                continue
            error = run(browser, files(), name)
            print("%s %s%s" % ("FAIL" if error else "ok", name, " " + repr(error)[:1500] if error else ""), flush=True)
            failed += error is not None
        browser.close()
    print("badge page: %d failed of %d tests" % (failed, len(only or TESTS)))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
