# SPDX-License-Identifier: Apache-2.0
"""Planted defects for test_page.py.

Each mutant changes a copy of the files in apps/ctf/www/, and the named test
must then fail in the browser. A pattern that is not found exactly once is an
error, so a refactor cannot silently retire a mutant. A mutant with a syntax
error does not count, and every test needs at least one mutant."""

import multiprocessing
import os
import sys

import esprima
from playwright.sync_api import sync_playwright

import test_page

ROUNDS, PAGE, STYLE, INDEX = "rounds.js", "page.js", "style.css", "index.html"
END = "  show();\n})();\n"
SHOWN = "    shown = key;\n"

# (what is wrong, [(file, old, new)], the test that has to notice). An edit
# without an old text adds a file.
MUTANTS = (
    ("the hash multiplies floats", [(ROUNDS, "Math.imul(h ^ s.charCodeAt(i), 0x01000193)", "(h ^ s.charCodeAt(i)) * 0x01000193")],
     "test_vectors"),
    ("mixing shifts the sign in", [(ROUNDS, "Math.imul(z ^ (z >>> 15), 0x735A2D97)", "Math.imul(z ^ (z >> 15), 0x735A2D97)")], "test_vectors"),
    ("the code ignores the round", [(ROUNDS, '"code." + id + "."', '"code."')], "test_vectors"),
    ("an answer is renewed at its expiry", [(ROUNDS, "        since = parcel.at;\n", "        since += facts.ttl;\n")], "test_vectors"),
    ("the lowest metric wins", [(ROUNDS, "route.length > routes[best].length", "facts.routes[n].metric < facts.routes[best].metric")],
     "test_vectors"),
    ("the default route matches nothing", [(ROUNDS, "route.length === 0 || ", "")], "test_vectors"),
    ("two phones may share a number", [(ROUNDS, "v >= taken", "v > taken")], "test_sample_matches_python"),
    ("lease cards may lie in order", [(ROUNDS, "while (at[0] < at[1] && at[1] < at[2] && at[2] < at[3])", "while (false)")],
     "test_sample_matches_python"),
    ("parcels may share an address", [(ROUNDS, ".size === 3", ".size > 0")], "test_sample_matches_python"),
    ("an answer still counts when its age is the TTL", [(ROUNDS, "parcel.at - since >= facts.ttl", "parcel.at - since > facts.ttl")],
     "test_boundary_minutes"),
    ("a hint drifts", [(ROUNDS, "The default route holds them all.", "The default route holds all.")], "test_texts_match_python"),
    ("a lesson drifts", [(ROUNDS, "well before a planned move", "before a planned move")], "test_texts_match_python"),
    ("the hint is open from the start", [(PAGE, 'el("details", {}', 'el("details", { open: "" }')], "test_texts_match_python"),
    ("the first number is not checked", [(ROUNDS, "right.every(function (n, i) { return n === answer[i]; })",
                                          "right.slice(1).every(function (n, i) { return n === answer[i + 1]; })")],
     "test_only_the_right_answer_is_accepted"),
    ("the codes are compared", [(ROUNDS, "return answer.length === right.length && right.every(function (n, i) { return n === answer[i]; });",
                                 "return code(id, seed, answer) === code(id, seed, right);")],
     "test_a_wrong_answer_with_the_right_code_is_refused"),

    ("capitals pass in the address", [(PAGE, "{8})$/;", "{8})$/i;")], "test_malformed_fragments_show_the_start"),
    ("text after the seed passes", [(PAGE, "{8})$/;", "{8})/;")], "test_malformed_fragments_show_the_start"),
    ("a short seed passes", [(PAGE, "{8})$/;", "{1,8})$/;")], "test_malformed_fragments_show_the_start"),
    ("the note repeats the address", [(PAGE, '" Open the address or', 'location.hash + " Open the address or')],
     "test_malformed_fragments_show_the_start"),
    ("the address is inserted as HTML",
     [(PAGE, END, '  show();\n  view.insertAdjacentHTML("beforeend", decodeURIComponent(location.hash));\n})();\n'),
      (INDEX, "; require-trusted-types-for 'script'", "")], "test_malformed_fragments_show_the_start"),
    ("a changed address is ignored", [(PAGE, '  window.addEventListener("hashchange", show);\n', ""),
                                      (PAGE, '  window.addEventListener("popstate", show);\n', "")],
     "test_a_changed_fragment_loads_the_new_round"),
    ("the title keeps its first text", [(PAGE, '(match ? NAMES[match[1]] + " - " : "") + ', "")],
     "test_a_changed_fragment_loads_the_new_round"),
    ("a practice round looks like a badge's", [(PAGE, "{ practice: true }", "null")], "test_practice_rounds"),
    ("practice always has the same seed", [(PAGE, "Math.floor(Math.random() * 0x100000000)", "7")], "test_practice_rounds"),

    ("browsers fill in old choices", [(PAGE, 'name: name, autocomplete: "off"', "name: name")], "test_going_back_shows_the_state_of_the_round"),
    ("browsers fill in the old time", [(PAGE, 'id: "time", autocomplete: "off"', 'id: "time"')],
     "test_going_back_shows_the_state_of_the_round"),
    ("filled in choices are not noticed", [(PAGE, 'node.addEventListener("input", act)', 'node.addEventListener("change", act)')],
     "test_choices_that_a_browser_fills_in"),
    ("a filled in parcel is not noticed",
     [(PAGE, 'node.addEventListener("input", act)', 'node.addEventListener(name === "parcel" ? "change" : "input", act)')],
     "test_choices_that_a_browser_fills_in"),
    ("practice leaves no way back", [(PAGE, "history.pushState(", "history.replaceState(")], "test_practice_rounds"),
    ("a double tap reaches the result", [(PAGE, "        rest();\n        result.heading", "        result.heading")],
     "test_a_double_tap_stays_out_of_the_new_view"),
    ("a double tap reaches the new round", [(STYLE, ".rest { pointer-events: none; }\n", "")],
     "test_a_double_tap_stays_out_of_the_new_view"),
    ("a new view never answers", [(PAGE, 'view.className = ""; }, 500', 'view.className = ""; }, 5000')],
     "test_a_double_tap_stays_out_of_the_new_view"),
    ("a new round starts where the old one was scrolled", [(PAGE, "      window.scrollTo(0, 0);\n", "")],
     "test_a_changed_fragment_loads_the_new_round"),

    ("the facts of a card are not displayed", [(STYLE, ".card .data { font-size", ".card .data { display: none; font-size")],
     "test_lease_by_touch"),
    ("the facts of a card are transparent", [(STYLE, ".card .data { font-size", ".card .data { color: transparent; font-size")],
     "test_lease_by_touch"),
    ("the place of a card is not displayed", [(STYLE, ".card .place { ", ".card .place { display: none; ")],
     "test_lease_cards_can_be_taken_back"),
    ("the place of a card is outside the page", [(STYLE, ".card .place { ", ".card .place { position: absolute; left: -99rem; ")],
     "test_lease_cards_can_be_taken_back"),
    ("no card shows a MAC", [(PAGE, "(card.mac || card.ip)", '(card.ip || "")')], "test_lease_by_touch"),
    ("the other phone is not named", [(PAGE, "facts.other.name + \"'s phone joins too.", "\"Another phone joins too.")], "test_lease_by_touch"),
    ("the TTL is missing", [(PAGE, '" with TTL " + facts.ttl + " min"', '""')], "test_cache_by_touch"),
    ("a rule is missing", [(PAGE, '          el("li", {}, "It keeps an answer until its age is the TTL, to the minute, and does not ask before."),\n', "")],
     "test_cache_by_touch"),
    ("a rule is false", [(PAGE, "A change counts from its minute.", "A change counts one minute later.")], "test_cache_by_touch"),
    ("a paragraph tells the answer",
     [(PAGE, "    play.append.apply(play, round.nodes);\n",
       '    play.append.apply(play, round.nodes);\n    play.append(el("p", {}, Rounds.solve(id, Rounds.make(id, seed)).join(" ")));\n')],
     "test_route_by_touch"),
    ("events lie out of order", [(PAGE, "    events.sort(function (a, b) { return a.at - b.at; });\n", "")], "test_cache_by_touch"),
    ("prefixes and ranges are not displayed", [(STYLE, ".route .data { display: block; }", ".route .data { display: none; }")],
     "test_route_by_touch"),
    ("prefixes and ranges are faded out", [(STYLE, ".route .data { display: block; }", ".route .data { display: block; opacity: 0; }")],
     "test_route_by_touch"),
    ("every parcel shows the same desk", [(PAGE, "facts.routes[picked[i]].desk", "facts.routes[picked[current]].desk")],
     "test_parcels_keep_their_desks"),
    ("the default route is not marked", [(PAGE, 'range.length ? "" : "Default route "', '""')], "test_route_by_touch"),
    ("a range ends at its start", [(PAGE, "Rounds.dotted(range.last)", "Rounds.dotted(range.value)")], "test_route_by_touch"),
    ("a fifth card can be chosen", [(PAGE, "picked.length < 4", "picked.length < 5")], "test_lease_cards_can_be_taken_back"),
    ("a card cannot be taken back", [(PAGE, "if (at >= 0) picked.splice(at, 1);", "if (at >= 0) return;")],
     "test_lease_cards_can_be_taken_back"),
    ("a change counts one minute late", [(ROUNDS, "change.at <= minute", "change.at < minute")], "test_timeline"),
    ("the next event is the present one", [(PAGE, "at < now : at > now", "at < now : at >= now")], "test_timeline"),
    ("the hand stands still", [(PAGE, "      hand.style.left = ", "      hand.title = ")], "test_timeline"),
    ("the hand lies over the label", [(STYLE, "height: 42px;", "height: 34px;")], "test_timeline"),
    ("the timeline bar is not displayed", [(STYLE, ".lanes .part { ", ".lanes .part { display: none; ")], "test_timeline"),
    ("the timeline bar has no height", [(STYLE, "top: 0; height: 16px;", "top: 0; height: 0;")], "test_timeline"),
    ("the bar has one color", [(STYLE, ".lanes .part:nth-child(2) { background: var(--line); }\n", "")], "test_timeline"),
    ("the slider moves nothing", [(PAGE, '    slider.addEventListener("input", function () { move(Number(slider.value)); });\n', "")],
     "test_timeline"),
    ("the slider reads out minutes", [(PAGE, "clock(minute) + \", the record says \" + address", "minute")], "test_timeline"),
    ("the ruler marks too few bits", [(PAGE, "bits.slice(0, marked)", "bits.slice(0, marked - 1)")], "test_ruler"),
    ("the marked bits look like the others", [(STYLE, ".bits b { padding: .1em 0; background: var(--mark); color: var(--on-mark);",
                                               ".bits b { padding: .1em 0; color: var(--soft);")], "test_ruler"),
    ("the ruler has lost its second half", [(PAGE, "[0, 8, 16, 24].map", "[0, 8].map")], "test_ruler"),
    ("the ruler stays at the first parcel", [(PAGE, "Rounds.prefix(parcel.address", "Rounds.prefix(facts.parcels[0].address")], "test_ruler"),

    ("a wrong answer gives its first error away",
     [(PAGE, '" is not right. Look', '" is not right" + (answer[0] === Rounds.solve(id, Rounds.make(id, seed))[0] ? "" : " at the start") + ". Look')],
     "test_wrong_answers_give_nothing_away"),
    ("an attribute marks the right desk",
     [(PAGE, "      return choice;\n    });\n    const chosen", '      choice.setAttribute("data-n", Rounds.solve("route", facts)[0] === n);\n      return choice;\n    });\n    const chosen')],
     "test_wrong_answers_give_nothing_away"),
    ("a changed answer is still called wrong", [(PAGE, "function (text) { status.textContent = text; }", "function (text) { if (text) status.textContent = text; }")],
     "test_wrong_answers_give_nothing_away"),
    ("an open choice counts as wrong", [(PAGE, "if (answer.indexOf(null) >= 0)", "if (false)")], "test_wrong_answers_give_nothing_away"),
    ("every answer gets its code", [(PAGE, "!Rounds.check(id, seed, answer)", "false")], "test_wrong_answers_give_nothing_away"),
    ("a button has only its letter", [(PAGE, 'U: "UP"', 'U: "U"')], "test_result"),
    ("the lesson is missing", [(PAGE, "Rounds.LESSONS[id]", '""')], "test_result"),
    ("the answer can change under its code", [(PAGE, "node.disabled = true", "node.disabled = false")], "test_result"),
    ("the locked choice is not marked", [(STYLE, ".events input:checked + span, input + span.chosen { background: var(--mark); color: var(--on-mark); }\n", "")], "test_result"),
    ("a locked button looks like any other", [(STYLE, "button.plain:disabled { border: 2px dashed var(--line);", "button.plain:disabled {")],
     "test_result"),
    ("the other parcels are locked away", [(PAGE, "locks: choices,", "locks: choices.concat(tabs),")], "test_result"),
    ("the slider is locked away", [(PAGE, "locks: locks,", "locks: locks.concat(slider),")], "test_result"),
    ("the event buttons are dead after a right answer",
     [(PAGE, "        check.hidden = true;\n",
       '        check.hidden = true;\n        if (id === "cache") play.addEventListener("click", function (e) { e.stopPropagation(); }, true);\n')],
     "test_result"),
    ("the next parcel is dead after a right answer",
     [(PAGE, "        check.hidden = true;\n",
       '        check.hidden = true;\n        if (id === "route") play.addEventListener("click", function (e) { e.stopPropagation(); }, true);\n')],
     "test_result"),
    ("the code stands from right to left", [(STYLE, "\n.code { ", "\n.code { flex-direction: row-reverse; ")], "test_result"),
    ("the code is not displayed", [(STYLE, "\n.code { ", "\n.code { visibility: hidden; ")], "test_result"),
    ("the names of the buttons are tiny", [(STYLE, "font-size: .75rem; font-weight: 700; text-align: center;",
                                             "font-size: 1px; font-weight: 700; text-align: center;")], "test_result"),
    ("the focus stays on the hidden button", [(PAGE, "        result.heading.focus();\n", "")], "test_result"),
    ("a wide code needs two rows", [(STYLE, "font-size: .75rem; font-weight: 700; text-align: center;",
                                    "font-size: 1rem; font-weight: 700; text-align: center;")], "test_result"),
    ("the code is small", [(STYLE, "font-size: 2.25rem", "font-size: 1rem")], "test_result"),

    ("cards are not buttons", [(PAGE, 'el("button", { type: "button", class: style }', 'el("div", { role: "button", class: style }')],
     "test_keyboard"),
    ("the focus is invisible", [(STYLE, ":focus-visible { outline: 3px solid var(--text); outline-offset: 2px; }", ":focus-visible { outline: none; }")],
     "test_keyboard"),
    ("results are not announced", [(PAGE, '{ role: "status" }', "{}")], "test_names_and_roles"),
    ("addresses do not label their choice", [(PAGE, 'group.append(el("label", { class: "choice" }, choice', 'group.append(el("div", { class: "choice" }, choice')],
     "test_names_and_roles"),
    ("the ruler is read out bit by bit", [(PAGE, '{ class: "bits", "aria-hidden": "true" }', '{ class: "bits" }')], "test_names_and_roles"),
    ("the ruler is wider than the phone", [(STYLE, ".bits { display: flex; flex-wrap: wrap;", ".bits { display: flex; padding-left: 2rem;")], "test_layout"),
    ("an address breaks over two lines", [(STYLE, ".data { display: inline-block;", ".data { display: inline-block; width: 6rem;")],
     "test_names_stay_in_one_piece"),
    ("an address breaks where the line ends", [(STYLE, ".data { display: inline-block;", ".data {")], "test_names_stay_in_one_piece"),
    ("long names never break", [(STYLE, ".data { display: inline-block; }", ".data { white-space: nowrap; }"),
                                 (PAGE, 'node.append(part, i % 2 ? el("wbr") : "")', "node.append(part)")],
     "test_large_text"),
    ("addresses break inside a number", [(STYLE, ".data { display: inline-block; }", ".data { display: inline-block; word-break: break-word; }"),
                                                (PAGE, 'node.append(part, i % 2 ? el("wbr") : "")', "node.append(part)")], "test_large_text"),
    ("the last buttons of the code stand apart", [(STYLE, ".code { justify-content: flex-start; ", ".code { ")], "test_large_text"),
    ("the code never wraps", [(STYLE, ".pair, .parcels, .code { display: flex; flex-wrap: wrap;", ".pair, .parcels, .code { display: flex;")],
     "test_large_text"),
    ("large bits run out of the page", [(STYLE, ".bits { display: flex; flex-wrap: wrap;", ".bits { display: flex;")], "test_large_text"),
    ("small text is pale", [(STYLE, "--soft: #3a4a37", "--soft: #7a8a77")], "test_layout"),
    ("small text is dim in the dark", [(STYLE, "--soft: #b4c8ab", "--soft: #6f806a")], "test_layout"),
    ("a choice is too low for a finger", [(STYLE, "  min-height: 2.75rem;\n  margin: .35rem 0;\n  padding: .3rem .6rem;",
                                           "  margin: .35rem 0;\n  padding: 0 .6rem;")], "test_layout"),
    ("the dark colors are gone", [(STYLE, "(prefers-color-scheme: dark)", "(prefers-color-scheme: none)")], "test_layout"),

    ("the page calls home", [(PAGE, END, '  show();\n  fetch("ping").catch(function () {});\n})();\n')], "test_no_request_after_loading"),
    ("a solved round loads a picture", [(PAGE, '    const heading = el("h2"', '    new Image().src = "solved.png";\n    const heading = el("h2"'),
                                        (INDEX, "img-src data:", "img-src 'self' data:")], "test_no_request_after_loading"),
    ("the page remembers the round", [(PAGE, SHOWN, SHOWN + '    localStorage.setItem("last", key);\n')], "test_no_request_after_loading"),
    ("the page cannot be zoomed", [(INDEX, "initial-scale=1", "initial-scale=1, user-scalable=no")], "test_head"),
    ("the icon is looked for", [(INDEX, '<link rel="icon" href="data:,">\n', "")], "test_head"),
    ("the policy allows requests", [(INDEX, "default-src 'none'", "default-src *")], "test_policy"),
    ("the policy allows inline styles", [(INDEX, "style-src 'self'", "style-src 'self' 'unsafe-inline'")], "test_policy"),
    ("a font comes from elsewhere", [(STYLE, ":root {\n  --back: #ffffff;", '@import "https://fonts.example/a.css";\n:root {\n  --back: #ffffff;')],
     "test_no_external_reference"),
    ("a script comes from elsewhere", [(INDEX, '<script src="rounds.js"', '<script src="//cdn.example/rounds.js"')], "test_no_external_reference"),
    ("the view is cleared through HTML", [(PAGE, "while (view.firstChild) view.removeChild(view.firstChild);", 'view.innerHTML = "";')],
     "test_no_external_reference"),
    ("an operator from 2020", [(PAGE, "history.state && history.state.practice)", "history.state?.practice)")], "test_old_browsers"),
    ("a method from 2020", [(PAGE, "while (view.firstChild) view.removeChild(view.firstChild);", "view.replaceChildren();")], "test_old_browsers"),
    ("a flex gap", [(STYLE, ".route .name { display: flex;", ".route .name { display: flex; gap: .5rem;")], "test_old_browsers"),
    ("a control appears on hover", [(STYLE, ".link { text-decoration: none; }", ".link { opacity: 0; }\n.link:hover { opacity: 1; }")],
     "test_no_hover_and_no_motion"),
    ("the hand glides", [(STYLE, ".lanes .hand { ", ".lanes .hand { transition: left 1s; ")], "test_no_hover_and_no_motion"),
    ("the files grow past 40 KiB", [(ROUNDS, '"use strict";\n', '"use strict";\n' + "// More.\n" * 1000)], "test_sizes_and_names"),
    ("the store refuses a name", [(".extra.js", None, "// SPDX-License-Identifier: Apache-2.0\n")], "test_sizes_and_names"),
    ("nothing says that the data stays", [(INDEX, "Nothing you do here leaves your phone.", "Have fun.")], "test_the_page_says_what_it_is"),
    ("the notice is hidden", [(STYLE, "footer { ", "footer { display: none; ")], "test_the_page_says_what_it_is"),
)


# The other engines fill in nothing when a test goes back.
CHROMIUM = ("browsers fill in old choices", "browsers fill in the old time")
if test_page.ENGINE != "chromium":
    MUTANTS = tuple([mutant for mutant in MUTANTS if mutant[0] not in CHROMIUM])


def start():
    """Each process has its own browser and server."""
    # The defects of the generator show in far fewer rounds.
    test_page.SAMPLE = 300
    global browser, site
    browser = getattr(sync_playwright().start(), test_page.ENGINE).launch()
    site = test_page.Site()


def problem(number):
    _, edits, must = MUTANTS[number]
    files = test_page.files()
    for name, old, new in edits:
        if old is None:
            files[name] = new.encode()
            continue
        source = files[name].decode()
        if source.count(old) != 1:
            return "pattern found %d times in %s: %r" % (source.count(old), name, old)
        files[name] = source.replace(old, new).encode()
    if must != "test_old_browsers":
        for name, body in files.items():
            if name.endswith(".js"):
                esprima.parseScript(body.decode())
    if test_page.run(browser, site, files, [must])[must] is None:
        return "not caught by " + must
    return None


def main():
    untested = set(test_page.TESTS) - {must for _, _, must in MUTANTS}
    if test_page.ENGINE != "chromium":
        untested.discard("test_going_back_shows_the_state_of_the_round")
    assert not untested, untested
    workers = min(int(os.environ.get("NIX_BUILD_CORES") or 0) or os.cpu_count(), 8)
    caught = 0
    with multiprocessing.get_context("spawn").Pool(workers, start) as pool:
        results = pool.imap(problem, range(len(MUTANTS)))
        for label, _, must in MUTANTS:
            # A defect that makes the generator loop would hang here.
            wrong = results.next(timeout=300)
            caught += wrong is None
            print("%s %s: %s" % ("FAIL" if wrong else "ok", label, wrong or must), flush=True)
    print("mutants: %d caught of %d" % (caught, len(MUTANTS)))
    return 0 if caught == len(MUTANTS) else 1


if __name__ == "__main__":
    sys.exit(main())
