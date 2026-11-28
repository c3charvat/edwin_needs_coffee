# testkit.py
#
# Minimal test runner for MicroPython (unittest is not available on the board).
# A test is any module-level function named test_*; it passes unless it raises.

import sys
import time

## Options set by tests/run.py; hardware tests check these to decide whether to run.
options: dict[str, bool] = {"interactive": False, "relay": False}


class SkipTest(Exception):
    """!
    @brief Raise inside a test to skip it, with the reason as the message.
    """


def check(condition: bool, message: str = "check failed") -> None:
    """!
    @brief Fail the current test unless @p condition is true.
    @param condition Condition that must hold.
    @param message Failure message.
    @exception AssertionError If @p condition is false.
    """
    if not condition:
        raise AssertionError(message)


def check_close(actual: float, expected: float, tolerance: float, what: str = "value") -> None:
    """!
    @brief Fail the current test unless @p actual is within @p tolerance of @p expected.
    @param actual Measured value.
    @param expected Expected value.
    @param tolerance Allowed absolute difference.
    @param what Name of the value, used in the failure message.
    @exception AssertionError If the difference exceeds @p tolerance.
    """
    if abs(actual - expected) > tolerance:
        raise AssertionError(
            "{} = {} (expected {} +/- {})".format(what, actual, expected, tolerance)
        )


def run(modules: list) -> int:
    """!
    @brief Run every test_* function in the given modules, in name order per module.
    @param modules Imported test modules.
    @return Number of failed tests.
    """
    passed = failed = skipped = 0
    for module in modules:
        names = sorted(n for n in dir(module) if n.startswith("test_"))
        for name in names:
            func = getattr(module, name)
            start = time.ticks_ms()
            try:
                func()
            except SkipTest as e:
                skipped += 1
                print("SKIP  {} - {}".format(name, e))
                continue
            except Exception as e:  # Any exception is a test failure
                failed += 1
                print("FAIL  {} - {}".format(name, e))
                sys.print_exception(e)
                continue
            passed += 1
            print("PASS  {} ({} ms)".format(name, time.ticks_diff(time.ticks_ms(), start)))
    print("-" * 40)
    print("{} passed, {} failed, {} skipped".format(passed, failed, skipped))
    return failed
