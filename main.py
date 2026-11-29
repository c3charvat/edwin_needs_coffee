## Coffee maker code
import sys
import time

import machine
import uasyncio as asyncio

# The display (and its framebuffer) is created first, before the large font modules load
from color_setup import ssd
from gui.core.writer import Writer
import gui.fonts.arial10 as font_small
import gui.fonts.freesans20 as font_medium
import gui.fonts.arial35 as font_large

from config import (
    AUTOTUNE_CYCLES,
    AUTOTUNE_HYSTERESIS_C,
    AUTOTUNE_RULE,
    AUTOTUNE_TIMEOUT_S,
    BTN_ACCEPT,
    BTN_MINUS,
    BTN_PLUS,
    BTN_SCREEN,
    BUTTON_PINS,
    CONTROL_WINDOW_MS,
    DISPLAY_FULL_REFRESH_ON_PAGE_CHANGE,
    DISPLAY_INTERVAL_S,
    DISPLAY_PAGE_SETTLE_S,
    INTEGRAL_BAND_C,
    MAX_CS_PIN,
    MAX_MISO_PIN,
    MAX_MOSI_PIN,
    MAX_SAFE_C,
    MAX_SCK_PIN,
    MIN_VALID_C,
    MODE_COFFEE,
    MODE_SWITCH_CLOSED_MODE,
    MODE_SWITCH_DEBOUNCE_MS,
    MODE_SWITCH_PIN,
    MODES,
    R0_OHMS,
    RELAY_ACTIVE_HIGH,
    RELAY_PIN,
    RREF_OHMS,
    SENSOR_INTERVAL_MS,
    SENSOR_TIMEOUT_MS,
    SETPOINT_STEP_C,
    SETTINGS_PATH,
)
from lib.autotune import DONE, RelayAutotune
from lib.buttons import ButtonPad
from lib.max.max31865 import MAX31865, pt100_to_celsius
from lib.pid import PID
from lib.settings import ModeSettings, Settings, check_modes, snap_and_clamp

check_modes(MODES, MODE_SWITCH_CLOSED_MODE, MAX_SAFE_C)  # Refuse to run with a bad config

SCREEN_MAIN = 0
SCREEN_SETPOINT = 1
SCREEN_AUTOTUNE = 2
SCREEN_COUNT = 3

# ---------------------------------------------------------------------------
# Hardware
# ---------------------------------------------------------------------------
relay: machine.Pin = machine.Pin(RELAY_PIN, machine.Pin.OUT, value=0 if RELAY_ACTIVE_HIGH else 1)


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

mode_switch: machine.Pin = machine.Pin(MODE_SWITCH_PIN, machine.Pin.IN, machine.Pin.PULL_UP)
MODE_SWITCH_OPEN_MODE: str = [name for name in MODES if name != MODE_SWITCH_CLOSED_MODE][0]


def read_mode_switch() -> str:
    """!
    @brief Read the coffee/steam mode switch (no debouncing).
    @return MODE_SWITCH_CLOSED_MODE if the switch is closed (pin pulled to GND),
            otherwise the other mode.
    """
    return MODE_SWITCH_CLOSED_MODE if mode_switch.value() == 0 else MODE_SWITCH_OPEN_MODE


wri_small: Writer = Writer(ssd, font_small, verbose=False)
wri_medium: Writer = Writer(ssd, font_medium, verbose=False)
wri_large: Writer = Writer(ssd, font_large, verbose=False)
for _wri in (wri_small, wri_medium, wri_large):
    _wri.set_clip(True, True, False)  # Clip long text instead of wrapping/scrolling


# ---------------------------------------------------------------------------
# Settings, controller and shared state
# ---------------------------------------------------------------------------
def clamp_setpoint(mode: str, value: float) -> float:
    """!
    @brief Limit a setpoint to a mode's allowed range and snap it to the step size.
    @param mode Mode name (key of MODES).
    @param value Requested setpoint in degrees C.
    @return The setpoint within the mode's setpoint_min..setpoint_max, rounded to
            SETPOINT_STEP_C.
    """
    limits = MODES[mode]
    return snap_and_clamp(value, limits["setpoint_min"], limits["setpoint_max"], SETPOINT_STEP_C)


# A settings file from before modes existed holds the coffee setpoint and gains
settings: Settings = Settings(
    SETTINGS_PATH,
    {name: (mode["setpoint"], mode["kp"], mode["ki"], mode["kd"]) for name, mode in MODES.items()},
    legacy_mode=MODE_COFFEE,
)
settings.load()
for _name, _mode in settings.modes.items():
    _mode.setpoint = clamp_setpoint(_name, _mode.setpoint)


class AppState:
    """!
    @brief State shared between the sensor, mode, control, button and display tasks.
    """

    def __init__(self) -> None:
        """!
        @brief Initialise to the main screen in the switch's mode, with no autotune.
        """
        self.mode: str = read_mode_switch()
        self.temp: float | None = None
        self.temp_ms: int | None = None  # ticks_ms() of the latest reading; None = none yet
        self.duty: float = 0.0
        self.message: str = "Starting"
        self.screen: int = SCREEN_MAIN
        self.pending_setpoint: float = settings.modes[self.mode].setpoint
        self.notice: str = ""
        self.tuner: RelayAutotune | None = None
        self.redraw: asyncio.Event = asyncio.Event()


state: AppState = AppState()


def active() -> ModeSettings:
    """!
    @brief Settings of the current mode.
    """
    return settings.modes[state.mode]


# dt is passed explicitly on each call (from ticks_diff), so ticks wraparound is not an issue
pid: PID = PID(
    active().kp,
    active().ki,
    active().kd,
    setpoint=active().setpoint,
    sample_time=None,
    output_limits=(0, 100),
)


def set_mode(mode: str) -> None:
    """!
    @brief Switch to another mode: load its setpoint and gains into the PID.

    The PID is reset so nothing carries over from the other mode. A running autotune is
    stopped and an unapplied autotune result discarded, as they belong to the old mode.
    The setpoint screen's pending value is reset to the new mode's setpoint.

    @param mode Mode name (key of MODES).
    """
    if mode == state.mode:
        return
    state.mode = mode
    mode_settings = active()
    pid.tunings = (mode_settings.kp, mode_settings.ki, mode_settings.kd)
    pid.setpoint = mode_settings.setpoint
    pid.reset()
    state.pending_setpoint = mode_settings.setpoint
    tuner = state.tuner
    if tuner is not None and tuner.running:
        tuner.abort("Stopped: mode changed")
    elif tuner is not None and tuner.state == DONE:
        state.tuner = None
        state.notice = "New gains discarded (mode changed)"
    state.redraw.set()


async def mode_loop() -> None:
    """!
    @brief Mode switch task: change mode once the switch reads the same new position for
    MODE_SWITCH_DEBOUNCE_MS.
    """
    candidate = state.mode
    since = time.ticks_ms()
    while True:
        await asyncio.sleep_ms(10)
        reading = read_mode_switch()
        if reading != candidate:
            candidate = reading
            since = time.ticks_ms()
        elif candidate != state.mode and time.ticks_diff(time.ticks_ms(), since) >= MODE_SWITCH_DEBOUNCE_MS:
            set_mode(candidate)


# ---------------------------------------------------------------------------
# Temperature and heater control
# ---------------------------------------------------------------------------
async def read_temperature() -> float | None:
    """!
    @brief Take one temperature reading from the MAX31865.

    Runs a one-shot conversion (about 55 ms), letting other tasks run meanwhile.

    @return Temperature in degrees Celsius, or None if the MAX31865 reports a fault
            (e.g. open or shorted RTD).
    """
    r = await rtd.read_resistance_async(RREF_OHMS)
    if rtd.read_fault():
        return None
    return pt100_to_celsius(r, R0_OHMS)


async def sensor_loop() -> None:
    """!
    @brief Sensor task: read the temperature every SENSOR_INTERVAL_MS into state.temp.

    This is the only task that talks to the MAX31865. A read error is reported as a
    sensor fault (None), which turns the heater off. When the shown temperature changes
    on a screen that displays it, a redraw is requested so it updates at once.
    """
    while True:
        start = time.ticks_ms()
        try:
            temp = await read_temperature()
        except Exception as e:
            sys.print_exception(e)
            temp = None
        shown = format_temp(state.temp)
        state.temp = temp
        state.temp_ms = time.ticks_ms()
        if state.screen != SCREEN_SETPOINT and format_temp(temp) != shown:
            state.redraw.set()
        remaining = SENSOR_INTERVAL_MS - time.ticks_diff(time.ticks_ms(), start)
        await asyncio.sleep_ms(max(0, remaining))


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
    pid.Ki = active().ki if in_band else 0.0
    duty = pid(temp, dt=dt_s) or 0.0
    state.message = "Heating" if duty > 0 else "Holding"
    return duty


async def control_loop() -> None:
    """!
    @brief Heater control task: take the latest temperature, pick the duty, drive the SSR.

    Each CONTROL_WINDOW_MS window the SSR is on for the duty percentage of the window
    (time-proportioning). A reading older than SENSOR_TIMEOUT_MS counts as a sensor fault.
    On any unexpected exception the heater is turned off and the task exits, leaving the
    heater off until the board is reset.
    """
    last_ms = time.ticks_add(time.ticks_ms(), -CONTROL_WINDOW_MS)
    try:
        while True:
            window_start = time.ticks_ms()
            dt_s = time.ticks_diff(window_start, last_ms) / 1000
            last_ms = window_start

            temp = state.temp
            if state.temp_ms is None or time.ticks_diff(window_start, state.temp_ms) > SENSOR_TIMEOUT_MS:
                temp = None  # Readings have stopped: treat as a sensor fault
            duty = compute_duty(temp, dt_s)
            state.duty = duty

            on_ms = int(CONTROL_WINDOW_MS * duty / 100)
            if on_ms > 0:
                set_heater(True)
                await asyncio.sleep_ms(on_ms)
            set_heater(False)

            remaining = CONTROL_WINDOW_MS - time.ticks_diff(time.ticks_ms(), window_start)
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
    @brief Setpoint screen: +/- adjust the pending setpoint of the current mode, accept
    applies and saves it.
    @param name Pressed button name.
    """
    if name == BTN_PLUS:
        state.pending_setpoint = clamp_setpoint(state.mode, state.pending_setpoint + SETPOINT_STEP_C)
    elif name == BTN_MINUS:
        state.pending_setpoint = clamp_setpoint(state.mode, state.pending_setpoint - SETPOINT_STEP_C)
    elif name == BTN_ACCEPT:
        active().setpoint = state.pending_setpoint
        pid.setpoint = active().setpoint
        save_settings("Setpoint saved")


def handle_autotune_button(name: str) -> None:
    """!
    @brief Autotune screen actions for the current mode, depending on the autotune state.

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
            mode_settings = active()
            mode_settings.kp, mode_settings.ki, mode_settings.kd = tuner.kp, tuner.ki, tuner.kd
            pid.tunings = (tuner.kp, tuner.ki, tuner.kd)
            pid.reset()
            state.tuner = None
            save_settings("New gains saved")
        elif name == BTN_MINUS:
            state.tuner = None
            state.notice = "New gains discarded"
    elif name == BTN_ACCEPT:
        state.tuner = RelayAutotune(
            active().setpoint,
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
            state.pending_setpoint = active().setpoint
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
    @param text Text to draw; anything past the right edge is clipped.
    """
    Writer.set_textpos(ssd, row, col)
    wri.printstring(text)


MARGIN = 4  # Left/right text margin in pixels
TEXT_WIDTH = ssd.width - 2 * MARGIN
LINE_GAP = 2  # Between wrapped lines of the same font
SECTION_GAP = 8  # Between blocks such as label/value pairs
VALUE_ROW = 16  # Top of the large reading under the header
GAINS_COL = ssd.width // 2 + 2  # Second column of the gains table


def wrap_text(wri: Writer, text: str, width: int = TEXT_WIDTH) -> list[str]:
    """!
    @brief Split text into lines that fit the given width, breaking at spaces.

    A single word wider than the width is kept on its own line (and clipped when drawn).

    @param wri Writer for the font the text will be drawn in.
    @param text Text to wrap.
    @param width Maximum line width in pixels.
    @return The wrapped lines; empty if the text is blank.
    """
    lines = []
    line = ""
    for word in text.split():
        candidate = word if not line else line + " " + word
        if line and wri.stringlen(candidate) > width:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    return lines


def draw_lines(wri: Writer, row: int, lines: list[str], col: int = MARGIN) -> int:
    """!
    @brief Draw lines of text one under another.
    @param wri Writer for the font to use.
    @param row Top pixel row of the first line.
    @param lines Lines to draw.
    @param col Left pixel column.
    @return The row just below the last line (row unchanged if there are no lines).
    """
    for line in lines:
        if row + wri.height > ssd.height:
            break  # Off the bottom of the screen
        draw_text(wri, row, col, line)
        row += wri.height + LINE_GAP
    return row


def draw_wrapped(wri: Writer, row: int, text: str) -> int:
    """!
    @brief Draw text word-wrapped to the screen width.
    @param wri Writer for the font to use.
    @param row Top pixel row of the first line.
    @param text Text to draw.
    @return The row just below the last line.
    """
    return draw_lines(wri, row, wrap_text(wri, text))


def draw_footer(lines: list[str]) -> None:
    """!
    @brief Draw small text lines anchored to the bottom of the screen (button hints).
    @param lines Lines to draw, top to bottom.
    """
    pitch = wri_small.height + LINE_GAP
    draw_lines(wri_small, ssd.height - 2 - len(lines) * pitch + LINE_GAP, lines)


def draw_header(title: str) -> None:
    """!
    @brief Draw the current mode and screen title, and the page number, along the top.
    @param title Screen title, e.g. "setpoint"; empty for just the mode.
    """
    label = MODES[state.mode]["label"]
    draw_text(wri_small, 2, MARGIN, label + " " + title if title else label + " mode")
    page = "{}/{}".format(state.screen + 1, SCREEN_COUNT)
    draw_text(wri_small, 2, ssd.width - wri_small.stringlen(page) - MARGIN, page)


def format_temp(temp: float | None) -> str:
    """!
    @brief Format a temperature for display.
    @param temp Temperature in degrees C, or None if unknown.
    @return Text such as "93.4 C", or "--.- C" when unknown.
    """
    return "--.- C" if temp is None else "{:.1f} C".format(temp)


def draw_reading(row: int, value: float | None) -> int:
    """!
    @brief Draw a temperature as a large number with a smaller unit after it.

    "100.0 C" is too wide for the portrait screen in the large font, so the unit is
    drawn in the medium font, bottom-aligned with the number.

    @param row Top pixel row.
    @param value Temperature in degrees C, or None if unknown.
    @return The row just below the reading.
    """
    number = "--.-" if value is None else "{:.1f}".format(value)
    draw_text(wri_large, row, MARGIN, number)
    col = MARGIN + wri_large.stringlen(number) + 4
    draw_text(wri_medium, row + wri_large.height - wri_medium.height - 3, col, "C")
    return row + wri_large.height


def draw_field(row: int, label: str, value: str) -> int:
    """!
    @brief Draw a small label with a medium value underneath.
    @param row Top pixel row of the label.
    @param label Label text, e.g. "Target".
    @param value Value text, e.g. "93.0 C"; word-wrapped if too wide.
    @return The row just below the value.
    """
    draw_text(wri_small, row, MARGIN, label)
    return draw_wrapped(wri_medium, row + wri_small.height + LINE_GAP, value)


def gain_lines(kp: float, ki: float, kd: float) -> list[str]:
    """!
    @brief Format PID gains for display, one gain per line.
    @param kp Proportional gain.
    @param ki Integral gain.
    @param kd Derivative gain.
    @return Lines such as ["Kp 4.00", "Ki 0.0500", "Kd 10.0"].
    """
    return ["Kp {:.2f}".format(kp), "Ki {:.4f}".format(ki), "Kd {:.1f}".format(kd)]


def draw_main_screen() -> None:
    """!
    @brief Draw the main screen: temperature, setpoint, heater duty and status.
    """
    draw_header("")
    row = draw_reading(VALUE_ROW, state.temp) + SECTION_GAP
    row = draw_field(row, "Target", "{:.1f} C".format(pid.setpoint)) + SECTION_GAP
    row = draw_field(row, "Heater", "{:d}%".format(int(state.duty))) + SECTION_GAP
    draw_field(row, "Status", state.message)


def draw_setpoint_screen() -> None:
    """!
    @brief Draw the setpoint screen: the pending value and the saved value of the mode.
    """
    draw_header("setpoint")
    row = draw_reading(VALUE_ROW, state.pending_setpoint) + SECTION_GAP
    row = draw_field(row, "Saved", "{:.1f} C".format(active().setpoint)) + SECTION_GAP
    draw_wrapped(wri_small, row, state.notice)
    draw_footer(["+/- adjust", "OK save", "SCREEN next"])


def draw_autotune_screen() -> None:
    """!
    @brief Draw the autotune screen: run status, current/new gains and available actions.
    """
    draw_header("autotune")
    tuner = state.tuner
    if tuner is None:
        status = "Ready"
        hints = ["OK start", "SCREEN next"]
    elif tuner.running:
        status = "Running: " + tuner.message
        hints = ["- cancel", "SCREEN next"]
    elif tuner.state == DONE:
        status = "Done - apply new gains?"
        hints = ["OK apply", "- discard"]
    else:
        status = "Failed: " + tuner.message
        hints = ["OK retry", "- clear"]

    row = draw_wrapped(wri_medium, VALUE_ROW, status) + SECTION_GAP
    # Gains table: current gains on the left, new gains (once found) on the right
    draw_text(wri_small, row, MARGIN, "Now")
    draw_lines(
        wri_small,
        row + wri_small.height + LINE_GAP,
        gain_lines(active().kp, active().ki, active().kd),
    )
    if tuner is not None and tuner.state == DONE:
        draw_text(wri_small, row, GAINS_COL, "New")
        draw_lines(
            wri_small,
            row + wri_small.height + LINE_GAP,
            gain_lines(tuner.kp, tuner.ki, tuner.kd),
            GAINS_COL,
        )
    row += 4 * (wri_small.height + LINE_GAP) + SECTION_GAP
    row = draw_field(row, "Temperature", format_temp(state.temp)) + SECTION_GAP
    row = draw_field(row, "Heater", "{:d}%".format(int(state.duty))) + SECTION_GAP
    draw_wrapped(wri_small, row, state.notice)
    draw_footer(hints)


async def display_loop() -> None:
    """!
    @brief E-paper display task: redraw the current screen on demand and periodically.

    Redraws as soon as the panel is free after a button press, autotune event or change
    in the shown temperature, and otherwise every DISPLAY_INTERVAL_S seconds. Presses
    made while a refresh is running are shown together by the next one. The panel is
    only refreshed when the image changed. Refreshes are partial, with a full one every
    DISPLAY_FULL_REFRESH_EVERY (the first refresh is full and clears the panel). After a
    screen or mode change, one full refresh clears the ghost of the previous screen: once
    the new screen has been shown for DISPLAY_PAGE_SETTLE_S, or straight away if
    DISPLAY_FULL_REFRESH_ON_PAGE_CHANGE.
    """
    shown_page = None  # (screen, mode) last drawn
    page_since = time.ticks_ms()  # When shown_page was first drawn
    page_clean = True  # Whether a full refresh has been done since shown_page appeared
    while True:
        await ssd.wait()  # Previous refresh must be finished
        state.redraw.clear()  # Requests made from here on trigger another redraw
        page = (state.screen, state.mode)
        ssd.fill(0)
        if state.screen == SCREEN_SETPOINT:
            draw_setpoint_screen()
        elif state.screen == SCREEN_AUTOTUNE:
            draw_autotune_screen()
        else:
            draw_main_screen()

        now = time.ticks_ms()
        if page != shown_page:
            full = shown_page is None or DISPLAY_FULL_REFRESH_ON_PAGE_CHANGE
            shown_page, page_since, page_clean = page, now, full
        else:
            full = (
                not page_clean
                and DISPLAY_PAGE_SETTLE_S > 0
                and time.ticks_diff(now, page_since) >= DISPLAY_PAGE_SETTLE_S * 1000
            )
            page_clean = page_clean or full
        if full or ssd.changed():
            ssd.show(full)
            await ssd.updated()  # Framebuffer copied out; safe to draw again

        if not state.redraw.is_set():
            try:
                await asyncio.wait_for(state.redraw.wait(), DISPLAY_INTERVAL_S)
            except asyncio.TimeoutError:
                pass


async def main() -> None:
    """!
    @brief Program entry point: start the sensor, mode switch and button tasks, then
    (once there is a first temperature reading) the control task, and run the display.
    """
    asyncio.create_task(sensor_loop())
    asyncio.create_task(mode_loop())
    asyncio.create_task(buttons.run())
    asyncio.create_task(button_loop())
    while state.temp_ms is None:
        await asyncio.sleep_ms(10)
    asyncio.create_task(control_loop())
    await display_loop()


try:
    asyncio.run(main())
finally:
    set_heater(False)
    asyncio.new_event_loop()
