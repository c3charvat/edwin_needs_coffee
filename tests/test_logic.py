# test_logic.py
#
# On-target tests for the pure logic (no hardware). Running these on the Pico checks
# behaviour under MicroPython's single-precision floats and its own json/os modules.

import os

from config import (
    AUTOTUNE_RULE,
    INTEGRAL_BAND_C,
    SETPOINT_MAX_C,
    SETPOINT_MIN_C,
    SETPOINT_STEP_C,
)
from lib.autotune import DONE, FAILED, RelayAutotune
from lib.max.max31865 import pt100_to_celsius
from lib.pid import PID
from lib.settings import Settings, snap_and_clamp
from tests.testkit import check, check_close

_TEST_SETTINGS = "/test_settings.json"


class Boiler:
    """!
    @brief Crude three-mass boiler model: heating element -> water -> sensor (with lag).
    """

    def __init__(self) -> None:
        """!
        @brief Start everything at a 20 C ambient.
        """
        self.element: float = 20.0
        self.water: float = 20.0
        self.sensor: float = 20.0

    def step(self, duty: float) -> float:
        """!
        @brief Advance the model by one second.
        @param duty Heater duty in percent.
        @return Sensor temperature in degrees C.
        """
        self.element += (duty / 100 * 1200 - (self.element - self.water) * 20) / 400
        self.water += ((self.element - self.water) * 20 - (self.water - 20) * 1.5) / 1500
        self.sensor += (self.water - self.sensor) / 8
        return self.sensor


def _celsius(r: float) -> float:
    """!
    @brief pt100_to_celsius() that fails the test if the result is None.
    @param r Resistance in ohms.
    @return Temperature in degrees C.
    """
    temp = pt100_to_celsius(r)
    assert temp is not None, "pt100_to_celsius({}) returned None".format(r)
    return temp


def _autotune(setpoint: float) -> RelayAutotune:
    """!
    @brief Run an autotune to completion on the simulated boiler.
    @param setpoint Autotune setpoint in degrees C.
    @return The finished tuner.
    """
    boiler = Boiler()
    tuner = RelayAutotune(setpoint, rule=AUTOTUNE_RULE)
    temp = boiler.sensor
    for _ in range(5000):
        if not tuner.running:
            break
        temp = boiler.step(tuner.update(temp, 1.0))
    return tuner


def _remove(path: str) -> None:
    """!
    @brief Delete a file if it exists.
    @param path File to delete.
    """
    try:
        os.remove(path)
    except OSError:
        pass


def test_pt100_known_points() -> None:
    """!
    @brief IEC 60751 reference points convert correctly.
    """
    check_close(_celsius(100.0), 0.0, 0.01, "T(100 ohm)")
    check_close(_celsius(138.506), 100.0, 0.05, "T(138.506 ohm)")
    check_close(_celsius(175.856), 200.0, 0.1, "T(175.856 ohm)")


def test_pt100_fault_values_are_out_of_range() -> None:
    """!
    @brief Open/shorted sensor readings land outside the controller's valid range.
    """
    check(_celsius(430.0) > 500, "open circuit (full scale) should read very hot")
    check(_celsius(0.0) < -200, "short circuit should read very cold")
    check(pt100_to_celsius(1000.0) is None, "beyond the equation's domain should be None")


def test_setpoint_snap_and_clamp() -> None:
    """!
    @brief Setpoints snap to the step size and stay within the configured range.
    """
    args = (SETPOINT_MIN_C, SETPOINT_MAX_C, SETPOINT_STEP_C)
    check_close(snap_and_clamp(93.3, *args), 93.5, 1e-6, "snap 93.3")
    check_close(snap_and_clamp(93.2, *args), 93.0, 1e-6, "snap 93.2")
    check_close(snap_and_clamp(SETPOINT_MIN_C - 10, *args), SETPOINT_MIN_C, 1e-6, "below min")
    check_close(snap_and_clamp(SETPOINT_MAX_C + 10, *args), SETPOINT_MAX_C, 1e-6, "above max")
    value = SETPOINT_MIN_C
    for _ in range(int((SETPOINT_MAX_C - SETPOINT_MIN_C) / SETPOINT_STEP_C) + 5):
        value = snap_and_clamp(value + SETPOINT_STEP_C, *args)
    check_close(value, SETPOINT_MAX_C, 1e-6, "after repeated + presses")


def test_settings_save_and_load() -> None:
    """!
    @brief Settings survive a save/load round trip, including overwriting an existing file.
    """
    _remove(_TEST_SETTINGS)
    try:
        saved = Settings(_TEST_SETTINGS, 93.0, 1.0, 2.0, 3.0)
        check(not saved.load(), "load() should return False when no file exists")
        saved.setpoint, saved.kp, saved.ki, saved.kd = 95.5, 11.5, 0.035, 270.0
        saved.save()
        saved.save()  # Second save must replace the existing file

        loaded = Settings(_TEST_SETTINGS, 0.0, 0.0, 0.0, 0.0)
        check(loaded.load(), "load() should return True after save()")
        check_close(loaded.setpoint, 95.5, 1e-4, "setpoint")
        check_close(loaded.kp, 11.5, 1e-4, "kp")
        check_close(loaded.ki, 0.035, 1e-6, "ki")
        check_close(loaded.kd, 270.0, 1e-3, "kd")
    finally:
        _remove(_TEST_SETTINGS)
        _remove(_TEST_SETTINGS + ".tmp")


def test_settings_reject_bad_values() -> None:
    """!
    @brief Invalid or corrupt saved values fall back to the defaults.
    """
    try:
        with open(_TEST_SETTINGS, "w") as f:
            f.write('{"setpoint": "hot", "kp": true, "ki": 0.2}')
        settings = Settings(_TEST_SETTINGS, 93.0, 4.0, 0.05, 10.0)
        check(settings.load(), "a readable file should load")
        check_close(settings.setpoint, 93.0, 1e-6, "setpoint (string ignored)")
        check_close(settings.kp, 4.0, 1e-6, "kp (bool ignored)")
        check_close(settings.ki, 0.2, 1e-6, "ki (valid number used)")

        with open(_TEST_SETTINGS, "w") as f:
            f.write("{not json")
        check(not settings.load(), "corrupt JSON should not load")
    finally:
        _remove(_TEST_SETTINGS)


def test_autotune_finds_gains() -> None:
    """!
    @brief The relay autotune completes on the simulated boiler with sane gains.
    """
    tuner = _autotune(93.0)
    check(tuner.state == DONE, "autotune ended in state '{}': {}".format(tuner.state, tuner.message))
    check(tuner.kp > 0 and tuner.ki > 0 and tuner.kd > 0, "gains must be positive")
    check(60 < tuner.tu < 400, "Tu = {} s is implausible for the model".format(tuner.tu))


def test_autotuned_pid_does_not_overshoot() -> None:
    """!
    @brief Autotuned gains plus the integral band reach the setpoint from cold without
           significant overshoot (mirrors the control loop in main.py).
    """
    setpoint = 93.0
    tuner = _autotune(setpoint)
    check(tuner.state == DONE, "autotune failed: " + tuner.message)
    pid = PID(tuner.kp, 0.0, tuner.kd, setpoint=setpoint, sample_time=None, output_limits=(0, 100))
    boiler = Boiler()
    temp = boiler.sensor
    peak = temp
    for _ in range(3000):
        pid.Ki = tuner.ki if abs(setpoint - temp) < INTEGRAL_BAND_C else 0.0
        temp = boiler.step(pid(temp, dt=1.0) or 0.0)
        peak = max(peak, temp)
    check(peak - setpoint < 1.0, "overshoot {:.2f} C".format(peak - setpoint))
    check_close(temp, setpoint, 0.2, "final temperature")


def test_autotune_abort_and_timeout() -> None:
    """!
    @brief Aborting or timing out stops the test and turns the heater off.
    """
    tuner = RelayAutotune(93.0)
    tuner.abort("Cancelled")
    check(tuner.state == FAILED and tuner.message == "Cancelled", "abort() should fail the run")
    check(tuner.update(20.0, 1.0) == 0.0, "a stopped autotune must output 0% duty")

    tuner = RelayAutotune(93.0, timeout_s=5.0)
    for _ in range(10):
        tuner.update(20.0, 1.0)
    check(tuner.state == FAILED and tuner.message == "Timed out", "should time out")


def test_autotune_rejects_unknown_rule() -> None:
    """!
    @brief An unknown tuning rule raises ValueError.
    """
    try:
        RelayAutotune(93.0, rule="made_up")
    except ValueError:
        return
    raise AssertionError("ValueError not raised")


def test_pid_output_limits() -> None:
    """!
    @brief The PID output stays within 0-100% for large errors either way.
    """
    pid = PID(4.0, 0.05, 10.0, setpoint=93.0, sample_time=None, output_limits=(0, 100))
    check(pid(20.0, dt=1.0) == 100, "far below setpoint should give 100%")
    pid.reset()
    check(pid(120.0, dt=1.0) == 0, "far above setpoint should give 0%")


def test_display_full_and_partial_refresh_sequence() -> None:
    """!
    @brief The display driver refreshes as GxEPD2 does for this panel.

    Full refresh first and after every full_every partial ones, using the built-in
    waveform (0xF7); partial refreshes (0xCF) load the partial waveform once after each
    full refresh and never touch the voltage, VCOM or ping-pong registers; after every
    refresh both RAMs hold the image, sent inverted (framebuffer 1 = black, RAM 1 = white).
    changed() reports whether the framebuffer differs from what was sent.
    """
    import uasyncio as asyncio
    from lib.epaper2in9 import EPD

    sent = []  # [command, data] pairs, as the panel receives them
    dc_level = [0]

    def dc(value=None):
        if value is not None:
            dc_level[0] = value
        return dc_level[0]

    def idle_pin(value=None):  # CS/RST output, and BUSY input that is never busy
        return 0

    class FakeSPI:
        def write(self, buf) -> None:
            if dc_level[0] == 0:
                sent.append([buf[0], b""])
            else:
                sent[-1][1] += bytes(buf)

    epd = EPD(FakeSPI(), idle_pin, dc, idle_pin, idle_pin, full_every=2)
    image = b"\x7f" + b"\xff" * (128 * 296 // 8 - 1)  # Top-left pixel black, rest white

    async def refresh(full: bool) -> str:
        epd.fill(0)
        epd.pixel(0, 0, 1)
        check(epd.changed() == (epd._partials < 0), "changed() wrong before refresh")
        sent.clear()
        epd.show(full)
        await epd.updated()
        await epd.wait()
        check(not epd.changed(), "changed() should be False after sending the image")

        commands = [command for command, _ in sent]
        for register in (0x03, 0x04, 0x2C, 0x37, 0x3F):
            check(register not in commands, "register 0x{:02x} written".format(register))
        activate = commands.index(0x20)
        update = [data for command, data in sent[:activate] if command == 0x22]
        ram_before = [c for c, d in sent[:activate] if c in (0x24, 0x26)]
        ram_after = [c for c, d in sent[activate:] if c in (0x24, 0x26)]
        check(ram_after == [0x26, 0x24], "RAMs not rewritten after refresh")
        check(all(d == image for c, d in sent if c in (0x24, 0x26)), "wrong RAM image")
        if update == [b"\xf7"]:
            check(ram_before == [0x26, 0x24], "full refresh must write both RAMs first")
            check(0x32 not in commands, "full refresh must use the built-in waveform")
            return "full"
        check(update == [b"\xcf"], "unexpected update mode {}".format(update))
        check(ram_before == [0x24], "partial refresh must keep the previous image RAM")
        luts = [d for c, d in sent if c == 0x32]
        check(all(len(d) == 153 for d in luts), "partial waveform must be 153 LUT bytes")
        return "partial+lut" if luts else "partial"

    async def run() -> list:
        modes = []
        for full in (False,) * 6 + (True, False):
            modes.append(await refresh(full))
        return modes

    modes = asyncio.run(run())
    expected = [
        "full", "partial+lut", "partial", "full", "partial+lut", "partial", "full",
        "partial+lut",
    ]
    check(modes == expected, "refresh modes {}".format(modes))
    check(sum(c == 0x12 for c, _ in sent) == 0, "panel reset again after the first refresh")