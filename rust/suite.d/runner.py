"""MicroPython's tests/run-tests.py with the reference program as the oracle.

    runner.py TESTS_FOLDER RESULTS_FILE [arguments of run-tests.py]

Four things differ from a plain call:

- Expected output without a .exp file comes from the reference MicroPython and
  not from CPython, so floats and the feature level are those of the badge.
- The feature checks ask the reference too. Asked of our VM, they would skip
  tests for what is only not written yet, and they need `import sys` to start
  at all. A missing feature has to show as a failing test on a list.
- A test that skips itself counts as failed unless the reference skips it too.
  Else what our VM lacks, or raises NotImplementedError for, would vanish from
  the count.
- A run of our program that ends by a signal or does not end in time goes to
  the crash log. The runner turns both into output, where a listed test would
  pass them off as its expected failure.

The results go to RESULTS_FILE, one test a line with its status, for
suite-check, which decides.
"""

import importlib.util
import os
import subprocess
import sys
import threading
import types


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

    run_test = runner.run_micropython

    # How the last run of our program on this thread ended, if it died.
    ended = threading.local()
    program = os.path.abspath(os.environ["MICROPY_MICROPYTHON"])

    # The runner starts our program with check_output, but for the repl_ tests,
    # which are all on the never list and which it kills itself.
    def watched_check_output(command, *args, **kwargs):
        if os.path.abspath(command[0]) != program:
            return subprocess.check_output(command, *args, **kwargs)
        # The command-line tests set no limit and do not handle a timeout.
        unlimited = "timeout" not in kwargs
        kwargs.setdefault("timeout", runner.TEST_TIMEOUT)
        try:
            return subprocess.check_output(command, *args, **kwargs)
        except subprocess.CalledProcessError as error:
            if error.returncode < 0:
                ended.how = f"died by signal {-error.returncode}"
            raise
        except subprocess.TimeoutExpired as error:
            ended.how = f"did not end within {error.timeout:g} s"
            if unlimited:
                raise subprocess.CalledProcessError(1, command, error.output) from error
            raise

    runner.subprocess = types.SimpleNamespace(**vars(subprocess))
    runner.subprocess.check_output = watched_check_output

    def log_death(test):
        with open(os.environ["ZENIBA_CRASH_LOG"], "a") as file:
            file.write(f"{ended.how}: {test.test_file()}\n")

    # A test guards itself with print("SKIP") on a missing name, module or
    # NotImplementedError, and the runner believes it. SKIP-TOO-LARGE is the
    # same for memory. The runner also returns SKIP itself, for a repl_ test on
    # a host without a terminal to give it: that is no skip of the reference, so
    # it counts as failed here too, and repl_ tests are on the never list.
    def checked_run(pyb, args, test, is_special=False, is_feature_check=False):
        ended.how = None
        output = run_test(pyb, args, test, is_special, is_feature_check)
        if ended.how:
            log_death(test)
        if is_feature_check:
            return output
        if output in (b"SKIP\n", b"SKIP-TOO-LARGE\n") and output != run_reference(test):
            return b"zeniba: skipped, and the reference does not\n"
        # The runner ends the whole run on this line. Here it is one failed test.
        line = b"ImportError: no module named 'unittest'"
        return output.replace(line, b"zeniba: " + line)

    # As the runner works out expected output, and without touching
    # runner.MICROPYTHON, because the tests run in threads.
    def run_reference(test):
        try:
            output = subprocess.check_output(
                [reference, test.canonical_path()],
                cwd=os.path.dirname(test.path()),
                stderr=subprocess.STDOUT,
                timeout=runner.TEST_TIMEOUT,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            return None
        return runner.normalize_newlines(output)

    runner.run_micropython = checked_run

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
