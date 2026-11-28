# settings.py
#
# Persist user settings (a setpoint and PID gains for each mode) as JSON on the board's
# flash.

import json
import os

_KEYS = ("setpoint", "kp", "ki", "kd")


def snap_and_clamp(value: float, low: float, high: float, step: float) -> float:
    """!
    @brief Round a value to the nearest multiple of @p step, then limit it to a range.
    @param value Value to adjust.
    @param low Minimum allowed value.
    @param high Maximum allowed value.
    @param step Step size to snap to.
    @return The snapped value within @p low..@p high.
    """
    value = round(value / step) * step
    return min(high, max(low, value))


def check_modes(modes: dict, closed_mode: str, max_safe_c: float) -> None:
    """!
    @brief Check the mode table from config.py.
    @param modes config.MODES: mode name -> label, setpoint, setpoint_min, setpoint_max,
           kp, ki, kd.
    @param closed_mode config.MODE_SWITCH_CLOSED_MODE.
    @param max_safe_c config.MAX_SAFE_C.
    @exception ValueError If there are not exactly two modes, @p closed_mode is not one
               of them, or a default setpoint or range is invalid or not below
               @p max_safe_c.
    """
    if len(modes) != 2 or closed_mode not in modes:
        raise ValueError("MODES needs exactly two modes, one of them MODE_SWITCH_CLOSED_MODE")
    for name, mode in modes.items():
        if not mode["setpoint_min"] <= mode["setpoint"] <= mode["setpoint_max"] < max_safe_c:
            raise ValueError("MODES['{}'] needs setpoint_min <= setpoint <= setpoint_max < MAX_SAFE_C".format(name))


class ModeSettings:
    """!
    @brief Setpoint and PID gains for one mode.
    """

    def __init__(self, setpoint: float, kp: float, ki: float, kd: float) -> None:
        """!
        @brief Create mode settings.
        @param setpoint Temperature setpoint in degrees C.
        @param kp Proportional gain.
        @param ki Integral gain.
        @param kd Derivative gain.
        """
        self.setpoint: float = setpoint
        self.kp: float = kp
        self.ki: float = ki
        self.kd: float = kd


class Settings:
    """!
    @brief User-adjustable settings for each mode, saved to a JSON file so they survive
    power cycles.
    """

    def __init__(self, path: str, defaults: dict, legacy_mode: str | None = None) -> None:
        """!
        @brief Create settings with defaults; call load() to replace them with saved values.
        @param path File to load from and save to.
        @param defaults Mode name -> (setpoint, kp, ki, kd) defaults.
        @param legacy_mode Mode that a settings file from before modes existed (top-level
               setpoint/kp/ki/kd) is loaded into, or None to ignore such values.
        """
        self.path: str = path
        self.modes: dict[str, ModeSettings] = {name: ModeSettings(*values) for name, values in defaults.items()}
        self.legacy_mode: str | None = legacy_mode

    @staticmethod
    def _apply(mode: ModeSettings, values: dict) -> None:
        for key in _KEYS:
            value = values.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                setattr(mode, key, float(value))

    def load(self) -> bool:
        """!
        @brief Load saved values, keeping defaults for anything missing or invalid.
        @return True if a settings file was read, False if none exists or it is unreadable.
        """
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict):
            return False
        if self.legacy_mode in self.modes:
            self._apply(self.modes[self.legacy_mode], data)
        for name, mode in self.modes.items():
            values = data.get(name)
            if isinstance(values, dict):
                self._apply(mode, values)
        return True

    def save(self) -> None:
        """!
        @brief Write the settings to flash.

        Writes a temporary file first and renames it, so a power cut mid-write cannot
        corrupt the existing settings.

        @exception OSError If the file cannot be written.
        """
        data = {name: {key: getattr(mode, key) for key in _KEYS} for name, mode in self.modes.items()}
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.rename(tmp, self.path)
