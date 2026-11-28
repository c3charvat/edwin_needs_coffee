# config.py
#
# Hardware pins, limits and defaults shared by main.py and the on-target tests.

# ---------------------------------------------------------------------------
# Heater relay (SSR)
# ---------------------------------------------------------------------------
RELAY_PIN = 15  # TODO: placeholder GPIO driving the SSR input
RELAY_ACTIVE_HIGH = True

# ---------------------------------------------------------------------------
# Setpoint and PID
# ---------------------------------------------------------------------------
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

# ---------------------------------------------------------------------------
# MAX31865 + PT100 (2-wire) on SPI0
# ---------------------------------------------------------------------------
MAX_SCK_PIN = 2
MAX_MOSI_PIN = 3
MAX_MISO_PIN = 4
MAX_CS_PIN = 5
RREF_OHMS = 430.0
R0_OHMS = 100.0

# ---------------------------------------------------------------------------
# Buttons: GPIO -> button -> GND (internal pull-ups)
# ---------------------------------------------------------------------------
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
