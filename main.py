## Coffee maker code
import math
import sys
import time

import machine
import uasyncio as asyncio

# Importing nanogui pulls in color_setup, which creates the display (and its framebuffer)
# before the large font modules are loaded
from gui.core.writer import Writer
from gui.core.nanogui import refresh
from gui.widgets.label import Label
import gui.fonts.arial10 as font_small
import gui.fonts.freesans20 as font_medium
import gui.fonts.arial35 as font_large

from color_setup import ssd
from lib.max.max31865 import MAX31865
from lib.pid import PID

# ---------------------------------------------------------------------------
# User settings
# ---------------------------------------------------------------------------
SETPOINT_C = 93.0  # TODO: placeholder target temperature
RELAY_PIN = 15  # TODO: placeholder GPIO driving the SSR input
RELAY_ACTIVE_HIGH = True

# PID output is heater duty in percent (0-100). Starting values only - tune on the machine.
KP = 4.0
KI = 0.05
KD = 10.0

CONTROL_WINDOW_MS = 1000  # SSR time-proportioning window: on for duty% of each window
DISPLAY_INTERVAL_S = (
    60  # Full e-paper refresh flashes the panel; avoid updating much faster
)

# Heater is forced off outside this range or on any sensor fault
MIN_VALID_C = -20.0
MAX_SAFE_C = 120.0

# MAX31865 + PT100 (2-wire) on SPI0
MAX_SCK_PIN = 2
MAX_MOSI_PIN = 3
MAX_MISO_PIN = 4
MAX_CS_PIN = 5
RREF_OHMS = 430.0
R0_OHMS = 100.0

relay: machine.Pin = machine.Pin(
    RELAY_PIN, machine.Pin.OUT, value=0 if RELAY_ACTIVE_HIGH else 1
)


def set_heater(on: bool) -> None:
    """!
    @brief Switch the heater SSR on or off.

    Handles relay polarity using RELAY_ACTIVE_HIGH, so callers only deal with on/off.

    @param on True to energise the heater, False to turn it off.
    """
    relay.value(1 if on == RELAY_ACTIVE_HIGH else 0)


# MAX31865 supports up to 5 MHz and needs SPI mode 1 (CPOL=0, CPHA=1)
spi_max: machine.SPI = machine.SPI(
    0,
    baudrate=1_000_000,
    polarity=0,
    phase=1,
    bits=8,
    sck=machine.Pin(MAX_SCK_PIN),
    mosi=machine.Pin(MAX_MOSI_PIN),
    miso=machine.Pin(MAX_MISO_PIN),
)
rtd: MAX31865 = MAX31865(spi=spi_max, cs=MAX_CS_PIN, wires=2, filter_frequency=60)

# dt is passed explicitly on each call (from ticks_diff), so ticks wraparound is not an issue
pid: PID = PID(
    KP, KI, KD, setpoint=SETPOINT_C, sample_time=None, output_limits=(0, 100)
)

status = {"temp": None, "duty": 0.0, "message": "Starting"}

# Callendar-Van Dusen coefficients (IEC 60751)
_A = 3.9083e-3
_B = -5.775e-7


def resistance_to_celsius(r: float) -> float | None:
    """!
    @brief Convert PT100 resistance to temperature.

    Solves the Callendar-Van Dusen equation (IEC 60751) for T >= 0 C. Below 0 C the
    result is a close approximation, which is fine for fault detection.

    @param r RTD resistance in ohms.
    @return Temperature in degrees Celsius, or None if @p r is outside the equation's domain.
    """
    disc = _A * _A - 4 * _B * (1 - r / R0_OHMS)
    if disc < 0:
        return None
    return (-_A + math.sqrt(disc)) / (2 * _B)


def read_temperature() -> float | None:
    """!
    @brief Take one temperature reading from the MAX31865.

    Runs a one-shot conversion, which blocks for about 55 ms.

    @return Temperature in degrees Celsius, or None if the MAX31865 reports a fault
            (e.g. open or shorted RTD).
    """
    r = rtd.read_resistance(RREF_OHMS)
    if rtd.read_fault():
        return None
    return resistance_to_celsius(r)


async def control_loop() -> None:
    """!
    @brief Heater control task: read temperature, run the PID and drive the SSR.

    Each CONTROL_WINDOW_MS window the SSR is on for the PID's duty percentage of the
    window (time-proportioning). Updates the shared @c status dict for the display.

    The heater is forced off when the sensor faults or the temperature is outside
    MIN_VALID_C..MAX_SAFE_C; the PID is paused meanwhile to prevent integral windup.
    On any unexpected exception the heater is turned off and the task exits, leaving
    the heater off until the board is reset.
    """
    last_ms = time.ticks_add(time.ticks_ms(), -CONTROL_WINDOW_MS)
    try:
        while True:
            window_start = time.ticks_ms()
            dt_s = time.ticks_diff(window_start, last_ms) / 1000
            last_ms = window_start

            temp = read_temperature()
            status["temp"] = temp

            if temp is None or not (MIN_VALID_C <= temp <= MAX_SAFE_C):
                set_heater(False)
                pid.auto_mode = False  # Stops integral windup while faulted
                duty = 0.0
                status["message"] = (
                    "SENSOR FAULT - heater off"
                    if temp is None
                    else "TEMP OUT OF RANGE - heater off"
                )
            else:
                if not pid.auto_mode:
                    pid.set_auto_mode(True, last_output=0.0)
                duty = pid(temp, dt=dt_s) or 0.0
                status["message"] = "Heating" if duty > 0 else "Holding"
            status["duty"] = duty

            on_ms = int(CONTROL_WINDOW_MS * duty / 100)
            if on_ms > 0:
                set_heater(True)
                await asyncio.sleep_ms(on_ms)
            set_heater(False)

            remaining = CONTROL_WINDOW_MS - time.ticks_diff(
                time.ticks_ms(), window_start
            )
            if remaining > 0:
                await asyncio.sleep_ms(remaining)
    except Exception as e:
        # Fail safe: heater stays off until the board is reset
        set_heater(False)
        status["message"] = "CONTROL ERROR - heater off"
        sys.print_exception(e)


async def display_loop() -> None:
    """!
    @brief E-paper display task: show temperature, setpoint, heater duty and status.

    Clears the panel, lays out the labels for the 296x128 landscape display, then
    redraws from the shared @c status dict every DISPLAY_INTERVAL_S seconds. Waits for
    each refresh to finish shifting out the framebuffer before drawing again.
    """
    wri_small = Writer(ssd, font_small, verbose=False)
    wri_medium = Writer(ssd, font_medium, verbose=False)
    wri_large = Writer(ssd, font_large, verbose=False)

    refresh(ssd, True)  # Clear the panel
    await ssd.wait()

    # Layout for 296x128 landscape
    Label(wri_small, 4, 4, "Temperature")
    temp_lbl = Label(wri_large, 18, 4, wri_large.stringlen("-888.8 C"))
    target_lbl = Label(wri_medium, 60, 4, wri_medium.stringlen("Target: 888.8 C"))
    duty_lbl = Label(wri_medium, 84, 4, wri_medium.stringlen("Heater: 100%"))
    msg_lbl = Label(wri_small, 112, 4, ssd.width - 10)

    while True:
        temp = status["temp"]
        temp_lbl.value("--.- C" if temp is None else "{:.1f} C".format(temp))
        target_lbl.value("Target: {:.1f} C".format(pid.setpoint))
        duty_lbl.value("Heater: {:d}%".format(int(status["duty"])))
        msg_lbl.value(status["message"])

        await ssd.wait()  # Previous refresh must be finished
        refresh(ssd)
        await ssd.updated()  # Framebuffer copied out; safe to draw again
        await asyncio.sleep(DISPLAY_INTERVAL_S)


async def main() -> None:
    """!
    @brief Program entry point: start the control task and run the display task.
    """
    asyncio.create_task(control_loop())
    await display_loop()


try:
    asyncio.run(main())
finally:
    set_heater(False)
    asyncio.new_event_loop()
