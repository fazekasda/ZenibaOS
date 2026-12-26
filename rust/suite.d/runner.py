"""MicroPython's tests/run-tests.py with the reference program as the oracle.

    runner.py TESTS_FOLDER RESULTS_FILE [arguments of run-tests.py]

Two things differ from a plain call:

- Expected output without a .exp file comes from the reference MicroPython and
  not from CPython, so floats and the feature level are those of the badge.
- The feature checks ask the reference too. Asked of our VM, they would skip
  tests for what is only not written yet, and they need `import sys` to start
  at all. A missing feature has to show as a failing test on a list.

The results go to RESULTS_FILE, one test a line with its status, for
suite-check, which decides.
"""

import importlib.util
import os
import sys


def main():
    tests, results, *arguments = sys.argv[1:]
    reference = os.environ["ZENIBA_REFERENCE"]

    sys.path.insert(0, tests)
    spec = importlib.util.spec_from_file_location("run_tests", os.path.join(tests, "run-tests.py"))
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)

    # The runner passes CPython's own options, which the reference refuses.
    runner.CPYTHON3_CMD = [reference]

    feature_check = runner.run_feature_check

    # The checks run one after the other, before the threads of the tests.
    def feature_check_of_reference(*check):
        ours, runner.MICROPYTHON = runner.MICROPYTHON, reference
        try:
            return feature_check(*check)
        finally:
            runner.MICROPYTHON = ours

    runner.run_feature_check = feature_check_of_reference

    report = runner.create_test_report

    def keep_results(args, test_results, *rest):
        with open(results, "w") as file:
            for name, status, _reason in test_results:
                file.write(f"{name}\t{status}\n")
        return report(args, test_results, *rest)

    runner.create_test_report = keep_results

    sys.argv = ["run-tests.py", *arguments]
    try:
        runner.main()
    except SystemExit as end:
        # 1 is "some test failed", which the lists decide about.
        if end.code != 1 or not os.path.exists(results):
            raise


if __name__ == "__main__":
    main()
