# test_hardware.py
#
# On-target hardware checks. Read-only tests always run; tests that switch the relay or
# need someone to press buttons only run when enabled (see run_tests.ps1 -Relay/-Interactive).

import time

import machine
import uasyncio as asyncio

from config import (
    BTN_ACCEPT,
    BTN_MINUS,
    BTN_PLUS,
    BTN_SCREEN,
    BUTTON_PINS,
    MAX_CS_PIN,
    MAX_MISO_PIN,
    MAX_MOSI_PIN,
    MAX_SAFE_C,
    MAX_SCK_PIN,
    MODE_SWITCH_PIN,
    R0_OHMS,
    RELAY_ACTIVE_HIGH,
    RELAY_PIN,
    RREF_OHMS,
)
from lib.buttons import ButtonPad
from lib.max.max31865 import MAX31865, pt100_to_celsius
from tests.testkit import SkipTest, check, options

_BUTTON_TIMEOUT_S = 15


def _make_rtd() -> MAX31865:
    """!
    @brief Create the MAX31865 driver with the same SPI settings as main.py.
    @return Configured driver.
    """
    spi = machine.SPI(
        0,
        baudrate=1_000_000,
        polarity=0,
        phase=1,
        bits=8,
        sck=machine.Pin(MAX_SCK_PIN),
        mosi=machine.Pin(MAX_MOSI_PIN),
        miso=machine.Pin(MAX_MISO_PIN),
    )
    return MAX31865(spi=spi, cs=MAX_CS_PIN, wires=2, filter_frequency=60)


def _read_celsius(rtd: MAX31865) -> float:
    """!
    @brief Take one reading, failing the test on a sensor fault.
    @param rtd MAX31865 driver.
    @return Temperature in degrees C.
    """
    r = rtd.read_resistance(RREF_OHMS)
    fault = rtd.read_fault()
    check(fault == 0, "MAX31865 fault status 0x{:02X} (check RTD wiring/jumpers)".format(fault))
    temp = pt100_to_celsius(r, R0_OHMS)
    check(temp is not None, "resistance {:.2f} ohm is out of range".format(r))
    assert temp is not None
    return temp


def test_max31865_spi_register_roundtrip() -> None:
    """!
    @brief A written register reads back, proving SPI wiring, CS pin and SPI mode.
    """
    rtd = _make_rtd()
    try:
        for value in (0xA5, 0x5A):
            rtd.write_reg(MAX31865.HFAULT_MSB_REG, value)
            got = rtd.read_reg(MAX31865.HFAULT_MSB_REG)
            check(
                got == value,
                "wrote 0x{:02X}, read 0x{:02X} - check SCK/MOSI/MISO/CS wiring".format(value, got),
            )
    finally:
        rtd.write_reg(MAX31865.HFAULT_MSB_REG, 0xFF)  # Power-on default


def test_max31865_reading_is_plausible() -> None:
    """!
    @brief The sensor reads without faults, in a plausible range.
    """
    temp = _read_celsius(_make_rtd())
    print("      temperature: {:.2f} C".format(temp))
    check(5.0 <= temp <= MAX_SAFE_C, "{:.2f} C is implausible".format(temp))


def test_max31865_reading_is_stable() -> None:
    """!
    @brief Consecutive readings agree, so the sensor is not noisy or intermittent.
    """
    rtd = _make_rtd()
    temps = [_read_celsius(rtd) for _ in range(8)]
    spread = max(temps) - min(temps)
    print("      8 readings within {:.3f} C".format(spread))
    check(spread < 0.5, "readings vary by {:.2f} C".format(spread))


def test_buttons_released_at_rest() -> None:
    """!
    @brief Every button reads 'released' when nobody is pressing it.
    """
    for name, pin_id in BUTTON_PINS.items():
        pin = machine.Pin(pin_id, machine.Pin.IN, machine.Pin.PULL_UP)
        check(pin.value() == 1, "{} button (GP{}) reads pressed - shorted or miswired".format(name, pin_id))


def test_buttons_interactive() -> None:
    """!
    @brief Each button, pressed on request, is reported under the right name.
    """
    if not options["interactive"]:
        raise SkipTest("run with -Interactive")
    pad = ButtonPad(BUTTON_PINS)

    async def _press_each() -> None:
        task = asyncio.create_task(pad.run())
        try:
            for name in (BTN_SCREEN, BTN_PLUS, BTN_MINUS, BTN_ACCEPT):
                print("      >>> Press the {} button ({} s)".format(name.upper(), _BUTTON_TIMEOUT_S))
                try:
                    got = await asyncio.wait_for(pad.get(), _BUTTON_TIMEOUT_S)
                except asyncio.TimeoutError:
                    raise AssertionError("no press of {} detected".format(name)) from None
                check(got == name, "expected {}, got {} - pins swapped?".format(name, got))
                await asyncio.sleep_ms(300)  # Let the button be released
        finally:
            task.cancel()

    asyncio.run(_press_each())


def test_mode_switch_interactive() -> None:
    """!
    @brief The coffee/steam mode switch reads open and closed when flipped on request.
    """
    pin = machine.Pin(MODE_SWITCH_PIN, machine.Pin.IN, machine.Pin.PULL_UP)
    position = "closed" if pin.value() == 0 else "open"
    print("      mode switch (GP{}) is {}".format(MODE_SWITCH_PIN, position))
    if not options["interactive"]:
        raise SkipTest("run with -Interactive to check both positions")
    for _ in range(2):
        start_value = pin.value()
        print("      >>> Flip the mode switch ({} s)".format(_BUTTON_TIMEOUT_S))
        start = time.ticks_ms()
        while pin.value() == start_value:
            check(
                time.ticks_diff(time.ticks_ms(), start) < _BUTTON_TIMEOUT_S * 1000,
                "mode switch (GP{}) never changed - check its wiring".format(MODE_SWITCH_PIN),
            )
            time.sleep_ms(10)
        time.sleep_ms(300)  # Let it settle before the next flip


def test_relay_switches() -> None:
    """!
    @brief The relay pin drives the configured on/off levels (switches the SSR!).
    """
    if not options["relay"]:
        raise SkipTest("switches the heater SSR; run with -Relay")
    on_level = 1 if RELAY_ACTIVE_HIGH else 0
    pin = machine.Pin(RELAY_PIN, machine.Pin.OUT, value=1 - on_level)
    try:
        pin.value(on_level)
        check(pin.value() == on_level, "relay pin did not go to the ON level")
        if options["interactive"]:
            print("      >>> SSR LED should be ON for 2 s")
            time.sleep(2)
        pin.value(1 - on_level)
        check(pin.value() == 1 - on_level, "relay pin did not go to the OFF level")
        if options["interactive"]:
            print("      >>> SSR LED should now be OFF")
    finally:
        pin.value(1 - on_level)


def test_display_refreshes() -> None:
    """!
    @brief The e-paper panel accepts a full and then a partial refresh, and its BUSY line
    goes high then clears for each.
    """
    from color_setup import pbusy, ssd  # Imported here: allocates the framebuffer
    from gui.core.writer import Writer
    import gui.fonts.freesans20 as font

    wri = Writer(ssd, font, verbose=False)

    def draw(second_line: str) -> None:
        ssd.fill(0)
        ssd.rect(0, 0, ssd.width, ssd.height, 1)
        Writer.set_textpos(ssd, 120, 4)
        wri.printstring("ON-TARGET")
        Writer.set_textpos(ssd, 144, 4)
        wri.printstring(second_line)

    async def _refresh(full: bool) -> bool:
        await ssd.wait()
        ssd.show(full)
        await ssd.updated()
        saw_busy = False
        start = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), start) < 15000:
            if pbusy.value() == 1:
                saw_busy = True
            elif saw_busy:
                break
            await asyncio.sleep_ms(5)
        await ssd.wait()
        return saw_busy

    draw("FULL")
    check(asyncio.run(_refresh(True)), "BUSY (GP13) never went high - check the display")
    if options["interactive"]:
        print("      >>> The display should flash, then show a border and 'ON-TARGET FULL'")
        time.sleep(2)
    draw("PARTIAL")
    check(asyncio.run(_refresh(False)), "BUSY never went high on a partial refresh")
    if options["interactive"]:
        print("      >>> Without flashing, 'FULL' should change to 'PARTIAL'")
