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
import gui.fonts.arial10 as font_small
import gui.fonts.freesans20 as font_medium
import gui.fonts.arial35 as font_large

from color_setup import ssd
from lib.autotune import DONE, RelayAutotune
from lib.buttons import ButtonPad
from lib.max.max31865 import MAX31865
from lib.pid import PID
from lib.settings import Settings

# ---------------------------------------------------------------------------
# User settings
# ---------------------------------------------------------------------------
RELAY_PIN = 15  # TODO: placeholder GPIO driving the SSR input
RELAY_ACTIVE_HIGH = True

# Defaults used until settings are saved from the UI
DEFAULT_SETPOINT_C = 93.0
# PID output is heater duty in percent (0-100). Use the autotune screen to tune these.
DEFAULT_KP = 4.0
DEFAULT_KI = 0.05
DEFAULT_KD = 10.0

SETPOINT_MIN_C = 85.0
SETPOINT_MAX_C = 120.0
SETPOINT_STEP_C = 0.5

# Integral only accumulates within this band around the setpoint (prevents warm-up
# windup, the main cause of overshoot)
INTEGRAL_BAND_C = 5.0

# Autotune: relay test around the setpoint, then gains from the tuning rule
AUTOTUNE_RULE = "tyreus_luyben"  # Less overshoot than Ziegler-Nichols for thermal lag
AUTOTUNE_HYSTERESIS_C = 0.3
AUTOTUNE_CYCLES = 4
AUTOTUNE_TIMEOUT_S = 3600.0

CONTROL_WINDOW_MS = 1000  # SSR time-proportioning window: on for duty% of each window
DISPLAY_INTERVAL_S = 60  # Periodic refresh; full e-paper refresh flashes the panel
INPUT_SETTLE_MS = 400  # Batch rapid button presses into one refresh

# Heater is forced off outside this range or on any sensor fault
MIN_VALID_C = -20.0
MAX_SAFE_C = 130.0

# MAX31865 + PT100 (2-wire) on SPI0
MAX_SCK_PIN = 2
MAX_MOSI_PIN = 3
MAX_MISO_PIN = 4
MAX_CS_PIN = 5
RREF_OHMS = 430.0
R0_OHMS = 100.0

# Buttons: GPIO -> button -> GND (internal pull-ups)
BTN_SCREEN = "screen"
BTN_PLUS = "plus"
BTN_MINUS = "minus"
BTN_ACCEPT = "accept"
BUTTON_PINS: dict[str, int] = {
    BTN_SCREEN: 16,
    BTN_PLUS: 17,
    BTN_MINUS: 18,
    BTN_ACCEPT: 19,
}

SETTINGS_PATH = "/settings.json"

SCREEN_MAIN = 0
SCREEN_SETPOINT = 1
SCREEN_AUTOTUNE = 2
SCREEN_COUNT = 3

# ---------------------------------------------------------------------------
# Hardware
# ---------------------------------------------------------------------------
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

buttons: ButtonPad = ButtonPad(BUTTON_PINS, repeat=(BTN_PLUS, BTN_MINUS))

wri_small: Writer = Writer(ssd, font_small, verbose=False)
wri_medium: Writer = Writer(ssd, font_medium, verbose=False)
wri_large: Writer = Writer(ssd, font_large, verbose=False)
for _wri in (wri_small, wri_medium, wri_large):
    _wri.set_clip(True, True, False)  # Clip long text instead of wrapping/scrolling


# ---------------------------------------------------------------------------
# Settings, controller and shared state
# ---------------------------------------------------------------------------
def clamp_setpoint(value: float) -> float:
    """!
    @brief Limit a setpoint to the allowed range and snap it to the step size.
    @param value Requested setpoint in degrees C.
    @return The setpoint within SETPOINT_MIN_C..SETPOINT_MAX_C, rounded to SETPOINT_STEP_C.
    """
    value = round(value / SETPOINT_STEP_C) * SETPOINT_STEP_C
    return min(SETPOINT_MAX_C, max(SETPOINT_MIN_C, value))


settings: Settings = Settings(
    SETTINGS_PATH, DEFAULT_SETPOINT_C, DEFAULT_KP, DEFAULT_KI, DEFAULT_KD
)
settings.load()
settings.setpoint = clamp_setpoint(settings.setpoint)

# dt is passed explicitly on each call (from ticks_diff), so ticks wraparound is not an issue
pid: PID = PID(
    settings.kp,
    settings.ki,
    settings.kd,
    setpoint=settings.setpoint,
    sample_time=None,
    output_limits=(0, 100),
)


class AppState:
    """!
    @brief State shared between the control, button and display tasks.
    """

    def __init__(self) -> None:
        """!
        @brief Initialise to the main screen with no autotune running.
        """
        self.temp: float | None = None
        self.duty: float = 0.0
        self.message: str = "Starting"
        self.screen: int = SCREEN_MAIN
        self.pending_setpoint: float = settings.setpoint
        self.notice: str = ""
        self.tuner: RelayAutotune | None = None
        self.redraw: asyncio.Event = asyncio.Event()


state: AppState = AppState()

# Callendar-Van Dusen coefficients (IEC 60751)
_A = 3.9083e-3
_B = -5.775e-7


# ---------------------------------------------------------------------------
# Temperature and heater control
# ---------------------------------------------------------------------------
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


def compute_duty(temp: float | None, dt_s: float) -> float:
    """!
    @brief Decide the heater duty for the next control window.

    The heater is forced off when the sensor faults or the temperature is outside
    MIN_VALID_C..MAX_SAFE_C (aborting any autotune). While an autotune runs it drives
    the heater and the PID is paused; otherwise the PID runs with its integral term
    limited to INTEGRAL_BAND_C around the setpoint.

    @param temp Measured temperature in degrees C, or None on a sensor fault.
    @param dt_s Seconds since the previous control window.
    @return Heater duty in percent (0-100).
    """
    tuner = state.tuner
    if temp is None or not (MIN_VALID_C <= temp <= MAX_SAFE_C):
        pid.auto_mode = False  # Stops integral windup while faulted
        reason = "SENSOR FAULT" if temp is None else "TEMP OUT OF RANGE"
        state.message = reason + " - heater off"
        if tuner is not None and tuner.running:
            tuner.abort("Stopped: " + reason.lower())
            state.redraw.set()
        return 0.0

    if tuner is not None and tuner.running:
        pid.auto_mode = False
        duty = tuner.update(temp, dt_s)
        state.message = "Autotune: " + tuner.message
        if not tuner.running:
            state.redraw.set()  # Show the result straight away
        return duty

    if not pid.auto_mode:
        pid.set_auto_mode(True, last_output=0.0)
    in_band = abs(pid.setpoint - temp) < INTEGRAL_BAND_C
    pid.Ki = settings.ki if in_band else 0.0
    duty = pid(temp, dt=dt_s) or 0.0
    state.message = "Heating" if duty > 0 else "Holding"
    return duty


async def control_loop() -> None:
    """!
    @brief Heater control task: read temperature, pick the duty and drive the SSR.

    Each CONTROL_WINDOW_MS window the SSR is on for the duty percentage of the window
    (time-proportioning). On any unexpected exception the heater is turned off and the
    task exits, leaving the heater off until the board is reset.
    """
    last_ms = time.ticks_add(time.ticks_ms(), -CONTROL_WINDOW_MS)
    try:
        while True:
            window_start = time.ticks_ms()
            dt_s = time.ticks_diff(window_start, last_ms) / 1000
            last_ms = window_start

            temp = read_temperature()
            state.temp = temp
            duty = compute_duty(temp, dt_s)
            state.duty = duty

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
        if state.tuner is not None:
            state.tuner.abort("Stopped: control error")
        state.message = "CONTROL ERROR - heater off"
        state.redraw.set()
        sys.print_exception(e)


# ---------------------------------------------------------------------------
# Buttons
# ---------------------------------------------------------------------------
def save_settings(success_notice: str) -> None:
    """!
    @brief Save settings to flash and report the outcome on screen.
    @param success_notice Message shown if the save succeeds.
    """
    try:
        settings.save()
        state.notice = success_notice
    except OSError:
        state.notice = "Save failed!"


def handle_setpoint_button(name: str) -> None:
    """!
    @brief Setpoint screen: +/- adjust the pending setpoint, accept applies and saves it.
    @param name Pressed button name.
    """
    if name == BTN_PLUS:
        state.pending_setpoint = clamp_setpoint(state.pending_setpoint + SETPOINT_STEP_C)
    elif name == BTN_MINUS:
        state.pending_setpoint = clamp_setpoint(state.pending_setpoint - SETPOINT_STEP_C)
    elif name == BTN_ACCEPT:
        settings.setpoint = state.pending_setpoint
        pid.setpoint = settings.setpoint
        save_settings("Setpoint saved")


def handle_autotune_button(name: str) -> None:
    """!
    @brief Autotune screen actions, depending on the autotune state.

    Idle or failed: accept starts a run (minus clears a failure). Running: minus
    cancels. Done: accept applies and saves the new gains, minus discards them.

    @param name Pressed button name.
    """
    tuner = state.tuner
    if tuner is not None and tuner.running:
        if name == BTN_MINUS:
            tuner.abort("Cancelled")
    elif tuner is not None and tuner.state == DONE:
        if name == BTN_ACCEPT:
            settings.kp, settings.ki, settings.kd = tuner.kp, tuner.ki, tuner.kd
            pid.tunings = (tuner.kp, tuner.ki, tuner.kd)
            pid.reset()
            state.tuner = None
            save_settings("New gains saved")
        elif name == BTN_MINUS:
            state.tuner = None
            state.notice = "New gains discarded"
    elif name == BTN_ACCEPT:
        state.tuner = RelayAutotune(
            settings.setpoint,
            hysteresis=AUTOTUNE_HYSTERESIS_C,
            cycles=AUTOTUNE_CYCLES,
            timeout_s=AUTOTUNE_TIMEOUT_S,
            rule=AUTOTUNE_RULE,
        )
    elif name == BTN_MINUS:
        state.tuner = None


def handle_button(name: str) -> None:
    """!
    @brief Route a button press: SCREEN cycles screens, others go to the current screen.
    @param name Pressed button name.
    """
    state.notice = ""
    if name == BTN_SCREEN:
        state.screen = (state.screen + 1) % SCREEN_COUNT
        if state.screen == SCREEN_SETPOINT:
            state.pending_setpoint = settings.setpoint
    elif state.screen == SCREEN_SETPOINT:
        handle_setpoint_button(name)
    elif state.screen == SCREEN_AUTOTUNE:
        handle_autotune_button(name)


async def button_loop() -> None:
    """!
    @brief Button task: apply each press and request a display refresh.
    """
    while True:
        name = await buttons.get()
        handle_button(name)
        state.redraw.set()


# ---------------------------------------------------------------------------
# Display
# ---------------------------------------------------------------------------
def draw_text(wri: Writer, row: int, col: int, text: str) -> None:
    """!
    @brief Draw text into the framebuffer.
    @param wri Writer for the font to use.
    @param row Top pixel row.
    @param col Left pixel column.
    @param text Text to draw.
    """
    Writer.set_textpos(ssd, row, col)
    wri.printstring(text)


def draw_header(title: str) -> None:
    """!
    @brief Draw the screen title and page number along the top.
    @param title Screen title.
    """
    draw_text(wri_small, 2, 4, title)
    page = "{}/{}".format(state.screen + 1, SCREEN_COUNT)
    draw_text(wri_small, 2, ssd.width - wri_small.stringlen(page) - 4, page)


def format_temp(temp: float | None) -> str:
    """!
    @brief Format a temperature for display.
    @param temp Temperature in degrees C, or None if unknown.
    @return Text such as "93.4 C", or "--.- C" when unknown.
    """
    return "--.- C" if temp is None else "{:.1f} C".format(temp)


def format_gains(kp: float, ki: float, kd: float) -> str:
    """!
    @brief Format PID gains for display.
    @param kp Proportional gain.
    @param ki Integral gain.
    @param kd Derivative gain.
    @return Text such as "Kp 4.00  Ki 0.0500  Kd 10.0".
    """
    return "Kp {:.2f}  Ki {:.4f}  Kd {:.1f}".format(kp, ki, kd)


def draw_main_screen() -> None:
    """!
    @brief Draw the main screen: temperature, setpoint, heater duty and status.
    """
    draw_header("Temperature")
    draw_text(wri_large, 16, 4, format_temp(state.temp))
    draw_text(wri_medium, 58, 4, "Target: {:.1f} C".format(pid.setpoint))
    draw_text(wri_medium, 82, 4, "Heater: {:d}%".format(int(state.duty)))
    draw_text(wri_small, 112, 4, state.message)


def draw_setpoint_screen() -> None:
    """!
    @brief Draw the setpoint screen: the pending value and the saved value.
    """
    draw_header("Set temperature")
    draw_text(wri_large, 16, 4, "{:.1f} C".format(state.pending_setpoint))
    draw_text(wri_medium, 58, 4, "Saved: {:.1f} C".format(settings.setpoint))
    draw_text(wri_small, 88, 4, state.notice)
    draw_text(wri_small, 112, 4, "+/- adjust    OK save    SCREEN next")


def draw_autotune_screen() -> None:
    """!
    @brief Draw the autotune screen: run status, current/new gains and available actions.
    """
    draw_header("PID autotune")
    tuner = state.tuner
    if tuner is None:
        status = "Ready"
        hint = "OK start    SCREEN next"
    elif tuner.running:
        status = "Running: " + tuner.message
        hint = "- cancel    SCREEN next"
    elif tuner.state == DONE:
        status = "Done - apply new gains?"
        hint = "OK apply    - discard"
    else:
        status = "Failed: " + tuner.message
        hint = "OK retry    - clear"

    draw_text(wri_medium, 16, 4, status)
    draw_text(wri_small, 42, 4, "Now: " + format_gains(settings.kp, settings.ki, settings.kd))
    if tuner is not None and tuner.state == DONE:
        draw_text(wri_small, 56, 4, "New: " + format_gains(tuner.kp, tuner.ki, tuner.kd))
    draw_text(
        wri_medium,
        70,
        4,
        "{}   Heater {:d}%".format(format_temp(state.temp), int(state.duty)),
    )
    draw_text(wri_small, 96, 4, state.notice)
    draw_text(wri_small, 112, 4, hint)


async def display_loop() -> None:
    """!
    @brief E-paper display task: redraw the current screen on demand and periodically.

    Redraws after button presses (batched over INPUT_SETTLE_MS) or autotune events,
    and otherwise every DISPLAY_INTERVAL_S seconds. Waits for each refresh to finish
    shifting out the framebuffer before drawing again.
    """
    refresh(ssd, True)  # Clear the panel
    await ssd.wait()

    while True:
        state.redraw.clear()  # Requests made from here on trigger another redraw
        ssd.fill(0)
        if state.screen == SCREEN_SETPOINT:
            draw_setpoint_screen()
        elif state.screen == SCREEN_AUTOTUNE:
            draw_autotune_screen()
        else:
            draw_main_screen()

        await ssd.wait()  # Previous refresh must be finished
        refresh(ssd)
        await ssd.updated()  # Framebuffer copied out; safe to draw again

        if not state.redraw.is_set():
            try:
                await asyncio.wait_for(state.redraw.wait(), DISPLAY_INTERVAL_S)
            except asyncio.TimeoutError:
                pass
        await asyncio.sleep_ms(INPUT_SETTLE_MS)


async def main() -> None:
    """!
    @brief Program entry point: start the control and button tasks, run the display.
    """
    asyncio.create_task(control_loop())
    asyncio.create_task(buttons.run())
    asyncio.create_task(button_loop())
    await display_loop()


try:
    asyncio.run(main())
finally:
    set_heater(False)
    asyncio.new_event_loop()
