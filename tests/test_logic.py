# test_logic.py
#
# On-target tests for the pure logic (no hardware). Running these on the Pico checks
# behaviour under MicroPython's single-precision floats and its own json/os modules.

import os

from config import (
    AUTOTUNE_RULE,
    INTEGRAL_BAND_C,
    MAX_SAFE_C,
    MODE_COFFEE,
    MODE_STEAM,
    MODE_SWITCH_CLOSED_MODE,
    MODES,
    SETPOINT_STEP_C,
)
from lib.autotune import DONE, FAILED, RelayAutotune
from lib.max.max31865 import pt100_to_celsius
from lib.pid import PID
from lib.settings import Settings, check_modes, snap_and_clamp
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
    @brief Setpoints snap to the step size and stay within each mode's configured range.
    """
    check_close(snap_and_clamp(93.3, 85.0, 120.0, 0.5), 93.5, 1e-6, "snap 93.3")
    check_close(snap_and_clamp(93.2, 85.0, 120.0, 0.5), 93.0, 1e-6, "snap 93.2")
    for name, mode in MODES.items():
        low, high = mode["setpoint_min"], mode["setpoint_max"]
        args = (low, high, SETPOINT_STEP_C)
        check_close(snap_and_clamp(low - 10, *args), low, 1e-6, name + " below min")
        check_close(snap_and_clamp(high + 10, *args), high, 1e-6, name + " above max")
        value = low
        for _ in range(int((high - low) / SETPOINT_STEP_C) + 5):
            value = snap_and_clamp(value + SETPOINT_STEP_C, *args)
        check_close(value, high, 1e-6, name + " after repeated + presses")


def test_mode_config_is_valid() -> None:
    """!
    @brief config.MODES passes the startup check, and the check rejects bad tables.
    """
    check_modes(MODES, MODE_SWITCH_CLOSED_MODE, MAX_SAFE_C)

    def rejected(modes: dict, closed_mode: str = MODE_STEAM) -> bool:
        try:
            check_modes(modes, closed_mode, 140.0)
        except ValueError:
            return True
        return False

    def mode(setpoint: float, low: float, high: float) -> dict:
        return {"setpoint": setpoint, "setpoint_min": low, "setpoint_max": high}

    good = {MODE_COFFEE: mode(93, 85, 120), MODE_STEAM: mode(125, 110, 130)}
    check(not rejected(good), "valid table rejected")
    check(rejected(good, "espresso"), "unknown closed mode accepted")
    check(rejected({MODE_COFFEE: mode(93, 85, 120)}), "single mode accepted")
    check(rejected({MODE_COFFEE: mode(93, 85, 120), MODE_STEAM: mode(125, 110, 140)}), "setpoint_max at MAX_SAFE_C accepted")
    check(rejected({MODE_COFFEE: mode(80, 85, 120), MODE_STEAM: mode(125, 110, 130)}), "default setpoint below its range accepted")


_DEFAULTS = {MODE_COFFEE: (93.0, 4.0, 0.05, 10.0), MODE_STEAM: (125.0, 6.0, 0.08, 12.0)}


def test_settings_save_and_load() -> None:
    """!
    @brief Each mode's settings survive a save/load round trip independently, including
    overwriting an existing file.
    """
    _remove(_TEST_SETTINGS)
    try:
        saved = Settings(_TEST_SETTINGS, _DEFAULTS, legacy_mode=MODE_COFFEE)
        check(not saved.load(), "load() should return False when no file exists")
        coffee, steam = saved.modes[MODE_COFFEE], saved.modes[MODE_STEAM]
        coffee.setpoint, coffee.kp, coffee.ki, coffee.kd = 95.5, 11.5, 0.035, 270.0
        steam.setpoint, steam.kp, steam.ki, steam.kd = 127.5, 7.25, 0.125, 30.0
        saved.save()
        saved.save()  # Second save must replace the existing file

        zeros = {name: (0.0, 0.0, 0.0, 0.0) for name in _DEFAULTS}
        loaded = Settings(_TEST_SETTINGS, zeros, legacy_mode=MODE_COFFEE)
        check(loaded.load(), "load() should return True after save()")
        for name, expected in (
            (MODE_COFFEE, (95.5, 11.5, 0.035, 270.0)),
            (MODE_STEAM, (127.5, 7.25, 0.125, 30.0)),
        ):
            mode = loaded.modes[name]
            got = (mode.setpoint, mode.kp, mode.ki, mode.kd)
            for key, value, want in zip(("setpoint", "kp", "ki", "kd"), got, expected):
                check_close(value, want, 1e-4, name + " " + key)
    finally:
        _remove(_TEST_SETTINGS)
        _remove(_TEST_SETTINGS + ".tmp")


def test_settings_load_file_from_before_modes() -> None:
    """!
    @brief A settings file from before modes existed loads into the legacy (coffee) mode
    only, leaving the steam defaults.
    """
    try:
        with open(_TEST_SETTINGS, "w") as f:
            f.write('{"setpoint": 94.5, "kp": 5.0, "ki": 0.06, "kd": 11.0}')
        settings = Settings(_TEST_SETTINGS, _DEFAULTS, legacy_mode=MODE_COFFEE)
        check(settings.load(), "old file should load")
        coffee, steam = settings.modes[MODE_COFFEE], settings.modes[MODE_STEAM]
        check_close(coffee.setpoint, 94.5, 1e-6, "coffee setpoint from old file")
        check_close(coffee.kd, 11.0, 1e-6, "coffee kd from old file")
        check_close(steam.setpoint, 125.0, 1e-6, "steam setpoint keeps default")
        check_close(steam.kp, 6.0, 1e-6, "steam kp keeps default")
    finally:
        _remove(_TEST_SETTINGS)


def test_settings_reject_bad_values() -> None:
    """!
    @brief Invalid or corrupt saved values fall back to the defaults.
    """
    try:
        with open(_TEST_SETTINGS, "w") as f:
            f.write('{"coffee": {"setpoint": "hot", "kp": true, "ki": 0.2}, "steam": 5}')
        settings = Settings(_TEST_SETTINGS, _DEFAULTS, legacy_mode=MODE_COFFEE)
        check(settings.load(), "a readable file should load")
        coffee = settings.modes[MODE_COFFEE]
        check_close(coffee.setpoint, 93.0, 1e-6, "setpoint (string ignored)")
        check_close(coffee.kp, 4.0, 1e-6, "kp (bool ignored)")
        check_close(coffee.ki, 0.2, 1e-6, "ki (valid number used)")
        check_close(settings.modes[MODE_STEAM].setpoint, 125.0, 1e-6, "steam (not a dict)")

        with open(_TEST_SETTINGS, "w") as f:
            f.write("[1, 2]")
        check(not settings.load(), "JSON that is not an object should not load")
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
        "full",
        "partial+lut",
        "partial",
        "full",
        "partial+lut",
        "partial",
        "full",
        "partial+lut",
    ]
    check(modes == expected, "refresh modes {}".format(modes))
    check(sum(c == 0x12 for c, _ in sent) == 0, "panel reset again after the first refresh")
