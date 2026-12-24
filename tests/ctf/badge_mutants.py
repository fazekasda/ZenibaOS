# SPDX-License-Identifier: Apache-2.0
"""Planted defects in apps/ctf/www/badge.js for test_badge_page.py. Each has to
make the named test fail. A pattern that is not found exactly once is an
error."""
import sys

from playwright.sync_api import sync_playwright

import test_badge_page as t

# (what is wrong, old, new, the test that has to notice)
MUTANTS = (
    ("an answer at the limit is refused", "> ANSWER_MAX) {", ">= ANSWER_MAX) {", "test_live_rounds"),
    ("an answer over the limit is sent", "> ANSWER_MAX) {", "> ANSWER_MAX + 1) {", "test_live_rounds"),
)


def main():
    caught = 0
    with sync_playwright() as playwright:
        browser = getattr(playwright, t.ENGINE).launch()
        for label, old, new, must in MUTANTS:
            files = t.files()
            source = files["badge.js"].decode()
            if source.count(old) != 1:
                print("FAIL %s: pattern found %d times" % (label, source.count(old)))
                continue
            files["badge.js"] = source.replace(old, new).encode()
            wrong = t.run(browser, files, must) is None
            caught += not wrong
            print("%s %s: %s" % ("FAIL" if wrong else "ok", label, must), flush=True)
        browser.close()
    print("mutants: %d caught of %d" % (caught, len(MUTANTS)))
    sys.exit(0 if caught == len(MUTANTS) else 1)


if __name__ == "__main__":
    main()
