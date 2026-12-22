# SPDX-License-Identifier: Apache-2.0
"""Plants one defect at a time in apps/ctf/rounds.py. The named test of
test_rounds.py must fail for each. Runs on CPython:

    python3 tests/ctf/test_rounds_mutants.py
"""

import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
SOURCE = HERE.parent.parent / "apps" / "ctf" / "rounds.py"
SEEDS = "300"

ONE_ANSWER = "test_every_seed_has_one_answer_and_solve_finds_it"
MUTANTS = (
    ("the lowest metric wins instead of the longest prefix",
     [("        best = -1\n", "        best = -1000\n"),
      ("== 0 and length > best:\n                best = length\n",
       '== 0 and -facts["routes"][n]["metric"] > best:\n                best = -facts["routes"][n]["metric"]\n')],
     ONE_ANSWER),
    ("the first matching route wins",
     [("== 0 and length > best:", "== 0 and best < 0:")], ONE_ANSWER),
    ("the default route is the cheapest only sometimes",
     [("[1 + r.below(9)] + r.shuffle", "[1 + r.below(29)] + r.shuffle")], "test_shortcuts_fail"),
    ("an answer is still used at the minute it expires",
     [('>= facts["ttl"]:', '> facts["ttl"]:')], "test_cache_instants"),
    ("a change counts from the minute after",
     [('if change["at"] <= minute:', 'if change["at"] < minute:')], "test_cache_instants"),
    ("a second answer is not kept for its TTL",
     [('            since = parcel["at"]\n            address = record(facts, since)\n',
       '            address = record(facts, parcel["at"])\n'),
      # Without this no round would ever pass the rule for stored answers.
      ("if late and not used", "if not used")], ONE_ANSWER),
    ("deliveries can fall on an expiry or a change",
     [("5 * slot + i + 1})", "5 * slot})")], "test_no_delivery_falls_on_an_expiry_or_a_change"),
    ("the TTL does not matter in some rounds",
     [("if late and not used", "if not used")], "test_shortcuts_fail"),
    ("an answer that is stored again does not matter in some rounds",
     [('for i in again if used[i]', 'for i in range(3) if used[i]')], "test_an_answer_stored_again_matters"),
    ("all deliveries can use one address",
     [("if late and not used[0] == used[1] == used[2]:", "if late:")], "test_no_round_is_degenerate"),
    ("all parcels can go to one desk",
     [("min(levels) < max(levels) and ", "")], "test_no_round_is_degenerate"),
    ("transaction IDs are ignored",
     [('and card["xid"] == xid:', "and len(answer) == STEPS.index(step):")], ONE_ANSWER),
    ("either phone's discover card will do",
     [('if card.get("mac") == facts["phone"]["mac"]:', 'if "mac" in card:')], ONE_ANSWER),
    ("both phones can draw one transaction ID",
     [('r.other(65536, low))', 'low)'), ('"%04x%04x" % (r.below(65536), low)', '"%04x%04x" % (high, low)')], ONE_ANSWER),
    ("the cards can lie in the right order",
     [("if not at[0] < at[1] < at[2] < at[3]:", "if at:")], "test_no_round_is_degenerate"),
    ("the facts give the order of the cards away",
     [('        "cards": cards,\n', '        "cards": cards,\n        "order": order,\n')],
     "test_facts_have_the_documented_shape_and_nothing_else"),
    ("another generator constant",
     [("0x9E3779B9", "0x9E3779B1")], "test_vectors"),
    ("the badge does not show the second change",
     [('for change in facts["changes"]:\n            story', 'for change in facts["changes"][:1]:\n            story')],
     "test_cards_show_everything_needed"),
    ("the badge shows wrong metrics",
     [('(n, route["desk"], route["metric"])', '(n, route["desk"], route["metric"] + 1)')],
     "test_cards_show_everything_needed"),
    ("the badge shows one parcel name for every delivery",
     [('"  %s at %s" % (parcel["name"],', '"  %s at %s" % (facts["parcels"][0]["name"],')],
     "test_cards_show_everything_needed"),
    ("the badge says that the other phone carries the parcel",
     [('phone["name"] + "\'s phone carries the"', 'facts["other"]["name"] + "\'s phone carries the"')],
     "test_cards_show_everything_needed"),
    ("the badge asks for the cards of the other phone",
     [('phone["name"] + "\'s phone in the"', 'facts["other"]["name"] + "\'s phone in the"')],
     "test_cards_show_everything_needed"),
    ("classes are compared with ==",
     [("type(answer) is not list and type(answer) is not tuple", "type(answer) not in (list, tuple)")],
     "test_malformed_input_is_refused"),
    ("True counts as 1",
     [("if type(n) is not int]", "if not isinstance(n, int)]")], "test_malformed_input_is_refused"),
    ("a code is accepted in lower case",
     [("return code == encode(", "return code.upper() == encode(")], "test_one_code_is_accepted"),
)


def run(source):
    with tempfile.TemporaryDirectory() as directory:
        pathlib.Path(directory, "rounds.py").write_text(source)
        return subprocess.run(
            [sys.executable, str(HERE / "test_rounds.py"), SEEDS, directory],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=300)


def main():
    source = SOURCE.read_text()
    result = run(source)
    if result.returncode:
        sys.exit("the unchanged rounds fail:\n" + result.stdout)
    for name, edits, test in MUTANTS:
        mutant = source
        for old, new in edits:
            if mutant.count(old) != 1:
                sys.exit("%s: %r occurs %d times" % (name, old, mutant.count(old)))
            mutant = mutant.replace(old, new)
        result = run(mutant)
        if result.returncode != 1 or "FAIL %s " % test not in result.stdout:
            sys.exit("%s: %s did not fail:\n%s" % (name, test, result.stdout))
        print("caught:", name)
    print("%d mutants caught" % len(MUTANTS))


if __name__ == "__main__":
    main()
