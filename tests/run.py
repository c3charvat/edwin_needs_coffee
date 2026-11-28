# run.py
#
# Entry point for the on-target tests. run_tests.ps1 calls main() over mpremote.

import machine

from config import RELAY_ACTIVE_HIGH, RELAY_PIN
from tests import test_hardware, test_logic, testkit


def main(interactive: bool = False, relay: bool = False, hardware: bool = True) -> None:
    """!
    @brief Run all on-target tests.
    @param interactive Run tests that need someone to press buttons or watch outputs.
    @param relay Run tests that switch the heater SSR.
    @param hardware Run the hardware tests; False runs only the logic tests (bare Pico).
    @exception AssertionError If any test fails, so mpremote exits with an error.
    """
    machine.Pin(RELAY_PIN, machine.Pin.OUT, value=0 if RELAY_ACTIVE_HIGH else 1)  # Heater off
    testkit.options["interactive"] = interactive
    testkit.options["relay"] = relay
    failed = testkit.run([test_logic, test_hardware] if hardware else [test_logic])
    if failed:
        raise AssertionError("{} test(s) failed".format(failed))
